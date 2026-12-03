"""Regression tests for the security fixes: traversal, XSS input sanitizing, config gating,
AI key exfiltration, wechat mock, cross-user record ids, import validation, share password, health, store cache."""
import json
import os

import pytest

from backend import database as database_module
from backend import helpers
from backend.auth import hash_password
from backend.database import JsonRecordStore, SQLiteRecordStore
from tests.conftest import png_file, register_user


def _create_record(client, headers, **extra):
    payload = {'mode': 'travel', 'title': '测试记录', 'date': '2026-01-01'}
    payload.update(extra)
    resp = client.post('/api/records', data=json.dumps(payload),
                       content_type='application/json', headers=headers)
    assert resp.status_code in (200, 201), resp.data
    return json.loads(resp.data)


# ── 路径穿越：只允许删除上传目录内的文件 ──

def test_record_delete_cannot_touch_files_outside_uploads(client, auth_header, tmp_path):
    marker = tmp_path / 'secret.txt'
    marker.write_text('do not delete', encoding='utf-8')
    record = _create_record(client, auth_header, images=['/uploads/../secret.txt'])

    # 危险路径在入库时就被过滤，落库的图片列表为空
    assert record['images'] == []

    # 即使直接调用删除逻辑，越界路径也不会命中
    helpers.delete_record_assets({'images': ['/uploads/../secret.txt']})
    assert marker.exists()


def test_record_delete_removes_files_inside_uploads(client, auth_header, tmp_path):
    upload_dir = tmp_path / 'uploads'
    upload_dir.mkdir(exist_ok=True)
    target = upload_dir / 'real-photo.png'
    target.write_bytes(b'png')
    cached_derivative = upload_dir / '.thumbnails' / 'real-photo.png.webp'
    cached_derivative.parent.mkdir()
    cached_derivative.write_bytes(b'cached webp')
    resp = client.post('/api/records', data=json.dumps({
        'id': 'delete_asset_0001', 'mode': 'food', 'title': '带图记录',
        'images': ['/uploads/real-photo.png'],
    }), content_type='application/json', headers=auth_header)
    assert resp.status_code in (200, 201), resp.data

    assert client.delete('/api/records/delete_asset_0001', headers=auth_header).status_code == 200
    assert not target.exists()
    assert not cached_derivative.exists()


# ── 媒体引用判定 / 配额登记注销：JSON 与 SQLite 存储层契约一致 ──

@pytest.fixture(params=['json', 'sqlite'])
def media_store(request, tmp_path):
    if request.param == 'json':
        store = JsonRecordStore(str(tmp_path / 'records.json'))
    else:
        store = SQLiteRecordStore(str(tmp_path / 'records.db'))
    yield store
    close = getattr(store, 'close', None)
    if close:
        close()


def _seed_media_references(store):
    store.create({'id': 'media-exact-01', 'mode': 'food', 'title': 'exact',
                  'images': ['/uploads/shared.png']}, 'owner-a')
    store.create({'id': 'media-legacy-01', 'mode': 'food', 'title': 'legacy',
                  'images': ['/uploads/legacy.png?token=abc&size=2']}, 'owner-b')
    store.create({'id': 'media-meta-0001', 'mode': 'food', 'title': 'metadata', 'images': [],
                  'metadata': {'images': [
                      {'filename': 'meta-local.png', 'storage_provider': 'local'},
                      {'storage_key': 'meta-key.jpg'},
                      {'filename': 'meta-cloud.png', 'storage_provider': 'aliyun'},
                      {'filename': 'meta-null.png', 'storage_provider': None},
                  ]}}, 'owner-a')
    store.create({'id': 'media-prefix-01', 'mode': 'food', 'title': 'prefix only',
                  'images': ['/uploads/notexact.png', '/uploads/exact.png.backup']}, 'owner-a')
    # 退化数据：非字符串元素、非对象 / 非 数组的 metadata.images 都不能让引用查询出错。
    store.create({'id': 'media-degenerat', 'mode': 'food', 'title': 'degenerate',
                  'images': [5, None, {'x': 1}], 'metadata': {'images': 'plain-string'}}, 'owner-a')
    store.create({'id': 'media-degener-02', 'mode': 'food', 'title': 'degenerate entries',
                  'metadata': {'images': ['plain-string', 7, None, ['x'], {'filename': 'loose.png'}]}},
                 'owner-a')
    store.create({'id': 'media-dict-shape', 'mode': 'food', 'title': 'dict shaped',
                  'metadata': {'images': {'nested': {'filename': 'dict-shaped.png'}}}}, 'owner-a')
    store.create({'id': 'media-other-001', 'mode': 'food', 'title': 'other owner',
                  'images': ['/uploads/other-owner.png']}, 'owner-z')


