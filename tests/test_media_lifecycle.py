"""媒体文件生命周期：删除 / 更新 / 替换导入 / 合并导入 / 清空之后的引用安全清理。

约定：记录写入先提交，提交之后才释放该记录独占的本地上传文件；仍被任意记录
（任意属主）引用的文件及其缩略图缓存必须保留，最后一条引用消失时才释放文件、
缩略图缓存与上传配额登记。
"""
import logging
import os
from pathlib import Path

import pytest

from backend import helpers
from tests.conftest import png_file, register_user


def _create_record(client, headers, record_id, images=(), **extra):
    payload = {'id': record_id, 'mode': 'food', 'title': record_id, 'images': list(images)}
    payload.update(extra)
    resp = client.post('/api/records', json=payload, headers=headers)
    assert resp.status_code in (200, 201), resp.data
    return resp.get_json()


def _import(client, headers, records, replace=False):
    return client.post('/api/records/import', json={'records': records, 'replace': replace},
                       headers=headers)


def _json_ids(client, headers):
    resp = client.get('/api/records', headers=headers)
    assert resp.status_code == 200, resp.data
    return sorted(record['id'] for record in resp.get_json())


def _upload(client, headers, filename='photo.png'):
    resp = client.post('/api/upload', data={'file': png_file(filename)},
                       content_type='multipart/form-data', headers=headers)
    assert resp.status_code == 200, resp.data
    return resp.get_json()


def _write_image(name, content=b'legacy-image-bytes'):
    """模拟迁移 / 旧版本留下的本地图片：文件存在但没有 media_assets 登记。"""
    path = Path(helpers.UPLOAD_FOLDER) / name
    path.write_bytes(content)
    return path


def _cache_path(filename):
    return Path(helpers.UPLOAD_FOLDER) / '.thumbnails' / f'{filename}.webp'


def _seed_thumbnail(filename):
    """预置一份缩略图缓存；清理逻辑只按固定路径删除，不关心缓存内容。"""
    cache = _cache_path(filename)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(b'cached webp')
    return cache


def _store():
    return helpers.get_record_store()


def _sole_owner_id():
    users = _store().list_users()
    assert len(users) == 1, users
    return users[0]['id']


def _assert_released(path):
    assert not path.exists(), path
    assert not _cache_path(path.name).exists(), _cache_path(path.name)


# ── 共享同一张上传图片：删除一条不影响幸存者，删除最后一条才释放 ──

def test_shared_upload_survives_until_last_reference_and_frees_quota_slot(client, auth_header, monkeypatch):
    monkeypatch.setenv('MEDIA_QUOTA_FILES', '1')
    uploaded = _upload(client, auth_header)
    filename, url = uploaded['filename'], uploaded['url']
    original = Path(helpers.UPLOAD_FOLDER) / filename
    owner_id = _sole_owner_id()

    # 真实生成一份缩略图缓存
    assert client.get(f'{url}?variant=thumb', headers=auth_header).status_code == 200
    thumbnail = _cache_path(filename)
    assert thumbnail.is_file()

    _create_record(client, auth_header, 'share_record_a', images=[url])
    _create_record(client, auth_header, 'share_record_b', images=[url])
    store = _store()
    assert store.count_media_assets(owner_id) == 1
    # 配额已满：再上传被拒绝
    blocked = client.post('/api/upload', data={'file': png_file('over-quota.png')},
                          content_type='multipart/form-data', headers=auth_header)
    assert blocked.status_code == 413

    # 删除第一条引用：文件、缩略图缓存与配额登记全部保留，幸存记录仍能读到图片
    assert client.delete('/api/records/share_record_a', headers=auth_header).status_code == 200
    assert original.is_file() and thumbnail.is_file()
    assert client.get(url, headers=auth_header).status_code == 200
    assert client.get(f'{url}?variant=thumb', headers=auth_header).status_code == 200
    survivor = client.get('/api/records/share_record_b', headers=auth_header).get_json()
    assert survivor['images'] == [url]
    assert store.count_media_assets(owner_id) == 1

    # 删除最后一条引用：原图 + 缩略图缓存删除，配额名额释放，下一次上传放行
    assert client.delete('/api/records/share_record_b', headers=auth_header).status_code == 200
    _assert_released(original)
    assert store.count_media_assets(owner_id) == 0
    again = _upload(client, auth_header, 'after-cleanup.png')
    assert again['filename'] != filename
    assert store.count_media_assets(owner_id) == 1


