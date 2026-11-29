"""
足迹 - 管理员后台 API 单元测试
"""
import json
import pytest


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
    assert client.post('/api/share/restored_token_01', json={'password': 'backup123'}).status_code == 200