def test_media_is_referenced_matches_images_rules_and_local_metadata(media_store):
    _seed_media_references(media_store)

    # images：精确元素、旧版 ?query 后缀、任意属主；前缀/扩展名相近不算引用。
    for referenced in ('shared.png', 'legacy.png', 'notexact.png', 'exact.png.backup', 'other-owner.png'):
        assert media_store.media_is_referenced(referenced) is True, referenced
    # metadata.images：本地条目的 filename / storage_key；云端 provider 的条目不算本地引用。
    for referenced in ('meta-local.png', 'meta-key.jpg', 'meta-null.png', 'loose.png'):
        assert media_store.media_is_referenced(referenced) is True, referenced
    for unreferenced in ('meta-cloud.png', 'exact.png', 'missing.png', 'dict-shaped.png'):
        assert media_store.media_is_referenced(unreferenced) is False, unreferenced
    # 不是合法文件名的输入永远视为“无引用”。
    for invalid in ('shared.png?token=abc', 'shared.png/', '..', '', None, 7):
        assert media_store.media_is_referenced(invalid) is False, invalid

    # 引用判定不依赖 media_assets 登记（迁移来的行没有登记）。
    assert media_store.count_media_assets('owner-a') == 0
    media_store.create({'id': 'media-unregistrd', 'mode': 'food', 'title': 'unregistered',
                        'images': ['/uploads/unregistered.png']}, 'owner-a')
    assert media_store.media_is_referenced('unregistered.png') is True
    assert media_store.count_media_assets('owner-a') == 0

    # 删除最后一条引用后不再被引用；删除其中一条共享引用时仍然被引用。
    media_store.create({'id': 'media-shared-002', 'mode': 'food', 'title': 'second referrer',
                        'images': ['/uploads/shared.png']}, 'owner-c')
    media_store.delete('media-exact-01', 'owner-a')
    assert media_store.media_is_referenced('shared.png') is True
    media_store.delete('media-shared-002', 'owner-c')
    assert media_store.media_is_referenced('shared.png') is False


def test_media_access_requires_exact_unregistered_reference(media_store):
    """metadata/images 中的相近文件名不能匹配另一个用户的未登记文件。"""
    owner = media_store.create_user('access-owner', 'access_owner', 'hash')
    other = media_store.create_user('access-other', 'access_other', 'hash')
    media_store.create({
        'id': 'access-owner-rec', 'mode': 'food', 'title': '相似文件名',
        'images': ['/uploads/secret.png.bak'],
        'metadata': {'images': [{'filename': 'secret.png.backup'}]},
    }, owner['id'])
    media_store.create({
        'id': 'access-other-rec', 'mode': 'food', 'title': '真实引用',
        'metadata': {'images': [{'filename': 'secret.png'}]},
    }, other['id'])

    assert media_store.check_media_access('secret.png', owner['id']) is False
    assert media_store.check_media_access('secret.png', other['id']) is True