def test_file_referenced_by_another_owner_is_never_deleted(client):
    """同一文件被别人的记录引用时，删除自己的记录不能删掉对方的图片。"""
    owner_a = register_user(client, 'media_owner_a')
    owner_b = register_user(client, 'media_owner_b')
    shared = _write_image('cross-owner.png')
    _seed_thumbnail('cross-owner.png')
    legacy = _write_image('cross-owner-legacy.png')

    _create_record(client, owner_a, 'cross_owner_record_a', images=['/uploads/cross-owner.png'])
    _create_record(client, owner_b, 'cross_owner_record_b', images=['/uploads/cross-owner.png?token=abc'])
    _create_record(client, owner_b, 'cross_owner_legacy_b', images=['/uploads/cross-owner-legacy.png?v=1'])
    _create_record(client, owner_a, 'cross_owner_record_a2', images=['/uploads/cross-owner-legacy.png?v=2'])

    assert client.delete('/api/records/cross_owner_record_a', headers=owner_a).status_code == 200
    assert shared.is_file() and _cache_path('cross-owner.png').is_file()

    # 旧版 ?query 后缀元素同样算引用：A 删掉自己的引用后文件仍归 B 使用
    assert client.delete('/api/records/cross_owner_record_a2', headers=owner_a).status_code == 200
    assert legacy.is_file()
    assert client.delete('/api/records/cross_owner_legacy_b', headers=owner_b).status_code == 200
    _assert_released(legacy)

    # A 清空自己的记录不能动 B 的图片；B 删除最后一条引用才释放
    assert client.delete('/api/records', headers=owner_a).status_code == 200
    assert shared.is_file() and _cache_path('cross-owner.png').is_file()
    assert client.delete('/api/records/cross_owner_record_b', headers=owner_b).status_code == 200
    _assert_released(shared)


def test_cleanup_never_deletes_while_the_record_is_still_stored(client, auth_header):
    """delete_record_assets 不再盲目删除：旧版本记录仍在库中时，文件被引用检查保留。"""
    kept = _write_image('still-stored.png')
    _seed_thumbnail('still-stored.png')
    record = _create_record(client, auth_header, 'still_stored_record',
                            images=['/uploads/still-stored.png'])

    helpers.delete_record_assets(record)  # 未提交删除就调用：什么都不该发生
    assert kept.is_file() and _cache_path('still-stored.png').is_file()
    assert _json_ids(client, auth_header) == ['still_stored_record']


def test_metadata_entries_only_count_as_local_references_for_local_provider(client, auth_header, monkeypatch):
    local = _write_image('meta-only.png')
    _seed_thumbnail('meta-only.png')
    cloud_deletes = []

    class FakeStorage:
        def __init__(self):
            self.deleted = []

        def delete(self, key):
            cloud_deletes.append(key)
            return True

    monkeypatch.setattr(helpers, 'create_storage', lambda provider=None: FakeStorage())

    # 只有云端 provider 条目提到同名文件：既不算本地引用，也不会删掉本地文件
    _create_record(client, auth_header, 'meta_cloud_record', metadata={'images': [
        {'filename': 'meta-only.png', 'storage_provider': 'aliyun', 'storage_key': 'meta-only.png'},
    ]})
    assert client.delete('/api/records/meta_cloud_record', headers=auth_header).status_code == 200
    assert cloud_deletes == ['meta-only.png']  # 云端对象删除逻辑保持原样
    assert local.is_file() and _cache_path('meta-only.png').is_file()

    # 本地 provider（含缺省 provider）的 metadata 条目算引用，保护文件不被别的记录删除
    _create_record(client, auth_header, 'meta_local_record', metadata={'images': [
        {'filename': 'meta-only.png', 'storage_provider': 'local'},
        {'storage_key': 'meta-only.png'},
    ]})
    _create_record(client, auth_header, 'meta_image_record', images=['/uploads/meta-only.png'])
    assert client.delete('/api/records/meta_image_record', headers=auth_header).status_code == 200
    assert local.is_file() and _cache_path('meta-only.png').is_file()

    # 最后一条本地引用（metadata 条目）消失：文件与缩略图缓存释放，且不会触发云端删除
    assert client.delete('/api/records/meta_local_record', headers=auth_header).status_code == 200
    _assert_released(local)
    assert cloud_deletes == ['meta-only.png']


