"""Regression tests for the security fixes: traversal, XSS input sanitizing, config gating,
AI key exfiltration, wechat mock, cross-user record ids, import validation, share password, health, store cache."""
import json
import os

import pytest

from backend import helpers
from backend.auth import hash_password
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
    resp = client.post('/api/records', data=json.dumps({
        'id': 'delete_asset_0001', 'mode': 'food', 'title': '带图记录',
        'images': ['/uploads/real-photo.png'],
    }), content_type='application/json', headers=auth_header)
    assert resp.status_code in (200, 201), resp.data

    assert client.delete('/api/records/delete_asset_0001', headers=auth_header).status_code == 200
    assert not target.exists()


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