def test_unregister_media_asset_only_frees_slot_of_matching_owner(media_store):
    media_store.register_media_asset('quota.png', 'owner-a')
    media_store.register_media_asset('shared-slot.png', 'owner-b')

    # 属主不匹配 / 缺失时不删除登记，配额名额保持占用。
    media_store.unregister_media_asset('quota.png', 'owner-b')
    media_store.unregister_media_asset('quota.png', None)
    media_store.unregister_media_asset('quota.png', '')
    assert media_store.count_media_assets('owner-a') == 1
    assert media_store.check_media_access('quota.png', 'owner-a') is True

    # 属主匹配时注销；重复调用与从未登记的文件名都是安全的空操作。
    media_store.unregister_media_asset('quota.png', 'owner-a')
    media_store.unregister_media_asset('quota.png', 'owner-a')
    media_store.unregister_media_asset('never-registered.png', 'owner-a')
    media_store.unregister_media_asset(None, 'owner-a')
    assert media_store.count_media_assets('owner-a') == 0
    # 其他属主的登记不受影响。
    assert media_store.count_media_assets('owner-b') == 1
    assert media_store.check_media_access('shared-slot.png', 'owner-b') is True


def test_image_list_filters_dangerous_values(client, auth_header):
    record = _create_record(client, auth_header, images=[
        '/uploads/ok.png',
        'javascript:alert(1)',
        '/uploads/x" onerror="alert(1)',
        'http://example.com/a.png',
        '/uploads/../etc/passwd',
    ])
    assert record['images'] == ['/uploads/ok.png', 'http://example.com/a.png']


# ── 上传：中文文件名 ──

def test_upload_with_cjk_filename_succeeds(client, auth_header):
    resp = client.post('/api/upload', data={'file': png_file('照片.jpg')},
                       content_type='multipart/form-data', headers=auth_header)
    assert resp.status_code == 200, resp.data
    body = json.loads(resp.data)
    assert body['url'].startswith('/uploads/')
    assert body['filename'].endswith('.jpg')


# ── 配置写入：分级授权 ──

def test_non_admin_config_write_cannot_touch_secrets(client):
    register_user(client, 'admin_owner')
    user_headers = register_user(client, 'normal_config_user')
    resp = client.post('/api/config', data=json.dumps({
        'aiApiKey': 'sk-attacker', 'storageProvider': 'aliyun', 'aliyunAccessKey': 'x',
        'apiBase': 'http://example.com',
        'coupleMode': True,
    }), content_type='application/json', headers=user_headers)
    assert resp.status_code == 200
    body = json.loads(resp.data)
    assert body['is_admin'] is False
    assert {'aiApiKey', 'storageProvider', 'aliyunAccessKey'} <= set(body['ignored'])

    config = json.loads(client.get('/api/config', headers=user_headers).data)
    assert config.get('apiBase') == 'http://example.com'
    # 情侣空间配置键已下线，即使发送也不会生效
    assert 'coupleMode' not in config
    assert 'aiApiKey' not in config or config.get('aiApiKey') in (None, '***')


def test_admin_can_write_global_config(client):
    admin_headers = register_user(client, 'admin_config_owner')
    resp = client.post('/api/config', data=json.dumps({'aiApiKey': 'sk-admin-key'}),
                       content_type='application/json', headers=admin_headers)
    assert resp.status_code == 200
    body = json.loads(resp.data)
    assert body['is_admin'] is True
    assert body['config']['aiApiKey'] == '***'
    assert body['ignored'] == []


# ── AI 故事：不接受“站点密钥 + 自定义主机”的组合 ──

def test_ai_story_rejects_caller_base_without_key(client, auth_header):
    _create_record(client, auth_header)
    resp = client.post('/api/ai/story', data=json.dumps({'api_base': 'http://127.0.0.1:9/v1'}),
                       content_type='application/json', headers=auth_header)
    assert resp.status_code == 400
    assert 'api_key' in json.loads(resp.data)['error']