def test_files_outside_uploads_and_unsafe_names_are_ignored_even_when_unreferenced(client, auth_header, tmp_path):
    marker = tmp_path / 'outside.png'
    marker.write_text('keep', encoding='utf-8')
    _create_record(client, auth_header, 'unsafe_record', images=['/uploads/../outside.png'],
                   metadata={'images': [
                       {'filename': '../outside.png'}, {'storage_key': 'sub/dir.png'},
                       {'filename': None}, 'plain-string', None,
                   ]})

    assert client.delete('/api/records/unsafe_record', headers=auth_header).status_code == 200
    assert marker.exists()
    assert sorted(os.listdir(helpers.UPLOAD_FOLDER)) == []


@pytest.mark.parametrize('filename', ['unsafe"quote.png', 'un\\safe.png', 'spa ce.png', '照片.png'])
def test_unsafe_local_names_in_metadata_are_never_deleted(client, auth_header, filename):
    """metadata 条目里的文件名只有通过安全名称校验才会进入删除候选。"""
    _create_record(client, auth_header, 'unsafe_meta_record', metadata={'images': [{'filename': filename}]})
    assert client.delete('/api/records/unsafe_meta_record', headers=auth_header).status_code == 200
    assert sorted(os.listdir(helpers.UPLOAD_FOLDER)) == []


# ── 存储层删除失败：文件原样保留 ──

def test_failed_record_delete_leaves_original_and_thumbnail_untouched(client, auth_header, monkeypatch):
    from backend.routes import records as records_route

    original = _write_image('kept-on-failure.png')
    thumbnail = _seed_thumbnail('kept-on-failure.png')
    _create_record(client, auth_header, 'failing_delete_record', images=['/uploads/kept-on-failure.png'])
    store = _store()
    real_delete = store.delete
    cleanup_calls = []
    real_cleanup = records_route.delete_record_assets

    def failing_delete(record_id, owner_id=None):
        raise RuntimeError('simulated delete failure')

    def tracked_cleanup(record):
        cleanup_calls.append((record['id'], store.get(record['id'], record.get('owner_id')) is None))
        return real_cleanup(record)

    monkeypatch.setattr(store, 'delete', failing_delete)
    monkeypatch.setattr(records_route, 'delete_record_assets', tracked_cleanup)
    # 关闭 TESTING，让 Flask 把异常转换成 500 响应而不是直接抛出
    monkeypatch.setitem(client.application.config, 'TESTING', False)
    resp = client.delete('/api/records/failing_delete_record', headers=auth_header)

    assert resp.status_code == 500
    assert original.read_bytes() == b'legacy-image-bytes'
    assert thumbnail.is_file()
    # 记录删除没有提交：资源清理根本不会被调用
    assert cleanup_calls == []
    monkeypatch.setitem(client.application.config, 'TESTING', True)
    assert client.get('/api/records/failing_delete_record', headers=auth_header).status_code == 200

    # 存储恢复后再删：记录删除提交之后，文件与缩略图缓存才一起释放
    monkeypatch.setattr(store, 'delete', real_delete)
    monkeypatch.setitem(client.application.config, 'TESTING', False)
    assert client.delete('/api/records/failing_delete_record', headers=auth_header).status_code == 200
    _assert_released(original)
    # 清理发生在提交之后：调用时记录已经不在库中
    assert cleanup_calls == [('failing_delete_record', True)]


