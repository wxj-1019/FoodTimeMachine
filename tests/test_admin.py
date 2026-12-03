"""
足迹 - 管理员后台 API 单元测试
"""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import uuid
import zipfile

import pytest

from tests.conftest import PNG_1PX, register_user


class TestAdminAuth:
    """管理后台认证检查"""

    def test_overview_requires_auth(self, client):
        resp = client.get('/api/admin/overview')
        assert resp.status_code == 401

    def test_layout_requires_auth(self, client):
        resp = client.get('/api/admin/layout')
        assert resp.status_code == 401

    def test_db_status_requires_auth(self, client):
        resp = client.get('/api/admin/db/status')
        assert resp.status_code == 401

    def test_storage_status_requires_auth(self, client):
        resp = client.get('/api/admin/storage/status')
        assert resp.status_code == 401


class TestAdminEndpoints:
    """管理后台功能接口测试"""

    def test_overview_success(self, client, auth_header, sample_record):
        # 创建一条记录
        client.post(
            '/api/records',
            data=json.dumps(sample_record),
            content_type='application/json',
            headers=auth_header
        )

        resp = client.get('/api/admin/overview', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data['success'] is True
        assert data['records']['total'] >= 1
        assert 'system' in data
        assert 'storage_provider' in data['system']
        assert 'db_type' in data['system']

    def test_layout_config_crud(self, client, auth_header):
        # 初始读取
        resp = client.get('/api/admin/layout', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data['success'] is True

        # 保存排版配置
        custom_layout = {
            'siteTitle': '定制足迹',
            'logoEmoji': '🏔️',
            'defaultFilter': 'travel',
            'cardLayout': 'masonry',
            'visibleFeatures': ['map', 'replay', 'timeline']
        }
        post_resp = client.post(
            '/api/admin/layout',
            data=json.dumps({'layout': custom_layout}),
            content_type='application/json',
            headers=auth_header
        )
        assert post_resp.status_code == 200
        post_data = json.loads(post_resp.data)
        assert post_data['layout']['siteTitle'] == '定制足迹'

        # 再次读取验证
        get_resp = client.get('/api/admin/layout', headers=auth_header)
        get_data = json.loads(get_resp.data)
        assert get_data['layout']['siteTitle'] == '定制足迹'
        assert get_data['layout']['cardLayout'] == 'masonry'

    def test_db_status(self, client, auth_header):
        resp = client.get('/api/admin/db/status', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data['success'] is True
        assert data['healthy'] is True
        assert 'driver' in data

    def test_db_test_invalid_url(self, client, auth_header):
        resp = client.post(
            '/api/admin/db/test',
            data=json.dumps({'dbUrl': 'mysql://localhost:3306/test'}),
            content_type='application/json',
            headers=auth_header
        )
        assert resp.status_code == 400
        data = json.loads(resp.data)
        assert data['success'] is False

    def test_storage_status_and_local_test(self, client, auth_header):
        # 状态获取
        resp = client.get('/api/admin/storage/status', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data['success'] is True
        assert 'active_provider' in data

        # 本地读写测试
        test_resp = client.post(
            '/api/admin/storage/test',
            data=json.dumps({'provider': 'local'}),
            content_type='application/json',
            headers=auth_header
        )
        assert test_resp.status_code == 200
        test_data = json.loads(test_resp.data)
        assert test_data['success'] is True

    def test_backup_snapshot(self, client, auth_header, sample_record):
        client.post(
            '/api/records',
            data=json.dumps(sample_record),
            content_type='application/json',
            headers=auth_header
        )

        resp = client.get('/api/admin/backup', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert 'records' in data
        assert len(data['records']) >= 1
        assert 'features' in data
        assert 'export_time' in data


# ────────────────── RBAC 管理员权限 ──────────────────

class TestAdminRBAC:
    """管理员角色隔离：非管理员访问 /api/admin/* 应被 403 拒绝"""

    def test_first_user_is_admin(self, client):
        """首个注册用户自动成为管理员"""
        resp = client.post('/api/auth/register',
                           data=json.dumps({'username': 'first_admin', 'password': 'testpass123'}),
                           content_type='application/json')
        assert resp.status_code == 201
        assert json.loads(resp.data)['user']['is_admin'] is True

    def test_second_user_is_not_admin(self, client, auth_header):
        """第二个注册用户不是管理员，登录响应应体现"""
        resp = client.post('/api/auth/register',
                           data=json.dumps({'username': 'plain_jane', 'password': 'testpass123'}),
                           content_type='application/json')
        assert resp.status_code == 201
        assert json.loads(resp.data)['user']['is_admin'] is False

    def test_non_admin_gets_403(self, client):
        """非管理员访问管理接口被拒"""
        # 第一个是管理员（不使用），注册第二个普通用户
        client.post('/api/auth/register',
                    data=json.dumps({'username': 'admin_root', 'password': 'testpass123'}),
                    content_type='application/json')
        resp = client.post('/api/auth/login',
                           data=json.dumps({'username': 'plain_bob', 'password': 'testpass123'}),
                           content_type='application/json')
        # plain_bob 尚未注册，先注册
        resp = client.post('/api/auth/register',
                           data=json.dumps({'username': 'plain_bob', 'password': 'testpass123'}),
                           content_type='application/json')
        token = json.loads(resp.data)['token']
        headers = {'Authorization': f'Bearer {token}'}
        assert client.get('/api/admin/overview', headers=headers).status_code == 403
        assert client.get('/api/admin/backup/full', headers=headers).status_code == 403
        assert client.get('/api/admin/db/status', headers=headers).status_code == 403

    def test_admin_username_env_promotes(self, client, monkeypatch):
        """ADMIN_USERNAMES 环境变量可提权后续用户"""
        client.post('/api/auth/register',
                    data=json.dumps({'username': 'founder', 'password': 'testpass123'}),
                    content_type='application/json')
        monkeypatch.setenv('ADMIN_USERNAMES', 'super_grace')
        resp = client.post('/api/auth/register',
                           data=json.dumps({'username': 'super_grace', 'password': 'testpass123'}),
                           content_type='application/json')
        token = json.loads(resp.data)['token']
        headers = {'Authorization': f'Bearer {token}'}
        assert client.get('/api/admin/overview', headers=headers).status_code == 200


def test_legacy_db_admin_backfill(tmp_path):
    """旧库（无 is_admin 列）迁移时，最早注册用户自动回填为管理员"""
    import sqlite3
    from backend.database import SQLiteRecordStore

    db = tmp_path / 'legacy.db'
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE records (
            id TEXT PRIMARY KEY,
            mode TEXT DEFAULT 'travel',
            title TEXT,
            description TEXT,
            location TEXT,
            latitude REAL,
            longitude REAL,
            date TEXT,
            rating INTEGER,
            price REAL,
            tags TEXT,
            metadata TEXT,
            images TEXT,
            owner_id TEXT,
            revision INTEGER DEFAULT 1,
            created_at TEXT,
            updated_at TEXT
        );
        INSERT INTO users VALUES ('u1', 'old_first', 'x', '2020-01-01T00:00:00');
        INSERT INTO users VALUES ('u2', 'old_second', 'x', '2021-01-01T00:00:00');
    """)
    conn.commit()
    conn.close()

    store = SQLiteRecordStore(str(db))
    first = store.get_user_by_id('u1')
    second = store.get_user_by_id('u2')
    assert first['is_admin'] == 1   # 最早用户回填为管理员
    assert second['is_admin'] == 0


def test_backup_includes_expenses_and_share_links(client, auth_header):
    """全量备份应包含费用与分享链接，并可在恢复时重建；冲突记录如实上报。"""
    import io as _io
    import json as _json
    import zipfile as _zipfile

    record = client.post('/api/records', headers=auth_header, json={
        'id': 'backup_record_01', 'mode': 'food', 'title': '备份餐厅', 'amount': 1,
    })
    assert record.status_code == 201, record.data
    expense = client.post('/api/expenses', headers=auth_header, json={
        'id': 'backup_expense_01', 'amount': 66.5, 'category': '餐饮', 'description': '备份费用',
    })
    assert expense.status_code == 201, expense.data
    share = client.post('/api/share-links', headers=auth_header, json={'password': 'backup123'})
    assert share.status_code == 201, share.data
    token = _json.loads(share.data)['token']

    backup = client.get('/api/admin/backup/full', headers=auth_header)
    assert backup.status_code == 200
    archive = _zipfile.ZipFile(_io.BytesIO(backup.data))
    names = archive.namelist()
    assert {'records.json', 'features.json', 'expenses.json', 'share_links.json'} <= set(names)
    manifest = _json.loads(archive.read('manifest.json'))
    assert manifest['expense_count'] == 1 and manifest['share_link_count'] == 1

    # 清空数据后恢复
    assert client.delete('/api/records/backup_record_01', headers=auth_header).status_code == 200
    assert client.delete('/api/expenses/backup_expense_01', headers=auth_header).status_code == 200
    assert client.delete(f'/api/share-links/{token}', headers=auth_header).status_code == 200

    restore = client.post(
        '/api/admin/restore/full',
        headers=auth_header,
        data={'file': (_io.BytesIO(backup.data), 'backup.zip')},
        content_type='multipart/form-data',
    )
    assert restore.status_code == 200, restore.data
    body = _json.loads(restore.data)
    assert body['records_restored'] == 1
    assert body['expenses_restored'] == 1
    # 分享链接采用软删除保留审计，因此已存在的链接不会被重复创建
    assert body['share_links_restored'] == 0
    assert body['skipped_records'] == []

    assert client.get('/api/records/backup_record_01', headers=auth_header).status_code == 200
    expenses = _json.loads(client.get('/api/expenses', headers=auth_header).data)
    assert [e['id'] for e in expenses] == ['backup_expense_01']
    # 被撤销（软删除）的链接保持撤销状态，恢复不会悄悄复活它
    assert client.post(f'/api/share/{token}', json={'password': 'backup123'}).status_code == 404

    # 再次恢复：已存在的记录/费用/分享均被跳过，不会重复
    again = _json.loads(client.post(
        '/api/admin/restore/full',
        headers=auth_header,
        data={'file': (_io.BytesIO(backup.data), 'backup.zip')},
        content_type='multipart/form-data',
    ).data)
    assert again['expenses_restored'] == 0 and again['share_links_restored'] == 0
    assert len(_json.loads(client.get('/api/expenses', headers=auth_header).data)) == 1

    # 构造一份带新令牌的备份：验证分享链接的创建路径（保留密码哈希）
    template = _json.loads(archive.read('share_links.json'))[0]
    fresh_link = dict(template, token='restored_token_01', revoked=False, expires_at=None)
    crafted = _io.BytesIO()
    with _zipfile.ZipFile(crafted, 'w', _zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            if name == 'share_links.json':
                zf.writestr(name, _json.dumps([fresh_link], ensure_ascii=False))
            elif name != 'manifest.json':
                zf.writestr(name, archive.read(name))
    restore_new = _json.loads(client.post(
        '/api/admin/restore/full',
        headers=auth_header,
        data={'file': (_io.BytesIO(crafted.getvalue()), 'backup.zip')},
        content_type='multipart/form-data',
    ).data)
    assert restore_new['share_links_restored'] == 1
    assert restore_new['checksum_status'] == 'unavailable'
    assert client.post('/api/share/restored_token_01', json={'password': 'backup123'}).status_code == 200


@contextmanager
def _isolated_sqlite_client(root, monkeypatch):
    """为源/目标恢复演练创建完全隔离的真实 Flask API 与 SQLite 环境。"""
    from backend import app as app_module
    from backend import database as database_module
    from backend import helpers as helpers_module

    root.mkdir(parents=True, exist_ok=True)
    upload_dir = root / 'uploads'
    upload_dir.mkdir()
    monkeypatch.setattr(helpers_module, 'METADATA_FILE', str(root / 'records.json'))
    monkeypatch.setattr(helpers_module, 'UPLOAD_FOLDER', str(upload_dir))
    monkeypatch.setattr(app_module, 'UPLOAD_FOLDER', str(upload_dir))
    monkeypatch.setattr(database_module, 'RUNTIME_CONFIG_FILE', str(root / 'runtime_config.json'))
    monkeypatch.setattr(database_module, 'RUNTIME_SECRETS_FILE', str(root / 'runtime_secrets.json'))
    monkeypatch.setenv('DB_TYPE', 'sqlite')
    monkeypatch.setenv('DB_NAME', str(root / 'footprint.db'))
    monkeypatch.setenv('STORAGE_PROVIDER', 'local')
    monkeypatch.setenv('ALLOW_REGISTRATION', 'true')
    monkeypatch.setenv('JWT_SECRET_KEY', 'backup-recovery-test-secret-1234567890')
    monkeypatch.setenv('MIN_FREE_DISK_MB', '0')

    app = app_module.create_app()
    app.config['TESTING'] = True
    for limiter in app.extensions.get('limiter', set()):
        limiter.enabled = False
    with app.test_client() as client:
        yield client


def _synthetic_recovery_archive(case=None, with_manifest=True):
    """构造小但完整的 v1 备份，可按用例注入一种预检错误。"""
    media = b'unique-recovery-media-payload-for-crc-and-hash'
    filename = 'incoming.png'
    records = [{
        'id': 'incoming_01', 'mode': 'food', 'title': '待恢复餐厅',
        'description': '预检测试', 'date': '2026-01-02', 'rating': 5,
        'tags': ['测试'], 'images': [f'/uploads/{filename}?download=1#fragment'],
        'metadata': {'images': [
            {'filename': filename, 'storage_provider': 'local'},
            {'filename': 'cloud-only.png', 'storage_provider': 'aws'},
        ]},
        'revision': 1, 'createdAt': '2026-01-02T03:04:05', 'updatedAt': None,
    }]
    features = {'custom_foods': [{'name': '备份菜'}]}
    expenses = [{
        'id': 'incoming_expense_01', 'record_id': 'incoming_01', 'mode': 'food',
        'category': '餐饮', 'amount': 66.5, 'currency': 'CNY',
        'description': '关联费用', 'date': '2026-01-02',
        'created_at': '2026-01-02T03:05:06',
    }]
    share_links = [{
        'token': 'incoming_share_token', 'mode_filter': 'food',
        'high_score_only': True, 'password_hash': None,
        'revoked': False, 'created_at': '2026-01-02T03:06:07', 'expires_at': None,
    }]
    manifest = {
        'version': '1.0', 'type': 'footprint_disaster_recovery_backup',
        'export_time': '2026-01-02T03:07:08Z', 'user': 'source',
        'record_count': 1, 'features_count': 1, 'expense_count': 1,
        'share_link_count': 1, 'media_count': 1, 'expected_media_count': 1,
        'media': [{
            'name': filename, 'archive': f'media/{filename}',
            'size': len(media), 'sha256': hashlib.sha256(media).hexdigest(),
        }],
        'missing_media': [],
    }
    if case == 'json_type':
        features = []
        manifest['features_count'] = 0
    elif case == 'count':
        manifest['record_count'] = 2
    elif case == 'size':
        manifest['media'][0]['size'] += 1
    elif case == 'sha256':
        original = manifest['media'][0]['sha256']
        manifest['media'][0]['sha256'] = ('0' if original[0] != '0' else '1') + original[1:]

    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_STORED) as archive:
        archive.writestr('records.json', json.dumps(records, ensure_ascii=False))
        archive.writestr('features.json', json.dumps(features, ensure_ascii=False))
        archive.writestr('expenses.json', json.dumps(expenses, ensure_ascii=False))
        archive.writestr('share_links.json', json.dumps(share_links, ensure_ascii=False))
        if case != 'missing_media':
            archive.writestr(f'media/{filename}', media)
        if with_manifest:
            archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
    content = output.getvalue()
    if case == 'crc':
        # ZIP_STORED 让媒体字节可直接定位；只改实体，保留旧 CRC。
        corrupted = bytearray(content)
        offset = corrupted.index(media)
        corrupted[offset] ^= 0xFF
        content = bytes(corrupted)
    return content


def test_full_backup_sqlite_source_to_empty_target_real_api(tmp_path, monkeypatch):
    """两个隔离 SQLite 环境通过真实 API 完成带密码分享和媒体的灾备恢复。"""
    source_upload = None
    source_image_url = None
    with _isolated_sqlite_client(tmp_path / 'source', monkeypatch) as source:
        source_auth = register_user(source, 'backup_source')
        uploaded = source.post('/api/upload', headers=source_auth, data={
            'file': (io.BytesIO(PNG_1PX), 'linked-photo.png'),
        }, content_type='multipart/form-data')
        assert uploaded.status_code == 200, uploaded.data
        source_upload = uploaded.get_json()
        source_image_url = source_upload['url'] + '?from=source#backup'

        created = source.post('/api/records', headers=source_auth, json={
            'id': 'drill_record_0001', 'mode': 'food', 'title': '源库餐厅',
            'description': '跨空库恢复', 'location': '上海', 'date': '2026-02-03',
            'rating': 5, 'tags': ['本帮菜'], 'images': [source_image_url],
            'metadata': {'images': [
                source_upload,
                {
                    'filename': 'cloud-must-not-be-local.jpg',
                    'storage_key': 'cloud-must-not-be-local.jpg',
                    'storage_provider': 'aws',
                    'url': 'https://example.invalid/cloud-must-not-be-local.jpg',
                },
            ]},
        })
        assert created.status_code == 201, created.data
        expense = source.post('/api/expenses', headers=source_auth, json={
            'id': 'drill_expense_001', 'record_id': 'drill_record_0001',
            'mode': 'food', 'amount': 128.5, 'category': '餐饮',
            'currency': 'CNY', 'description': '关联晚餐', 'date': '2026-02-03',
        })
        assert expense.status_code == 201, expense.data
        feature = source.put('/api/features/custom_foods', headers=source_auth, json={
            'data': [{'name': '红烧狮子头', 'note': '恢复后仍在'}],
        })
        assert feature.status_code == 200, feature.data
        share = source.post('/api/share-links', headers=source_auth, json={
            'modeFilter': 'food', 'highScoreOnly': True, 'password': 'drillpass9527',
        })
        assert share.status_code == 201, share.data
        source_share = share.get_json()

        backup = source.get('/api/admin/backup/full', headers=source_auth)
        assert backup.status_code == 200, backup.data
        archive_bytes = backup.data

    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['version'] == '1.0'
        assert manifest['record_count'] == 1
        assert manifest['features_count'] == 1
        assert manifest['expense_count'] == 1
        assert manifest['share_link_count'] == 1
        assert manifest['expected_media_count'] == 1
        assert manifest['media_count'] == 1
        assert manifest['missing_media'] == []
        assert len(manifest['media']) == 1
        descriptor = manifest['media'][0]
        assert descriptor['name'] == source_upload['filename']
        assert descriptor['archive'] == f"media/{source_upload['filename']}"
        assert descriptor['size'] == len(PNG_1PX)
        assert descriptor['sha256'] == hashlib.sha256(PNG_1PX).hexdigest()
        assert archive.read(descriptor['archive']) == PNG_1PX
        assert 'cloud-must-not-be-local.jpg' not in archive.namelist()

    target_upload_dir = tmp_path / 'target' / 'uploads'
    with _isolated_sqlite_client(tmp_path / 'target', monkeypatch) as target:
        target_auth = register_user(target, 'backup_target')
        assert target.get('/api/records', headers=target_auth).get_json() == []
        assert target.get('/api/expenses', headers=target_auth).get_json() == []
        assert target.get('/api/features', headers=target_auth).get_json()['features'] == {}
        assert target.get('/api/share-links', headers=target_auth).get_json()['links'] == []
        assert list(target_upload_dir.iterdir()) == []

        restored = target.post('/api/admin/restore/full', headers=target_auth, data={
            'file': (io.BytesIO(archive_bytes), 'source-backup.zip'),
        }, content_type='multipart/form-data')
        assert restored.status_code == 200, restored.data
        result = restored.get_json()
        assert result['success'] is True
        assert result['checksum_status'] == 'verified'
        assert result['partial'] is False
        assert result['records_restored'] == 1
        assert result['features_restored'] == 1
        assert result['expenses_restored'] == 1
        assert result['share_links_restored'] == 1
        assert result['media_restored'] == 1
        assert result['missing_media'] == []
        assert result['skipped_records'] == []
        assert result['skipped_features'] == []
        assert result['skipped_expenses'] == []
        assert result['skipped_share_links'] == []

        record_response = target.get('/api/records/drill_record_0001', headers=target_auth)
        assert record_response.status_code == 200
        target_record = record_response.get_json()
        assert target_record['title'] == '源库餐厅'
        assert target_record['images'] == [source_image_url]
        assert target_record['metadata']['images'][0]['filename'] == source_upload['filename']
        expenses = target.get('/api/expenses', headers=target_auth).get_json()
        assert len(expenses) == 1
        assert expenses[0]['id'] == 'drill_expense_001'
        assert expenses[0]['record_id'] == 'drill_record_0001'
        assert expenses[0]['amount'] == 128.5
        feature = target.get('/api/features/custom_foods', headers=target_auth).get_json()
        assert feature['data'] == [{'name': '红烧狮子头', 'note': '恢复后仍在'}]

        links = target.get('/api/share-links', headers=target_auth).get_json()['links']
        assert len(links) == 1
        assert links[0]['token'] == source_share['token']
        assert links[0]['mode_filter'] == 'food'
        assert bool(links[0]['high_score_only']) is True
        assert links[0]['has_password'] is True
        assert target.post(
            f"/api/share/{source_share['token']}", json={'password': 'wrong-pass'},
        ).status_code == 401
        public = target.post(
            f"/api/share/{source_share['token']}", json={'password': 'drillpass9527'},
        )
        assert public.status_code == 200, public.data
        assert [item['id'] for item in public.get_json()['records']] == ['drill_record_0001']

        target_media = target_upload_dir / source_upload['filename']
        assert target_media.read_bytes() == PNG_1PX
        assert hashlib.sha256(target_media.read_bytes()).hexdigest() == descriptor['sha256']
        direct = target.get(f"/uploads/{source_upload['filename']}", headers=target_auth)
        assert direct.status_code == 200 and direct.data == PNG_1PX
        shared_media_url = public.get_json()['records'][0]['images'][0]
        shared_media = target.get(shared_media_url)
        assert shared_media.status_code == 200 and shared_media.data == PNG_1PX


def test_backup_missing_media_is_explicit_and_restore_is_partial(client, auth_header):
    created = client.post('/api/records', headers=auth_header, json={
        'id': 'backup_missing_01', 'mode': 'food', 'title': '缺图记录',
        'images': [
            '/uploads/missing-local.png?size=original#preview',
            'https://cloud.example.invalid/uploads/cloud-only.png',
        ],
        'metadata': {'images': [{
            'filename': 'cloud-only.png', 'storage_provider': 'qiniu',
            'url': 'https://cloud.example.invalid/uploads/cloud-only.png',
        }]},
    })
    assert created.status_code == 201, created.data
    backup = client.get('/api/admin/backup/full', headers=auth_header)
    assert backup.status_code == 200
    with zipfile.ZipFile(io.BytesIO(backup.data)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['media_count'] == 0
        assert manifest['expected_media_count'] == 1
        assert manifest['media'] == []
        assert manifest['missing_media'] == ['missing-local.png']

    restored = client.post('/api/admin/restore/full', headers=auth_header, data={
        'file': (io.BytesIO(backup.data), 'missing-media.zip'),
    }, content_type='multipart/form-data')
    assert restored.status_code == 200, restored.data
    body = restored.get_json()
    assert body['checksum_status'] == 'verified'
    assert body['missing_media'] == ['missing-local.png']
    assert body['media_restored'] == 0
    assert body['partial'] is True
    assert '缺失媒体' in body['message']


def test_legacy_archive_restores_with_checksum_unavailable(client, auth_header):
    archive_bytes = _synthetic_recovery_archive(with_manifest=False)
    response = client.post('/api/admin/restore/full', headers=auth_header, data={
        'file': (io.BytesIO(archive_bytes), 'legacy.zip'),
    }, content_type='multipart/form-data')
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['checksum_status'] == 'unavailable'
    assert body['partial'] is False
    assert body['records_restored'] == 1
    assert body['features_restored'] == 1
    assert body['expenses_restored'] == 1
    assert body['share_links_restored'] == 1
    assert body['media_restored'] == 1
    assert body['missing_media'] == []
    assert client.get('/api/records/incoming_01', headers=auth_header).status_code == 200
    assert client.post('/api/share/incoming_share_token', json={}).status_code == 200


@pytest.mark.parametrize('case', ['crc', 'json_type', 'count', 'missing_media', 'size', 'sha256'])
def test_restore_invalid_archive_preflight_leaves_target_unchanged(client, auth_header, case, tmp_path):
    """任一整包预检失败都必须 400，且既有记录与媒体保持原样。"""
    from backend import helpers as helpers_module

    keep = client.post('/api/records', headers=auth_header, json={
        'id': 'target_keep_01', 'mode': 'travel', 'title': '目标原记录',
    })
    assert keep.status_code == 201, keep.data
    existing_media = tmp_path / 'uploads' / 'keep.png'
    existing_media.write_bytes(b'do-not-change-existing-media')
    archive_bytes = _synthetic_recovery_archive(case)

    response = client.post('/api/admin/restore/full', headers=auth_header, data={
        'file': (io.BytesIO(archive_bytes), f'{case}.zip'),
    }, content_type='multipart/form-data')
    assert response.status_code == 400, response.data
    assert 'error' in response.get_json()

    unchanged = client.get('/api/records/target_keep_01', headers=auth_header).get_json()
    assert unchanged['title'] == '目标原记录'
    assert unchanged['revision'] == 1
    assert client.get('/api/records/incoming_01', headers=auth_header).status_code == 404
    assert client.get('/api/expenses', headers=auth_header).get_json() == []
    assert client.get('/api/features/custom_foods', headers=auth_header).get_json()['data'] == []
    assert client.post('/api/share/incoming_share_token', json={}).status_code == 404
    assert existing_media.read_bytes() == b'do-not-change-existing-media'
    assert not (tmp_path / 'uploads' / 'incoming.png').exists()
    assert helpers_module.UPLOAD_FOLDER == str(tmp_path / 'uploads')


# ────────────────── 恢复预演 / 暂存媒体 / 真实失败 ──────────────────

def _restore_archive(records, features=None, expenses=None, share_links=None,
                     media=None, with_manifest=True):
    """按记录引用自动生成一致 manifest 的恢复归档。"""
    features = features or {}
    expenses = expenses or []
    share_links = share_links or []
    media = media or {}

    referenced = set()
    for record in records:
        for image in record.get('images') or []:
            if isinstance(image, str) and image.startswith('/uploads/'):
                name = image[len('/uploads/'):].split('?')[0].split('#')[0]
                if name:
                    referenced.add(name)
    assert referenced == set(media), (referenced, set(media))

    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_STORED) as archive:
        archive.writestr('records.json', json.dumps(records, ensure_ascii=False))
        archive.writestr('features.json', json.dumps(features, ensure_ascii=False))
        archive.writestr('expenses.json', json.dumps(expenses, ensure_ascii=False))
        archive.writestr('share_links.json', json.dumps(share_links, ensure_ascii=False))
        for name, content in media.items():
            archive.writestr(f'media/{name}', content)
        if with_manifest:
            descriptors = [
                {
                    'name': name,
                    'archive': f'media/{name}',
                    'size': len(content),
                    'sha256': hashlib.sha256(content).hexdigest(),
                }
                for name, content in sorted(media.items())
            ]
            manifest = {
                'version': '1.0',
                'type': 'footprint_disaster_recovery_backup',
                'record_count': len(records),
                'features_count': len(features),
                'expense_count': len(expenses),
                'share_link_count': len(share_links),
                'media_count': len(descriptors),
                'expected_media_count': len(media),
                'media': descriptors,
                'missing_media': [],
            }
            archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
    return output.getvalue()


def _post_restore(client, headers, archive_bytes, query='', filename='restore.zip'):
    return client.post(
        f'/api/admin/restore/full{query}',
        headers=headers,
        data={'file': (io.BytesIO(archive_bytes), filename)},
        content_type='multipart/form-data',
    )


def test_restore_dry_run_reports_counts_and_conflicts_without_writes(client, auth_header, tmp_path):
    """dry_run 必须返回完整预览，且不写数据库、不触碰任何媒体/缩略图。"""
    upload_dir = tmp_path / 'uploads'
    upload_dir.mkdir(exist_ok=True)
    (upload_dir / 'keep.png').write_bytes(b'target-old-keep')
    (upload_dir / 'conflict.png').write_bytes(b'target-old-conflict')
    thumb_dir = upload_dir / '.thumbnails'
    thumb_dir.mkdir()
    (thumb_dir / 'keep.png.webp').write_bytes(b'target-thumb-sentinel')

    assert client.post('/api/records', headers=auth_header, json={
        'id': 'dry_update_01', 'mode': 'food', 'title': '旧标题',
    }).status_code == 201
    assert client.post('/api/records', headers=auth_header, json={
        'id': 'dry_conflict_01', 'mode': 'food', 'title': '冲突前标题',
    }).status_code == 201
    bumped = client.put('/api/records/dry_conflict_01', headers=auth_header, json={
        'title': '已改两次',
    })
    assert bumped.status_code == 200 and bumped.get_json()['revision'] == 2

    assert client.put('/api/features/custom_foods', headers=auth_header, json={
        'data': [{'name': '旧特性'}],
    }).status_code == 200
    assert client.post('/api/expenses', headers=auth_header, json={
        'id': 'dry_expense_keep', 'amount': 12.5, 'category': '餐饮',
    }).status_code == 201
    existing_share = client.post('/api/share-links', headers=auth_header, json={})
    assert existing_share.status_code == 201
    existing_token = existing_share.get_json()['token']

    archive_bytes = _restore_archive(
        records=[
            {
                'id': 'dry_update_01', 'mode': 'food', 'title': '新的更新标题',
                'images': ['/uploads/keep.png'], 'revision': 1,
            },
            {
                'id': 'dry_conflict_01', 'mode': 'food', 'title': '归档冲突标题',
                'images': ['/uploads/conflict.png'], 'revision': 1,
            },
            {
                'id': 'dry_new_01', 'mode': 'food', 'title': '全新记录',
                'images': ['/uploads/new.png'], 'revision': 1,
            },
        ],
        features={
            'custom_foods': [{'name': '新特性'}],
            'new_feature': {'enabled': True},
        },
        expenses=[
            {'id': 'dry_expense_keep', 'amount': 99.0, 'category': '餐饮'},
            {'id': 'dry_expense_new', 'amount': 5.0, 'category': '交通'},
        ],
        share_links=[
            {
                'token': existing_token, 'mode_filter': 'food',
                'high_score_only': False, 'password_hash': None,
                'revoked': False, 'created_at': '2026-01-01T00:00:00',
                'expires_at': None,
            },
            {
                'token': 'dry_share_new', 'mode_filter': 'all',
                'high_score_only': False, 'password_hash': None,
                'revoked': False, 'created_at': '2026-01-01T00:00:00',
                'expires_at': None,
            },
        ],
        media={
            'keep.png': b'archive-keep',
            'conflict.png': b'archive-conflict',
            'new.png': b'archive-new',
        },
    )

    response = _post_restore(client, auth_header, archive_bytes, query='?dry_run=1')
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['success'] is True and body['dry_run'] is True
    assert body['checksum_status'] == 'verified'
    assert body['missing_media'] == []
    assert body['records']['would_create'] == 1
    assert body['records']['would_update'] == 1
    assert body['records']['would_skip'] == 1
    assert body['records']['conflicts'] == [{
        'id': 'dry_conflict_01', 'supplied_revision': 1, 'current_revision': 2,
    }]
    assert body['features'] == {'would_create': 1, 'would_update': 1}
    assert body['expenses'] == {'would_create': 1, 'would_skip': 1}
    assert body['share_links'] == {'would_create': 1, 'would_skip': 1}
    assert body['media'] == {
        'would_publish': 1, 'would_fill_missing': 1, 'would_skip': 1,
    }
    assert body['details']['media'] == {
        'would_publish': ['keep.png'],
        'would_fill_missing': ['new.png'],
        'would_skip': ['conflict.png'],
    }

    # 数据库与文件均保持原样。
    unchanged_update = client.get('/api/records/dry_update_01', headers=auth_header).get_json()
    assert unchanged_update['title'] == '旧标题'
    assert unchanged_update['revision'] == 1
    unchanged_conflict = client.get('/api/records/dry_conflict_01', headers=auth_header).get_json()
    assert unchanged_conflict['title'] == '已改两次'
    assert unchanged_conflict['revision'] == 2
    assert client.get('/api/records/dry_new_01', headers=auth_header).status_code == 404
    assert client.get('/api/features', headers=auth_header).get_json()['features']['custom_foods'] == [{'name': '旧特性'}]
    assert 'new_feature' not in client.get('/api/features', headers=auth_header).get_json()['features']
    assert [item['id'] for item in client.get('/api/expenses', headers=auth_header).get_json()] == ['dry_expense_keep']
    assert client.post('/api/share/dry_share_new', json={}).status_code == 404
    assert (upload_dir / 'keep.png').read_bytes() == b'target-old-keep'
    assert (upload_dir / 'conflict.png').read_bytes() == b'target-old-conflict'
    assert (thumb_dir / 'keep.png.webp').read_bytes() == b'target-thumb-sentinel'
    assert not (upload_dir / 'new.png').exists()
    assert list(upload_dir.glob('.restore-*')) == []


def test_restore_skipped_record_preserves_existing_media_and_thumbnail(client, auth_header, tmp_path):
    """记录因版本冲突被跳过时，同名已有媒体及其缩略图不得被覆盖。"""
    upload_dir = tmp_path / 'uploads'
    upload_dir.mkdir(exist_ok=True)
    assert client.post('/api/records', headers=auth_header, json={
        'id': 'skip_media_01', 'mode': 'food', 'title': '本地记录',
        'images': ['/uploads/shared.png'],
    }).status_code == 201
    bumped = client.put('/api/records/skip_media_01', headers=auth_header, json={'title': '本地新标题'})
    assert bumped.status_code == 200 and bumped.get_json()['revision'] == 2

    original = upload_dir / 'shared.png'
    original.write_bytes(b'target-media-bytes')
    thumbnail_dir = upload_dir / '.thumbnails'
    thumbnail_dir.mkdir()
    thumbnail = thumbnail_dir / 'shared.png.webp'
    thumbnail.write_bytes(b'target-thumbnail-bytes')

    archive_bytes = _restore_archive(
        records=[{
            'id': 'skip_media_01', 'mode': 'food', 'title': '归档标题',
            'images': ['/uploads/shared.png'], 'revision': 1,
        }],
        media={'shared.png': b'archive-media-bytes'},
    )
    response = _post_restore(client, auth_header, archive_bytes)
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['records_restored'] == 0
    assert body['skipped_records'] == ['skip_media_01']
    assert body['media_restored'] == 0
    assert body['media_skipped_existing'] == 1
    assert body['staged_not_published'] == []
    assert original.read_bytes() == b'target-media-bytes'
    assert thumbnail.read_bytes() == b'target-thumbnail-bytes'
    assert list(upload_dir.glob('.restore-*')) == []


def test_restore_skipped_record_with_missing_media_fills_file(client, auth_header, tmp_path):
    """即使记录被跳过，目标缺失的媒体仍应补齐并登记。"""
    from backend import helpers as helpers_module

    upload_dir = tmp_path / 'uploads'
    upload_dir.mkdir(exist_ok=True)
    assert client.post('/api/records', headers=auth_header, json={
        'id': 'fill_media_01', 'mode': 'food', 'title': '本地记录',
        'images': ['/uploads/filled.png'],
    }).status_code == 201
    bumped = client.put('/api/records/fill_media_01', headers=auth_header, json={'title': '本地新标题'})
    assert bumped.status_code == 200 and bumped.get_json()['revision'] == 2

    archive_bytes = _restore_archive(
        records=[{
            'id': 'fill_media_01', 'mode': 'food', 'title': '归档标题',
            'images': ['/uploads/filled.png'], 'revision': 1,
        }],
        media={'filled.png': b'filled-media-bytes'},
    )
    response = _post_restore(client, auth_header, archive_bytes)
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['records_restored'] == 0
    assert body['skipped_records'] == ['fill_media_01']
    assert body['media_restored'] == 1
    assert body['media_skipped_existing'] == 0
    assert body['partial'] is True
    assert (upload_dir / 'filled.png').read_bytes() == b'filled-media-bytes'
    store = helpers_module.get_record_store()
    assert 'filled.png' in [row['filename'] for row in store.list_media_assets()]
    assert list(upload_dir.glob('.restore-*')) == []


def test_restore_runtime_failure_returns_500_partial_without_publishing_media(
        client, auth_header, tmp_path, monkeypatch):
    """预检后的运行时失败必须如实返回 500 + 精确进度，且不发布媒体、不残留暂存目录。"""
    from backend import helpers as helpers_module

    archive_bytes = _synthetic_recovery_archive()
    store = helpers_module.get_record_store()

    def fail_feature_save(*args, **kwargs):
        raise RuntimeError('注入的特性写入失败')

    monkeypatch.setattr(store, 'save_user_feature', fail_feature_save)

    response = _post_restore(client, auth_header, archive_bytes)
    assert response.status_code == 500, response.data
    body = response.get_json()
    assert body['success'] is False
    assert body['partial'] is True
    assert body['stage'] == 'features'
    assert '注入的特性写入失败' in body['error']
    assert body['records_restored'] == 1
    assert body['features_restored'] == 0
    assert body['expenses_restored'] == 0
    assert body['share_links_restored'] == 0
    assert body['media_restored'] == 0
    assert body['missing_media'] == []
    assert body['staged_not_published'] == ['incoming.png']

    # 记录写入已真实提交，必须能从 API 读到；后续资源没有写入。
    assert client.get('/api/records/incoming_01', headers=auth_header).status_code == 200
    assert client.get('/api/expenses', headers=auth_header).get_json() == []
    assert client.post('/api/share/incoming_share_token', json={}).status_code == 404

    upload_dir = Path(helpers_module.UPLOAD_FOLDER)
    assert not (upload_dir / 'incoming.png').exists()
    assert list(upload_dir.glob('.restore-*')) == []


# ────────────────── 媒体回收 /api/admin/media/reclaim ──────────────────

def _upload_asset(client, headers, filename='reclaim.png'):
    from backend import helpers as helpers_module

    response = client.post('/api/upload', headers=headers, data={
        'file': (io.BytesIO(PNG_1PX), filename),
    }, content_type='multipart/form-data')
    assert response.status_code == 200, response.data
    uploaded = response.get_json()
    return uploaded['filename'], Path(helpers_module.UPLOAD_FOLDER) / uploaded['filename']


def _asset_thumbnail(filename):
    from backend import helpers as helpers_module

    return Path(helpers_module.UPLOAD_FOLDER) / '.thumbnails' / f'{filename}.webp'


def _asset_filenames():
    from backend import helpers as helpers_module

    return [row['filename'] for row in helpers_module.get_record_store().list_media_assets()]


def test_media_reclaim_requires_admin(client, auth_header):
    assert client.post('/api/admin/media/reclaim').status_code == 401
    other_headers = register_user(client, f'reclaim_plain_{uuid.uuid4().hex[:8]}')
    assert client.post('/api/admin/media/reclaim', headers=other_headers).status_code == 403


def test_media_reclaim_dry_run_makes_no_changes(client, auth_header):
    filename, original = _upload_asset(client, auth_header, 'dry-reclaim.png')
    assert client.get(f'/uploads/{filename}?variant=thumb', headers=auth_header).status_code == 200
    thumbnail = _asset_thumbnail(filename)
    assert original.is_file() and thumbnail.is_file()

    response = client.post(
        '/api/admin/media/reclaim?dry_run=1&min_age_days=0', headers=auth_header,
    )
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['success'] is True
    assert body['dry_run'] is True
    assert body['min_age_days'] == 0
    assert body['candidates'] == 1
    assert body['would_delete_count'] == 1
    assert body['deleted_count'] == 0
    assert body['bytes_reclaimable'] > 0
    assert body['bytes_reclaimed'] == 0
    assert body['errors'] == 0
    assert body['results'][0]['status'] == 'would_delete'
    assert original.is_file() and thumbnail.is_file()
    assert filename in _asset_filenames()


def test_media_reclaim_deletes_old_unreferenced_file_thumbnail_and_row(client, auth_header):
    filename, original = _upload_asset(client, auth_header, 'old-reclaim.png')
    assert client.get(f'/uploads/{filename}?variant=thumb', headers=auth_header).status_code == 200
    thumbnail = _asset_thumbnail(filename)
    assert original.is_file() and thumbnail.is_file()

    response = client.post('/api/admin/media/reclaim', headers=auth_header,
                           json={'min_age_days': 0})
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['dry_run'] is False
    assert body['would_delete_count'] == 1
    assert body['deleted_count'] == 1
    assert body['bytes_reclaimed'] > 0
    assert body['errors'] == 0
    assert body['results'][0]['status'] == 'deleted'
    assert not original.exists()
    assert not thumbnail.exists()
    assert filename not in _asset_filenames()


def test_media_reclaim_keeps_referenced_asset(client, auth_header):
    filename, original = _upload_asset(client, auth_header, 'referenced-reclaim.png')
    assert client.post('/api/records', headers=auth_header, json={
        'mode': 'food', 'title': '引用媒体', 'images': [f'/uploads/{filename}'],
    }).status_code == 201

    response = client.post('/api/admin/media/reclaim', headers=auth_header,
                           json={'min_age_days': 0})
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['would_delete_count'] == 0
    assert body['deleted_count'] == 0
    assert body['results'][0]['status'] == 'skipped'
    assert body['results'][0]['reason'] == 'referenced'
    assert original.is_file()
    assert filename in _asset_filenames()


def test_media_reclaim_skips_too_new_asset(client, auth_header):
    filename, original = _upload_asset(client, auth_header, 'new-reclaim.png')

    response = client.post('/api/admin/media/reclaim', headers=auth_header,
                           json={'min_age_days': 7})
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['min_age_days'] == 7
    assert body['would_delete_count'] == 0
    assert body['deleted_count'] == 0
    assert body['results'][0]['status'] == 'skipped'
    assert body['results'][0]['reason'] == 'too_new'
    assert original.is_file()
    assert filename in _asset_filenames()


def test_media_reclaim_missing_original_still_cleans_row_and_thumbnail(client, auth_header):
    filename, original = _upload_asset(client, auth_header, 'missing-reclaim.png')
    assert client.get(f'/uploads/{filename}?variant=thumb', headers=auth_header).status_code == 200
    thumbnail = _asset_thumbnail(filename)
    original.unlink()
    assert thumbnail.is_file()

    response = client.post('/api/admin/media/reclaim', headers=auth_header,
                           json={'min_age_days': 0})
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['deleted_count'] == 1
    assert body['results'][0]['status'] == 'deleted'
    assert body['results'][0]['reason'] == 'missing_original'
    assert not thumbnail.exists()
    assert filename not in _asset_filenames()


def test_media_reclaim_reference_check_exception_keeps_asset(client, auth_header, monkeypatch):
    from backend import helpers as helpers_module

    filename, original = _upload_asset(client, auth_header, 'error-reclaim.png')
    store = helpers_module.get_record_store()

    def broken_reference_check(name):
        raise RuntimeError('引用查询失败')

    monkeypatch.setattr(store, 'media_is_referenced', broken_reference_check)
    response = client.post('/api/admin/media/reclaim', headers=auth_header,
                           json={'min_age_days': 0})
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['errors'] == 1
    assert body['deleted_count'] == 0
    assert body['results'][0]['status'] == 'error'
    assert body['results'][0]['reason'] == 'reference_check_failed'
    assert original.is_file()
    assert filename in _asset_filenames()


def test_media_reclaim_skips_unsafe_registry_name(client, auth_header):
    from backend import helpers as helpers_module

    registered = client.post('/api/auth/register', json={
        'username': f'unsafe_owner_{uuid.uuid4().hex[:8]}', 'password': 'testpass123',
    })
    assert registered.status_code == 201, registered.data
    owner_id = registered.get_json()['user']['id']

    # 存储层的 register 会取 basename，这里直接用原始 SQL 注入一个绕过登记 API 的名字。
    helpers_module.get_record_store()
    conn = sqlite3.connect(os.environ['DB_NAME'])
    try:
        conn.execute(
            'INSERT INTO media_assets (filename, owner_id, created_at) VALUES (?, ?, ?)',
            ('../evil.png', owner_id, datetime.now().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()

    response = client.post(
        '/api/admin/media/reclaim?dry_run=1&min_age_days=0', headers=auth_header,
    )
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body['candidates'] == 1
    assert body['results'] == [{
        'filename': '../evil.png', 'status': 'skipped', 'reason': 'unsafe_name',
        'detail': '登记名不是上传目录内的安全文件名',
    }]
    assert '../evil.png' in _asset_filenames()