def test_ai_story_rejects_private_api_base(client, auth_header):
    _create_record(client, auth_header)
    resp = client.post('/api/ai/story', data=json.dumps({
        'api_base': 'http://127.0.0.1:9/v1', 'api_key': 'sk-user-own-key',
    }), content_type='application/json', headers=auth_header)
    assert resp.status_code == 400
    assert '公网' in json.loads(resp.data)['error']


# ── 微信 mock 默认关闭 ──

def test_wechat_mock_login_disabled_by_default(client, monkeypatch):
    monkeypatch.delenv('WECHAT_MOCK_LOGIN', raising=False)
    resp = client.post('/api/wechat/login', data=json.dumps({}),
                       content_type='application/json')
    assert resp.status_code == 400
    assert 'token' not in json.loads(resp.data)


# ── 记录 ID 冲突：不能跨用户覆盖 ──

def test_record_id_conflict_across_users_is_rejected(client):
    first = register_user(client, 'conflict_owner_a')
    second = register_user(client, 'conflict_owner_b')
    client.post('/api/records', data=json.dumps({'id': 'shared_record_01', 'mode': 'food', 'title': 'A 的记录'}),
                content_type='application/json', headers=first)
    resp = client.post('/api/records', data=json.dumps({'id': 'shared_record_01', 'mode': 'food', 'title': 'B 的覆盖'}),
                       content_type='application/json', headers=second)
    assert resp.status_code == 409
    stored = json.loads(client.get('/api/records/shared_record_01', headers=first).data)
    assert stored['title'] == 'A 的记录'


# ── 导入：先校验后删除，脏数据不再破坏原数据 ──

def test_replace_import_with_invalid_item_keeps_existing_data(client, auth_header):
    _create_record(client, auth_header, id='keep_me_000001', title='原有记录')
    resp = client.post('/api/records/import', data=json.dumps({
        'records': [{'id': 'new_one_000001', 'mode': 'travel', 'title': '新记录'},
                    {'mode': 'travel', 'title': {'nested': 'object'}}],
        'replace': True,
    }), content_type='application/json', headers=auth_header)
    assert resp.status_code == 400
    records = json.loads(client.get('/api/records', headers=auth_header).data)
    ids = {r['id'] for r in records}
    assert 'keep_me_000001' in ids
    assert 'new_one_000001' not in ids


def test_import_regenerates_unsafe_ids(client, auth_header):
    resp = client.post('/api/records/import', data=json.dumps({
        'records': [{'id': '"><img src=x onerror=alert(1)>', 'mode': 'travel', 'title': '脏 ID 记录'}],
    }), content_type='application/json', headers=auth_header)
    assert resp.status_code == 200
    imported = json.loads(resp.data)['records'][0]
    assert imported['id'] != '"><img src=x onerror=alert(1)>'
    assert len(imported['id']) >= 8


def test_replace_import_rejects_duplicate_normalized_ids(client, auth_header):
    _create_record(client, auth_header, id='replace_original', title='原记录')
    resp = client.post('/api/records/import', json={
        'records': [
            {'id': 'duplicate_id_01', 'mode': 'travel', 'title': '第一条'},
            {'id': 'duplicate_id_01', 'mode': 'food', 'title': '重复 ID'},
        ],
        'replace': True,
    }, headers=auth_header)
    assert resp.status_code == 400
    assert '重复' in resp.get_json()['error']
    records = json.loads(client.get('/api/records', headers=auth_header).data)
    assert {record['id'] for record in records} == {'replace_original'}