def test_delete_of_missing_record_returns_404_and_touches_no_files(client, auth_header):
    kept = _write_image('orphan-upload.png')
    _seed_thumbnail('orphan-upload.png')
    assert client.delete('/api/records/missing_record_01', headers=auth_header).status_code == 404
    assert kept.is_file() and _cache_path('orphan-upload.png').is_file()


def test_cleanup_errors_after_commit_never_fail_the_request(client, auth_header, monkeypatch, caplog):
    """文件删除 / 登记注销失败只记录日志；已经提交的删除请求仍然返回成功。"""
    locked = _write_image('locked-file.png')
    uploaded = _upload(client, auth_header)
    registered = Path(helpers.UPLOAD_FOLDER) / uploaded['filename']
    _create_record(client, auth_header, 'locked_record', images=['/uploads/locked-file.png'])
    _create_record(client, auth_header, 'registered_record', images=[uploaded['url']])
    store = _store()
    owner_id = _sole_owner_id()
    assert store.count_media_assets(owner_id) == 1

    real_remove = os.remove
    real_unregister = store.unregister_media_asset

    def locked_remove(path, *args, **kwargs):
        if os.path.basename(os.fspath(path)) in (locked.name, registered.name):
            raise PermissionError(13, 'file is locked', os.fspath(path))
        return real_remove(path, *args, **kwargs)

    def failing_unregister(filename, owner_id):
        raise OSError('registry unavailable')

    monkeypatch.setattr(os, 'remove', locked_remove)
    monkeypatch.setattr(store, 'unregister_media_asset', failing_unregister)
    caplog.set_level(logging.WARNING, logger='backend.helpers')

    assert client.delete('/api/records/locked_record', headers=auth_header).status_code == 200
    assert client.delete('/api/records/registered_record', headers=auth_header).status_code == 200

    # 记录删除已经提交；被锁定的文件仍在；失败只体现为日志
    assert client.get('/api/records/locked_record', headers=auth_header).status_code == 404
    assert client.get('/api/records/registered_record', headers=auth_header).status_code == 404
    assert locked.is_file() and registered.is_file()
    assert 'file is locked' in caplog.text
    assert 'registry unavailable' in caplog.text
    # 登记注销失败时配额名额如实保持占用，不谎报已释放
    monkeypatch.setattr(store, 'unregister_media_asset', real_unregister)
    assert store.count_media_assets(owner_id) == 1


def test_reference_check_failure_keeps_files_instead_of_deleting_blindly(client, auth_header, monkeypatch, caplog):
    """引用查询出错时按“仍被引用”处理：保留文件、记录删除照常成功。"""
    original = _write_image('unknown-reference.png')
    _create_record(client, auth_header, 'unknown_reference_record', images=['/uploads/unknown-reference.png'])
    store = _store()

    def broken_reference_check(filename):
        raise RuntimeError('simulated lookup failure')

    monkeypatch.setattr(store, 'media_is_referenced', broken_reference_check)
    caplog.set_level(logging.ERROR, logger='backend.helpers')

    assert client.delete('/api/records/unknown_reference_record', headers=auth_header).status_code == 200
    assert client.get('/api/records/unknown_reference_record', headers=auth_header).status_code == 404
    assert original.is_file()
    assert 'simulated lookup failure' in caplog.text


# ── PUT 更新：换掉的图片释放，保留的图片不动 ──

def test_put_replacing_an_image_releases_it_and_keeps_retained_images(client, auth_header):
    replaced = _write_image('put-replaced.png')
    kept = _write_image('put-kept.png')
    added = _write_image('put-added.png')
    _seed_thumbnail('put-replaced.png')
    _create_record(client, auth_header, 'put_record',
                   images=['/uploads/put-replaced.png', '/uploads/put-kept.png'])

    # 只改标题：图片列表未变，不释放任何文件
    resp = client.put('/api/records/put_record', json={'title': '仅改标题'}, headers=auth_header)
    assert resp.status_code == 200, resp.data
    assert replaced.is_file() and kept.is_file() and _cache_path('put-replaced.png').is_file()

    # 显式回传同一张图片：同样不释放
    resp = client.put('/api/records/put_record',
                      json={'images': ['/uploads/put-replaced.png', '/uploads/put-kept.png']},
                      headers=auth_header)
    assert resp.status_code == 200, resp.data
    assert replaced.is_file() and kept.is_file() and _cache_path('put-replaced.png').is_file()

    # 换掉一张：被换掉的原图连同缩略图缓存释放，保留与新增的图片都在
    resp = client.put('/api/records/put_record',
                      json={'images': ['/uploads/put-kept.png', '/uploads/put-added.png']},
                      headers=auth_header)
    assert resp.status_code == 200, resp.data
    assert resp.get_json()['images'] == ['/uploads/put-kept.png', '/uploads/put-added.png']
    _assert_released(replaced)
    assert kept.is_file() and added.is_file()


def test_put_conflict_or_missing_record_releases_nothing(client, auth_header):
    original = _write_image('put-conflict.png')
    _seed_thumbnail('put-conflict.png')
    _create_record(client, auth_header, 'put_conflict_record', images=['/uploads/put-conflict.png'])
    assert client.put('/api/records/put_conflict_record', json={'title': 'v2'}, headers=auth_header).status_code == 200

    stale = client.put('/api/records/put_conflict_record',
                       json={'title': 'stale', 'images': [], 'revision': 1}, headers=auth_header)
    assert stale.status_code == 409
    missing = client.put('/api/records/missing_put_record', json={'images': []}, headers=auth_header)
    assert missing.status_code == 404
    assert original.is_file() and _cache_path('put-conflict.png').is_file()
    current = client.get('/api/records/put_conflict_record', headers=auth_header).get_json()
    assert current['images'] == ['/uploads/put-conflict.png'] and current['title'] == 'v2'


# ── 清空全部：原子删除后释放 ──

def test_clear_all_releases_only_this_users_unreferenced_files(client):
    owner_a = register_user(client, 'clear_owner_a')
    owner_b = register_user(client, 'clear_owner_b')
    mine = _write_image('clear-mine.png')
    shared = _write_image('clear-shared.png')
    theirs = _write_image('clear-theirs.png')
    _seed_thumbnail('clear-mine.png')
    _create_record(client, owner_a, 'clear_record_a1', images=['/uploads/clear-mine.png', '/uploads/clear-shared.png'])
    _create_record(client, owner_a, 'clear_record_a2', images=['/uploads/clear-shared.png'])
    _create_record(client, owner_b, 'clear_record_b1', images=['/uploads/clear-shared.png', '/uploads/clear-theirs.png'])

    resp = client.delete('/api/records', headers=owner_a)
    assert resp.status_code == 200
    assert resp.get_json() == {'message': '清空成功', 'count': 2}
    assert _json_ids(client, owner_a) == []
    _assert_released(mine)
    assert shared.is_file() and theirs.is_file()
    assert _json_ids(client, owner_b) == ['clear_record_b1']


def test_clear_all_uses_one_atomic_replace(client, auth_header, monkeypatch):
    for index in range(3):
        _create_record(client, auth_header, f'clear_atomic_{index}')
    store = _store()
    calls = []
    real_replace = store.replace_records

    def tracked_replace(records, owner_id=None):
        calls.append(list(records))
        return real_replace(records, owner_id)

    def forbidden_delete(record_id, owner_id=None):
        raise AssertionError('clear-all must not loop over single deletes')

    monkeypatch.setattr(store, 'replace_records', tracked_replace)
    monkeypatch.setattr(store, 'delete', forbidden_delete)

    resp = client.delete('/api/records', headers=auth_header)
    assert resp.status_code == 200
    assert resp.get_json()['count'] == 3
    assert calls == [[]]
    assert _json_ids(client, auth_header) == []