def test_sqlite_replace_retains_expense_link_and_returns_diff(tmp_path):
    store = SQLiteRecordStore(str(tmp_path / 'replace.db'))
    try:
        store.create({'id': 'retained_record', 'mode': 'travel', 'title': '旧标题'}, 'owner-a')
        store.create({'id': 'removed_record', 'mode': 'food', 'title': '将删除'}, 'owner-a')
        store.create({'id': 'other_owner_record', 'mode': 'food', 'title': '他人记录'}, 'owner-b')
        store.create_expense({
            'id': 'retained_expense', 'record_id': 'retained_record',
            'amount': 88.5, 'category': '餐饮',
        }, 'owner-a')

        saved, removed = store.replace_records([
            {'id': 'retained_record', 'mode': 'travel', 'title': '新标题', 'revision': 1},
            {'id': 'new_record', 'mode': 'food', 'title': '新记录'},
        ], 'owner-a')

        assert {record['id']: record['revision'] for record in saved} == {
            'retained_record': 2, 'new_record': 1,
        }
        assert [record['id'] for record in removed] == ['removed_record']
        assert store.get('retained_record', 'owner-a')['title'] == '新标题'
        assert store.get('removed_record', 'owner-a') is None
        assert store.get('other_owner_record', 'owner-b')['title'] == '他人记录'
        expense = store.list_expenses(record_id='retained_record', owner_id='owner-a')
        assert len(expense) == 1
        assert expense[0]['id'] == 'retained_expense'
        assert expense[0]['record_id'] == 'retained_record'
    finally:
        store.close()


def test_sqlite_replace_rolls_back_when_second_actual_write_fails(tmp_path):
    store = SQLiteRecordStore(str(tmp_path / 'replace-rollback.db'))
    try:
        store.create({'id': 'existing_record', 'mode': 'travel', 'title': '保持不变'}, 'owner-a')
        with store._connect() as conn:
            conn.execute("""
                CREATE TRIGGER fail_second_replace_insert
                BEFORE INSERT ON records WHEN NEW.id = 'second_new_record'
                BEGIN SELECT RAISE(ABORT, 'simulated second write failure'); END
            """)

        with pytest.raises(store.sqlite3.IntegrityError, match='simulated second write failure'):
            store.replace_records([
                {'id': 'first_new_record', 'mode': 'travel', 'title': '第一笔已写入'},
                {'id': 'second_new_record', 'mode': 'food', 'title': '第二笔写入失败'},
            ], 'owner-a')

        assert store.get('existing_record', 'owner-a')['title'] == '保持不变'
        assert store.get('first_new_record', 'owner-a') is None
        assert store.get('second_new_record', 'owner-a') is None
    finally:
        store.close()


def test_replace_import_owner_conflict_rolls_back_earlier_writes_and_media(client):
    first = register_user(client, 'replace_conflict_owner_a')
    second = register_user(client, 'replace_conflict_owner_b')
    _create_record(client, first, id='shared_replace_id', title='A 的记录')
    _create_record(client, second, id='owner_b_old_id', title='B 的旧记录',
                   images=['/uploads/owner-b-old.png'])
    old_asset = os.path.join(helpers.UPLOAD_FOLDER, 'owner-b-old.png')
    with open(old_asset, 'wb') as file:
        file.write(b'old asset')

    resp = client.post('/api/records/import', json={
        'records': [
            {'id': 'written_before_conflict', 'mode': 'travel', 'title': '不应提交'},
            {'id': 'shared_replace_id', 'mode': 'food', 'title': '越权覆盖'},
        ],
        'replace': True,
    }, headers=second)

    assert resp.status_code == 409
    assert json.loads(client.get('/api/records/owner_b_old_id', headers=second).data)['title'] == 'B 的旧记录'
    assert client.get('/api/records/written_before_conflict', headers=second).status_code == 404
    assert json.loads(client.get('/api/records/shared_replace_id', headers=first).data)['title'] == 'A 的记录'
    assert os.path.exists(old_asset)