def test_clear_all_failure_leaves_records_and_files_untouched(client, auth_header, monkeypatch):
    original = _write_image('clear-failure.png')
    _seed_thumbnail('clear-failure.png')
    _create_record(client, auth_header, 'clear_failure_record', images=['/uploads/clear-failure.png'])
    store = _store()

    def failing_replace(records, owner_id=None):
        raise RuntimeError('simulated replace failure')

    monkeypatch.setattr(store, 'replace_records', failing_replace)
    monkeypatch.setitem(client.application.config, 'TESTING', False)
    assert client.delete('/api/records', headers=auth_header).status_code == 500
    assert original.is_file() and _cache_path('clear-failure.png').is_file()
    monkeypatch.setitem(client.application.config, 'TESTING', True)
    assert _json_ids(client, auth_header) == ['clear_failure_record']


# ── 替换导入：保留记录丢弃的图片释放，仍被引用的图片保留 ──

def test_replace_import_releases_images_dropped_by_retained_records_only(client, auth_header):
    kept = _write_image('replace-kept.png')
    dropped = _write_image('replace-dropped.png')
    removed = _write_image('replace-removed.png')
    moved = _write_image('replace-moved.png')
    _seed_thumbnail('replace-dropped.png')

    _create_record(client, auth_header, 'replace_retained',
                   images=['/uploads/replace-kept.png', '/uploads/replace-dropped.png'])
    _create_record(client, auth_header, 'replace_removed',
                   images=['/uploads/replace-removed.png', '/uploads/replace-moved.png'])

    resp = _import(client, auth_header, [
        {'id': 'replace_retained', 'mode': 'food', 'title': '保留但少一张', 'images': ['/uploads/replace-kept.png']},
        {'id': 'replace_new', 'mode': 'food', 'title': '接管图片', 'images': ['/uploads/replace-moved.png']},
    ], replace=True)
    assert resp.status_code == 200, resp.data
    body = resp.get_json()
    assert (body['count'], body['created'], body['updated']) == (2, 1, 1)
    assert body['skipped'] == [] and body['conflicts'] == []

    assert kept.is_file()
    _assert_released(dropped)
    _assert_released(removed)
    assert moved.is_file()  # 从被移除的记录转给新记录：仍被引用，保留


def test_replace_import_conflict_cleans_nothing(client, auth_header):
    doomed = _write_image('replace-conflict.png')
    _seed_thumbnail('replace-conflict.png')
    _create_record(client, auth_header, 'replace_conflict_record', images=['/uploads/replace-conflict.png'])
    assert client.put('/api/records/replace_conflict_record', json={'title': 'v2'}, headers=auth_header).status_code == 200

    # 过期版本号：整个替换事务回滚，不清理任何文件
    resp = _import(client, auth_header, [
        {'id': 'new_record_before_conflict', 'mode': 'food', 'title': '先写入的记录'},
        {'id': 'replace_conflict_record', 'mode': 'food', 'title': '过期版本', 'revision': 1, 'images': []},
    ], replace=True)
    assert resp.status_code == 409
    assert resp.get_json()['current_revision'] == 2
    assert doomed.is_file() and _cache_path('replace-conflict.png').is_file()
    assert _json_ids(client, auth_header) == ['replace_conflict_record']


# ── 合并导入：更新后释放旧版本不再引用的图片 ──

def test_merge_import_update_releases_dropped_image_after_whole_batch(client, auth_header):
    """同批靠后的新记录可以接管旧记录的图片：清理必须等整批写入完成后再做。"""
    dropped = _write_image('merge-dropped.png')
    handed_over = _write_image('merge-handed-over.png')
    kept = _write_image('merge-kept.png')
    _seed_thumbnail('merge-dropped.png')
    _create_record(client, auth_header, 'merge_updated', images=[
        '/uploads/merge-kept.png', '/uploads/merge-dropped.png', '/uploads/merge-handed-over.png',
    ])

    resp = _import(client, auth_header, [
        {'id': 'merge_updated', 'mode': 'food', 'title': '更新后少两张', 'images': ['/uploads/merge-kept.png']},
        {'id': 'merge_new_owner', 'mode': 'food', 'title': '接管旧图片', 'images': ['/uploads/merge-handed-over.png']},
    ])
    assert resp.status_code == 200, resp.data
    body = resp.get_json()
    assert (body['count'], body['created'], body['updated']) == (2, 1, 1)
    assert body['conflicts'] == [] and body['skipped'] == []
    assert kept.is_file()
    _assert_released(dropped)
    assert handed_over.is_file()


def test_merge_import_conflict_releases_nothing_for_that_record(client, auth_header):
    kept = _write_image('merge-conflict.png')
    _seed_thumbnail('merge-conflict.png')
    _create_record(client, auth_header, 'merge_conflict_record', images=['/uploads/merge-conflict.png'])
    assert client.put('/api/records/merge_conflict_record', json={'title': 'v2'}, headers=auth_header).status_code == 200

    resp = _import(client, auth_header, [
        {'id': 'merge_conflict_record', 'mode': 'food', 'title': '过期版本', 'revision': 1, 'images': []},
        {'id': 'merge_after_conflict', 'mode': 'food', 'title': '同批其余记录'},
    ])
    assert resp.status_code == 200, resp.data
    assert [conflict['id'] for conflict in resp.get_json()['conflicts']] == ['merge_conflict_record']
    assert kept.is_file() and _cache_path('merge-conflict.png').is_file()
    current = client.get('/api/records/merge_conflict_record', headers=auth_header).get_json()
    assert current['title'] == 'v2' and current['revision'] == 2
    assert current['images'] == ['/uploads/merge-conflict.png']
    assert _json_ids(client, auth_header) == ['merge_after_conflict', 'merge_conflict_record']

# ── 云存储对象：同样必须按引用关系释放 ──

class _FakeCloudStorage:
    def __init__(self, deleted):
        self.deleted = deleted

    def delete(self, key):
        self.deleted.append(key)


def _cloud_metadata(key, provider='s3'):
    return {'images': [{
        'storage_key': key, 'filename': key,
        'storage_provider': provider,
        'url': f'https://cdn.example.com/{key}',
    }]}


def test_editing_title_and_shared_cloud_object_survive_until_last_reference(client, auth_header, monkeypatch):
    deleted = []
    monkeypatch.setattr(helpers, 'create_storage', lambda provider=None: _FakeCloudStorage(deleted))
    for record_id in ('cloud_record_a', 'cloud_record_b'):
        _create_record(
            client, auth_header, record_id,
            images=['https://cdn.example.com/cloud-photo.jpg'],
            metadata=_cloud_metadata('cloud-photo.jpg'),
        )

    # 只改标题：记录仍引用同一张云图，不能删除云对象
    resp = client.put('/api/records/cloud_record_a', json={'title': '只改标题'}, headers=auth_header)
    assert resp.status_code == 200, resp.data
    assert deleted == []

    # 删除第一条记录：云对象仍被 B 引用
    assert client.delete('/api/records/cloud_record_a', headers=auth_header).status_code == 200
    assert deleted == []

    # 删除最后一条引用：此时才删除云对象
    assert client.delete('/api/records/cloud_record_b', headers=auth_header).status_code == 200
    assert deleted == ['cloud-photo.jpg']


def test_cloud_reference_check_failure_keeps_object(client, auth_header, monkeypatch):
    deleted = []
    monkeypatch.setattr(helpers, 'create_storage', lambda provider=None: _FakeCloudStorage(deleted))
    _create_record(
        client, auth_header, 'cloud_failure_record',
        images=['https://cdn.example.com/cloud-failure.jpg'],
        metadata=_cloud_metadata('cloud-failure.jpg'),
    )
    store = _store()

    def boom(provider, key):
        raise RuntimeError('reference query unavailable')

    monkeypatch.setattr(store, 'cloud_object_is_referenced', boom)
    assert client.delete('/api/records/cloud_failure_record', headers=auth_header).status_code == 200
    assert deleted == []