def test_replace_import_releases_unreferenced_assets_after_commit(client, auth_header, monkeypatch):
    """清理覆盖全部旧记录（含保留记录丢弃的图片），且每一条都在存储事务提交之后执行。"""
    from backend.routes import records as records_route

    _create_record(client, auth_header, id='retained_asset_record', title='保留记录',
                   images=['/uploads/retained-asset.png', '/uploads/dropped-asset.png'])
    _create_record(client, auth_header, id='removed_asset_record', title='删除记录',
                   images=['/uploads/removed-asset.png'])
    retained_asset = os.path.join(helpers.UPLOAD_FOLDER, 'retained-asset.png')
    dropped_asset = os.path.join(helpers.UPLOAD_FOLDER, 'dropped-asset.png')
    removed_asset = os.path.join(helpers.UPLOAD_FOLDER, 'removed-asset.png')
    for path in (retained_asset, dropped_asset, removed_asset):
        with open(path, 'wb') as file:
            file.write(b'asset')

    store = helpers.get_record_store()
    owner_id = store.list_users()[0]['id']
    cleanup_committed = []
    original_cleanup = records_route.delete_record_assets

    def check_commit_then_cleanup(record):
        # 提交先于清理：被移除的记录已经不存在，保留记录已经是导入后的新版本。
        current = store.get(record['id'], owner_id)
        cleanup_committed.append((
            record['id'],
            current is None or current['title'] == '更新保留记录',
        ))
        original_cleanup(record)

    monkeypatch.setattr(records_route, 'delete_record_assets', check_commit_then_cleanup)
    resp = client.post('/api/records/import', json={
        'records': [{
            'id': 'retained_asset_record', 'mode': 'travel', 'title': '更新保留记录',
            'images': ['/uploads/retained-asset.png'],
        }],
        'replace': True,
    }, headers=auth_header)

    assert resp.status_code == 200, resp.data
    assert resp.get_json()['records'][0]['revision'] == 2
    assert sorted(cleanup_committed) == [
        ('removed_asset_record', True), ('retained_asset_record', True),
    ]
    assert os.path.exists(retained_asset)
    assert not os.path.exists(dropped_asset)
    assert not os.path.exists(removed_asset)


def test_json_replace_uses_one_save_and_preserves_other_owners(tmp_path, monkeypatch):
    store = JsonRecordStore(str(tmp_path / 'records.json'))
    store.create({'id': 'json_retained', 'mode': 'travel', 'title': '旧标题'}, 'owner-a')
    store.create({'id': 'json_removed', 'mode': 'food', 'title': '将删除'}, 'owner-a')
    store.create({'id': 'json_other', 'mode': 'food', 'title': '他人记录'}, 'owner-b')
    save_calls = []
    original_save = store._save

    def tracked_save(records):
        save_calls.append(records)
        original_save(records)

    monkeypatch.setattr(store, '_save', tracked_save)
    saved, removed = store.replace_records([
        {'id': 'json_retained', 'mode': 'travel', 'title': '新标题', 'revision': 1},
        {'id': 'json_new', 'mode': 'food', 'title': '新记录'},
    ], 'owner-a')

    assert len(save_calls) == 1
    assert {record['id']: record['revision'] for record in saved} == {
        'json_retained': 2, 'json_new': 1,
    }
    assert [record['id'] for record in removed] == ['json_removed']
    assert store.get('json_retained', 'owner-a')['title'] == '新标题'
    assert store.get('json_other', 'owner-b')['title'] == '他人记录'
    assert store.get('json_removed', 'owner-a') is None


def test_json_replace_save_failure_leaves_file_unchanged(tmp_path, monkeypatch):
    metadata_file = tmp_path / 'records.json'
    store = JsonRecordStore(str(metadata_file))
    store.create({'id': 'json_original', 'mode': 'travel', 'title': '原记录'}, 'owner-a')
    before = metadata_file.read_bytes()

    def fail_save(records):
        raise OSError('simulated JSON save failure')

    monkeypatch.setattr(store, '_save', fail_save)
    with pytest.raises(OSError, match='simulated JSON save failure'):
        store.replace_records([
            {'id': 'json_replacement', 'mode': 'food', 'title': '不应保存'},
        ], 'owner-a')

    assert metadata_file.read_bytes() == before


# ── 分享密码长度 ──

def test_share_password_minimum_length(client, auth_header):
    _create_record(client, auth_header)
    short = client.post('/api/share-links', data=json.dumps({'password': 'abcdefg'}),
                        content_type='application/json', headers=auth_header)
    assert short.status_code == 400
    long = client.post('/api/share-links', data=json.dumps({'password': 'abcdefgh'}),
                       content_type='application/json', headers=auth_header)
    assert long.status_code == 201


# ── 健康检查：只暴露状态，真实探活存储 ──

def test_health_exposes_only_status(client):
    resp = client.get('/api/health')
    assert resp.status_code == 200
    assert json.loads(resp.data) == {'status': 'ok'}


# ── store 缓存：同一连接配置复用实例，不同配置不复用 ──

def test_record_store_is_cached_per_connection_target(client):
    first = helpers.get_record_store()
    second = helpers.get_record_store()
    assert first is second
    assert first.health() is True

def test_ownerless_records_are_claimed_and_no_longer_shared(client):
    """启动维护把无主数据归给最早的管理员；之后产生的无主数据不再对所有人可见。"""
    admin_headers = register_user(client, 'orphan_admin')
    user_headers = register_user(client, 'orphan_user')
    store = helpers.get_record_store()
    admin = store.get_user_by_username('orphan_admin')

    store.create({'id': 'orphan_data_001', 'mode': 'travel', 'title': 'ORPHAN'}, '')
    assert store.claim_orphan_data(admin['id']) >= 1

    admin_ids = {r['id'] for r in json.loads(client.get('/api/records', headers=admin_headers).data)}
    user_ids = {r['id'] for r in json.loads(client.get('/api/records', headers=user_headers).data)}
    assert 'orphan_data_001' in admin_ids
    assert 'orphan_data_001' not in user_ids

    # 认领之后新出现的无主行也不会被其他用户看到或删除
    store.create({'id': 'stray_orphan_01', 'mode': 'travel', 'title': 'STRAY'}, '')
    user_ids = {r['id'] for r in json.loads(client.get('/api/records', headers=user_headers).data)}
    assert 'stray_orphan_01' not in user_ids
    assert client.delete('/api/records/stray_orphan_01', headers=user_headers).status_code == 404


def test_import_record_cap(client, auth_header, monkeypatch):
    monkeypatch.setenv('MAX_IMPORT_RECORDS', '2')
    too_many = client.post('/api/records/import', data=json.dumps({
        'records': [{'mode': 'travel', 'title': f'批量 {i}'} for i in range(3)],
    }), content_type='application/json', headers=auth_header)
    assert too_many.status_code == 400
    assert '最多 2 条' in json.loads(too_many.data)['error']

    ok = client.post('/api/records/import', data=json.dumps({
        'records': [{'mode': 'travel', 'title': f'批量 {i}'} for i in range(2)],
    }), content_type='application/json', headers=auth_header)
    assert ok.status_code == 200


def test_upload_quota_and_batch_cap(client, auth_header, monkeypatch):
    monkeypatch.setenv('MEDIA_QUOTA_FILES', '1')
    first = client.post('/api/upload', data={'file': png_file('quota1.png')},
                        content_type='multipart/form-data', headers=auth_header)
    assert first.status_code == 200
    second = client.post('/api/upload', data={'file': png_file('quota2.png')},
                         content_type='multipart/form-data', headers=auth_header)
    assert second.status_code == 413
    assert '上限' in json.loads(second.data)['error']

    # 单批文件数上限（配额调高后单独验证批量上限）
    monkeypatch.setenv('MEDIA_QUOTA_FILES', '5000')
    monkeypatch.setenv('MAX_BATCH_UPLOAD_FILES', '1')
    batch = client.post('/api/upload/batch', data={
        'files': [png_file('batch1.png'), png_file('batch2.png')],
    }, content_type='multipart/form-data', headers=auth_header)
    assert batch.status_code == 413
