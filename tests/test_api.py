"""
足迹 - 后端API测试
运行: pytest tests/test_api.py -v

覆盖行为契约(后端鉴权改造后):
- 除 /api/auth/register、/api/auth/login、/api/health 外,所有 API 端点均需 JWT 认证,
  未认证请求返回 401 JSON {'error': ..., 'code': 401}。
- 数据按用户隔离(owner_id):用户只能看到/操作自己创建的记录。
- /uploads/<filename> 静态图片端点接受 Authorization header 或 ?token=<jwt> 查询参数。
- 上传接口(单文件/批量/批量照片)均需登录,返回 {url, filename, ...},url 形如 /uploads/<uuid>.png。
- POST /api/records 需要 {'mode', 'title'}(标题必填);GET 支持 ?mode= 与分页;
  DELETE /api/records 清空当前用户记录;PUT/DELETE /api/records/<id> 只能操作自己的记录。
- POST /api/validate-url 需要登录。
"""

import pytest
import json
import os
import sys
import uuid
import re
import io
import base64

# 添加父目录到路径
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from backend import app as app_module
from backend import database as database_module
from backend import helpers as helpers_module

app = app_module.app

# 1x1 透明 PNG(真实有效的最小图片)
PNG_1PX = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ'
    'AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)


def png_file(filename='test.png'):
    """返回 (BytesIO, filename) 形式的测试图片文件对。
    注意:本环境 werkzeug 版本要求文件对象,裸 bytes 元组不会被解析进 request.files。"""
    return io.BytesIO(PNG_1PX), filename


def register_user(client, username, password='testpass123'):
    """注册并登录指定用户,返回认证请求头(不含 Content-Type,便于 multipart 请求复用)。"""
    resp = client.post(
        '/api/auth/register',
        data=json.dumps({'username': username, 'password': password}),
        content_type='application/json'
    )
    assert resp.status_code == 201, f'注册失败: {resp.status_code} {resp.data}'
    token = json.loads(resp.data)['token']
    return {'Authorization': f'Bearer {token}'}


@pytest.fixture
def client(tmp_path, monkeypatch):
    """创建测试客户端(每个测试独立 tmp_path 数据库与上传目录)"""
    app.config['TESTING'] = True
    upload_dir = str(tmp_path / 'uploads')

    # 修复:get_record_store() 读取 backend.helpers.METADATA_FILE、
    # save_upload_file() 读取 backend.helpers.UPLOAD_FOLDER,
    # 因此必须 monkeypatch backend.helpers 模块的常量,而不是 app 模块。
    monkeypatch.setattr(helpers_module, 'METADATA_FILE', str(tmp_path / 'records.json'))
    monkeypatch.setattr(helpers_module, 'UPLOAD_FOLDER', upload_dir)
    # /uploads/<filename> 静态路由使用的是 app 模块导入(绑定)的 UPLOAD_FOLDER,同样指向临时目录
    monkeypatch.setattr(app_module, 'UPLOAD_FOLDER', upload_dir)

    monkeypatch.setattr(database_module, 'RUNTIME_CONFIG_FILE', str(tmp_path / 'runtime_config.json'))
    monkeypatch.setattr(database_module, 'RUNTIME_SECRETS_FILE', str(tmp_path / 'runtime_secrets.json'))
    monkeypatch.setenv('DB_TYPE', 'sqlite')
    monkeypatch.setenv('DB_NAME', str(tmp_path / 'test.db'))
    # helpers 模块顶部的 os.makedirs(UPLOAD_FOLDER, exist_ok=True) 在 import 时已对旧路径执行,
    # 替换常量后需确保新上传目录存在。
    os.makedirs(upload_dir, exist_ok=True)

    # 测试环境关闭速率限制(auth.register 5/min 等限制会干扰测试中大量注册)
    for limiter in app.extensions.get('limiter', set()):
        limiter.enabled = False

    with app.test_client() as client:
        yield client


@pytest.fixture
def auth_header(client):
    """注册一个独立测试用户(每次调用注册新用户,保证测试间数据隔离)并返回认证头。"""
    return register_user(client, f'user_{uuid.uuid4().hex[:12]}')


@pytest.fixture
def sample_record():
    """示例记录数据"""
    return {
        'mode': 'travel',
        'title': '北京旅行',
        'description': '参观了天安门和故宫',
        'location': '北京市天安门广场',
        'latitude': 39.9042,
        'longitude': 116.4074,
        'date': '2024-01-15',
        'images': ['data:image/jpeg;base64,/9j/4AAQSkZJRg==']
    }


def assert_unauthorized(response):
    """断言未认证响应:401 JSON {'error': ..., 'code': 401}"""
    assert response.status_code == 401
    data = json.loads(response.data)
    assert 'error' in data
    assert data.get('code') == 401


class TestHealthCheck:
    """健康检查测试(无需认证)"""

    def test_health_check(self, client):
        """测试健康检查接口"""
        response = client.get('/api/health')
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['status'] == 'ok'

    def test_root_app_entrypoint(self):
        """测试根目录入口 app.py 能正常导入并暴露 Flask app"""
        import app as root_app
        assert hasattr(root_app, 'app')
        assert root_app.app.name == 'backend.app'


class TestAuthRequired:
    """鉴权改造契约:未认证访问受保护端点返回 401"""

    def test_get_records_requires_auth(self, client):
        """未认证访问 GET /api/records 返回 401"""
        assert_unauthorized(client.get('/api/records'))

    def test_get_records_paginated_requires_auth(self, client):
        """未认证访问分页 GET /api/records 返回 401"""
        assert_unauthorized(client.get('/api/records?page=1&per_page=2'))

    def test_media_token_requires_auth(self, client):
        """未认证访问 GET /api/auth/media-token 返回 401"""
        assert_unauthorized(client.get('/api/auth/media-token'))

    def test_media_token_success_and_scope(self, client, auth_header):
        """测试获取媒体专用 Token 并在核心 API 端点被严格隔离拒绝"""
        resp = client.get('/api/auth/media-token', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert 'media_token' in data
        media_token = data['media_token']

        # 该 media_token 无法用于普通 API
        rec_resp = client.get('/api/records', headers={'Authorization': f'Bearer {media_token}'})
        assert rec_resp.status_code == 401

    def test_create_record_requires_auth(self, client):
        """未认证 POST /api/records 返回 401"""
        assert_unauthorized(client.post(
            '/api/records',
            data=json.dumps({'mode': 'travel', 'title': '未认证'}),
            content_type='application/json'
        ))

    def test_upload_requires_auth(self, client):
        """未认证 POST /api/upload 返回 401"""
        assert_unauthorized(client.post('/api/upload'))

    def test_stats_requires_auth(self, client):
        """未认证 GET /api/stats 返回 401"""
        assert_unauthorized(client.get('/api/stats'))

    def test_validate_url_requires_auth(self, client):
        """未认证 POST /api/validate-url 返回 401"""
        assert_unauthorized(client.post(
            '/api/validate-url',
            data=json.dumps({'url': 'http://example.com/a.png'}),
            content_type='application/json'
        ))

    def test_uploaded_file_requires_auth(self, client, auth_header):
        """上传的文件不带 token 访问返回 401,带 ?token= 或 Authorization header 返回 200"""
        # 先上传一个真实文件
        resp = client.post(
            '/api/upload',
            data={'file': png_file()},
            content_type='multipart/form-data',
            headers=auth_header
        )
        assert resp.status_code == 200
        url = json.loads(resp.data)['url']

        # 不带 token 访问 -> 401
        assert_unauthorized(client.get(url))

        # 主 JWT 禁止直接通过 ?token= 传递 -> 401（防止 URL 泄露主凭据）
        master_token = auth_header['Authorization'].split(' ')[1]
        assert client.get(f'{url}?token={master_token}').status_code == 401

        # 换取受限短期的 media token，通过 ?token= 查询参数 -> 200
        media_resp = client.get('/api/auth/media-token', headers=auth_header)
        assert media_resp.status_code == 200
        media_token = media_resp.get_json()['media_token']
        assert client.get(f'{url}?token={media_token}').status_code == 200

        # 带 Authorization header (主凭证) -> 200
        assert client.get(url, headers=auth_header).status_code == 200


class TestRecordAPI:
    """记录API测试(需认证)"""

    def test_get_records_empty(self, client, auth_header):
        """测试获取空记录列表"""
        response = client.get('/api/records', headers=auth_header)
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data == []

    def test_create_record(self, client, auth_header, sample_record):
        """测试创建记录"""
        response = client.post(
            '/api/records',
            data=json.dumps(sample_record),
            content_type='application/json',
            headers=auth_header
        )
        assert response.status_code == 201
        data = json.loads(response.data)
        assert data['title'] == sample_record['title']
        assert data['mode'] == sample_record['mode']
        assert 'id' in data

    def test_create_record_with_client_id_and_idempotency(self, client, auth_header, sample_record):
        """测试使用客户端指定UUID创建记录，并保证重试幂等性"""
        client_uuid = "client-uuid-12345678-abcdef"
        payload = dict(sample_record, id=client_uuid, title="离线创建足迹")
        
        # 第一次创建：返回 201，ID 保持客户端指定 ID
        res1 = client.post('/api/records', data=json.dumps(payload), content_type='application/json', headers=auth_header)
        assert res1.status_code == 201
        data1 = json.loads(res1.data)
        assert data1['id'] == client_uuid
        assert data1['title'] == "离线创建足迹"

        # 离线 Outbox 重试重放：相同 ID 再次 POST，应幂等更新并返回 200，绝不产生重复记录
        res2 = client.post('/api/records', data=json.dumps(payload), content_type='application/json', headers=auth_header)
        assert res2.status_code == 200
        data2 = json.loads(res2.data)
        assert data2['id'] == client_uuid

        # 校验该用户下只有一条该记录
        list_res = client.get('/api/records', headers=auth_header)
        all_matching = [r for r in json.loads(list_res.data) if r['id'] == client_uuid]
        assert len(all_matching) == 1

    def test_create_record_missing_title(self, client, auth_header):
        """测试创建记录缺少标题(标题必填)"""
        response = client.post(
            '/api/records',
            data=json.dumps({'mode': 'travel'}),
            content_type='application/json',
            headers=auth_header
        )
        assert response.status_code == 400

    def test_get_record_by_id(self, client, auth_header, sample_record):
        """测试根据ID获取记录"""
        # 先创建记录
        create_response = client.post(
            '/api/records',
            data=json.dumps(sample_record),
            content_type='application/json',
            headers=auth_header
        )
        record_id = json.loads(create_response.data)['id']

        # 获取记录
        response = client.get(f'/api/records/{record_id}', headers=auth_header)
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['id'] == record_id

    def test_get_record_not_found(self, client, auth_header):
        """测试获取不存在的记录"""
        response = client.get('/api/records/nonexistent', headers=auth_header)
        assert response.status_code == 404

    def test_update_record(self, client, auth_header, sample_record):
        """测试更新记录"""
        # 先创建记录
        create_response = client.post(
            '/api/records',
            data=json.dumps(sample_record),
            content_type='application/json',
            headers=auth_header
        )
        record_id = json.loads(create_response.data)['id']

        # 更新记录
        update_data = {'title': '上海旅行', 'location': '上海市东方明珠'}
        response = client.put(
            f'/api/records/{record_id}',
            data=json.dumps(update_data),
            content_type='application/json',
            headers=auth_header
        )
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['title'] == '上海旅行'

    def test_delete_record(self, client, auth_header, sample_record):
        """测试删除记录"""
        # 先创建记录
        create_response = client.post(
            '/api/records',
            data=json.dumps(sample_record),
            content_type='application/json',
            headers=auth_header
        )
        record_id = json.loads(create_response.data)['id']

        # 删除记录
        response = client.delete(f'/api/records/{record_id}', headers=auth_header)
        assert response.status_code == 200

        # 确认已删除
        response = client.get(f'/api/records/{record_id}', headers=auth_header)
        assert response.status_code == 404

    def test_delete_all_records(self, client, auth_header):
        """DELETE /api/records 清空当前用户全部记录"""
        for i in range(3):
            resp = client.post(
                '/api/records',
                data=json.dumps({'mode': 'travel', 'title': f'记录{i}'}),
                content_type='application/json',
                headers=auth_header
            )
            assert resp.status_code == 201

        resp = client.delete('/api/records', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert data['count'] == 3

        assert json.loads(client.get('/api/records', headers=auth_header).data) == []


class TestRecordPagination:
    """记录分页测试"""

    def test_pagination(self, client, auth_header):
        """登录后 GET /api/records 支持 ?page= & per_page= 分页"""
        for i in range(3):
            resp = client.post(
                '/api/records',
                data=json.dumps({'mode': 'travel', 'title': f'分页记录{i}'}),
                content_type='application/json',
                headers=auth_header
            )
            assert resp.status_code == 201

        # 第1页:每页2条
        resp = client.get('/api/records?page=1&per_page=2', headers=auth_header)
        assert resp.status_code == 200
        data = json.loads(resp.data)
        assert len(data['items']) == 2
        pagination = data['pagination']
        assert pagination['page'] == 1
        assert pagination['per_page'] == 2
        assert pagination['total'] == 3
        assert pagination['total_pages'] == 2
        assert pagination['has_next'] is True

        # 第2页:剩余1条
        resp = client.get('/api/records?page=2&per_page=2', headers=auth_header)
        data = json.loads(resp.data)
        assert len(data['items']) == 1
        assert data['pagination']['has_next'] is False

        # 不传分页参数:向后兼容返回全部记录列表
        resp = client.get('/api/records', headers=auth_header)
        assert json.loads(resp.data).__len__() == 3


class TestUserIsolation:
    """数据按用户隔离测试"""

    def test_records_isolated_between_users(self, client, auth_header):
        """用户B看不到用户A的记录,也不能操作A的记录"""
        # 用户 A 创建记录
        resp = client.post(
            '/api/records',
            data=json.dumps({'mode': 'travel', 'title': 'A的私密记录'}),
            content_type='application/json',
            headers=auth_header
        )
        assert resp.status_code == 201
        record_id = json.loads(resp.data)['id']

        # 用户 B 注册登录后 GET /api/records 看不到 A 的记录
        header_b = register_user(client, f'user_b_{uuid.uuid4().hex[:8]}')
        resp = client.get('/api/records', headers=header_b)
        assert resp.status_code == 200
        assert json.loads(resp.data) == []

        # 用户 B 尝试 GET / PUT / DELETE 用户 A 的记录 -> 404
        assert client.get(f'/api/records/{record_id}', headers=header_b).status_code == 404
        resp = client.put(
            f'/api/records/{record_id}',
            data=json.dumps({'title': '篡改记录'}),
            content_type='application/json',
            headers=header_b
        )
        assert resp.status_code == 404
        assert client.delete(f'/api/records/{record_id}', headers=header_b).status_code == 404

        # 用户 A 仍可正常访问自己的记录
        assert client.get(f'/api/records/{record_id}', headers=auth_header).status_code == 200


class TestRecordFilter:
    """记录过滤测试"""

    def test_filter_by_mode(self, client, auth_header):
        """测试按模式过滤"""
        # 创建不同模式的记录
        modes = ['travel', 'food', 'love']
        for mode in modes:
            client.post(
                '/api/records',
                data=json.dumps({
                    'mode': mode,
                    'title': f'{mode} record',
                    'images': []
                }),
                content_type='application/json',
                headers=auth_header
            )

        # 过滤旅行记录
        response = client.get('/api/records?mode=travel', headers=auth_header)
        assert response.status_code == 200
        data = json.loads(response.data)
        assert all(r['mode'] == 'travel' for r in data)


class TestGeocodeAPI:
    """地理编码API测试(需认证)"""

    def test_geocode_missing_address(self, client, auth_header):
        """测试地理编码缺少地址"""
        response = client.get('/api/geocode', headers=auth_header)
        assert response.status_code == 400

    def test_reverse_geocode_missing_params(self, client, auth_header):
        """测试逆地理编码缺少参数"""
        response = client.get('/api/reverse-geocode', headers=auth_header)
        assert response.status_code == 400

    def test_reverse_geocode_alias_route(self, client, auth_header):
        """测试逆地理编码别名路由 /api/geocode/reverse 保持一致"""
        response = client.get('/api/geocode/reverse', headers=auth_header)
        assert response.status_code == 400


class TestUploadAPI:
    """上传API测试(需认证)"""

    def test_upload_no_file(self, client, auth_header):
        """测试没有文件的上传"""
        response = client.post('/api/upload', headers=auth_header)
        assert response.status_code == 400

    def test_upload_invalid_type(self, client, auth_header):
        """测试无效文件类型上传"""
        data = {'file': (io.BytesIO(b'invalid content'), 'test.txt')}
        response = client.post(
            '/api/upload',
            data=data,
            content_type='multipart/form-data',
            headers=auth_header
        )
        assert response.status_code == 400
        assert json.loads(response.data)['error'] == '不支持的文件类型'

    def test_upload_valid_image(self, client, auth_header):
        """上传合法图片返回 {url, filename, ...},url 形如 /uploads/<uuid>.png"""
        response = client.post(
            '/api/upload',
            data={'file': png_file()},
            content_type='multipart/form-data',
            headers=auth_header
        )
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['url'].startswith('/uploads/')
        assert re.fullmatch(r'/uploads/[0-9a-f]{32}\.png', data['url'])
        assert data['filename'] == data['url'].rsplit('/', 1)[1]

    def test_upload_batch(self, client, auth_header):
        """批量上传 POST /api/upload/batch(字段 files)"""
        response = client.post(
            '/api/upload/batch',
            data={'files': [png_file('a.png'), png_file('b.png')]},
            content_type='multipart/form-data',
            headers=auth_header
        )
        assert response.status_code == 200
        data = json.loads(response.data)
        assert len(data) == 2
        assert all(d['url'].startswith('/uploads/') for d in data)

    def test_upload_batch_photos(self, client, auth_header):
        """批量照片上传 POST /api/upload/batch-photos(字段 files)"""
        response = client.post(
            '/api/upload/batch-photos',
            data={'files': [png_file('a.png'), png_file('b.png')]},
            content_type='multipart/form-data',
            headers=auth_header
        )
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['total'] == 2
        assert data['record_created'] is False  # 无GPS的测试图片不会自动建记录


class TestValidateUrlAPI:
    """图片URL验证API测试(需登录)"""

    def test_validate_url_missing_url(self, client, auth_header):
        """登录后缺少 url 参数返回 400"""
        response = client.post(
            '/api/validate-url',
            data=json.dumps({}),
            content_type='application/json',
            headers=auth_header
        )
        assert response.status_code == 400


class TestConfigAPI:
    """运行时配置测试"""

    def test_save_runtime_config(self, client, auth_header):
        """测试保存设置页同步配置(需要认证)"""
        response = client.post(
            '/api/config',
            data=json.dumps({
                'mapProvider': 'amap',
                'amapKey': 'test-key',
                'aiApiKey': 'sk-should-be-redacted',
                'storageProvider': 'local',
                'unknownKey': 'ignored'
            }),
            content_type='application/json',
            headers=auth_header
        )
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['message'] == '配置已保存'
        # 地图 Key 是客户端凭据（浏览器必须拿到才能加载地图），其余密钥仍然脱敏
        assert data['config']['amapKey'] == 'test-key'
        assert data['config']['aiApiKey'] == '***'
        assert 'unknownKey' not in data['config']
        assert 'unknownKey' in data['ignored']

    def test_save_runtime_config_no_auth(self, client):
        """测试未认证时保存配置应返回401"""
        response = client.post(
            '/api/config',
            data=json.dumps({'mapProvider': 'amap'}),
            content_type='application/json'
        )
        assert response.status_code == 401

class TestBulkDataAPI:
    """批量数据管理测试"""

    def test_import_and_clear_records(self, client, auth_header):
        records = [
            {
                'id': 'import-1',
                'mode': 'travel',
                'title': '导入旅行',
                'location': '北京',
                'latitude': 39.9,
                'longitude': 116.4,
                'date': '2026-01-01',
                'images': []
            },
            {
                'id': 'import-2',
                'mode': 'food',
                'title': '导入美食',
                'images': []
            }
        ]
        response = client.post(
            '/api/records/import',
            data=json.dumps({'records': records, 'replace': True}),
            content_type='application/json',
            headers=auth_header
        )
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['count'] == 2

        response = client.get('/api/records', headers=auth_header)
        data = json.loads(response.data)
        assert len(data) == 2

        response = client.delete('/api/records', headers=auth_header)
        assert response.status_code == 200
        data = json.loads(response.data)
        assert data['count'] == 2

        response = client.get('/api/records', headers=auth_header)
        assert json.loads(response.data) == []

    def test_export_json_and_import_roundtrip(self, client, auth_header):
        """测试导出 JSON 包含 schemaVersion 并支持全量往返恢复"""
        sample_record = {
            'mode': 'food',
            'title': '老字号面馆',
            'location': '苏州市姑苏区',
            'latitude': 31.3,
            'longitude': 120.6,
            'rating': 5,
            'price': 38.5,
            'images': ['/uploads/sample.png'],
            'date': '2026-08-01'
        }
        create_resp = client.post(
            '/api/records',
            data=json.dumps(sample_record),
            content_type='application/json',
            headers=auth_header
        )
        assert create_resp.status_code in (200, 201)
        created_id = json.loads(create_resp.data)['id']

        # 1. 调用 GET /api/export/json 导出
        export_resp = client.get('/api/export/json', headers=auth_header)
        assert export_resp.status_code == 200
        export_data = json.loads(export_resp.data)
        assert export_data['schemaVersion'] == 1
        assert export_data['app'] == 'Footprint'
        assert any(r['id'] == created_id for r in export_data['records'])

        # 2. 清空现有记录
        client.delete('/api/records', headers=auth_header)
        assert json.loads(client.get('/api/records', headers=auth_header).data) == []

        # 3. 将导出的数据对象传入 /api/records/import 进行恢复
        import_resp = client.post(
            '/api/records/import',
            data=json.dumps(export_data),
            content_type='application/json',
            headers=auth_header
        )
        assert import_resp.status_code == 200
        assert json.loads(import_resp.data)['count'] >= 1

        # 4. 验证完整恢复且字段精确匹配
        restored = client.get(f'/api/records/{created_id}', headers=auth_header)
        assert restored.status_code == 200
        restored_item = json.loads(restored.data)
        assert restored_item['title'] == '老字号面馆'
        assert restored_item['price'] == 38.5
        assert restored_item['rating'] == 5

    # ---- 合并导入（replace=False）：尊重版本号，如实上报 ----

    def _import(self, client, headers, records, replace=False):
        response = client.post(
            '/api/records/import',
            data=json.dumps({'records': records, 'replace': replace}),
            content_type='application/json',
            headers=headers
        )
        return response

    def test_merge_import_reports_stale_revision_conflicts_without_aborting_batch(self, client, auth_header):
        """带过期版本号的条目进入 conflicts，其余条目照常写入，HTTP 200。"""
        created = client.post('/api/records', headers=auth_header, json={
            'id': 'merge_stale_0001', 'mode': 'food', 'title': '云端原始版本',
        })
        assert created.status_code == 201
        assert client.put('/api/records/merge_stale_0001', headers=auth_header,
                          json={'title': '云端新版本', 'revision': 1}).status_code == 200
        stored = client.get('/api/records/merge_stale_0001', headers=auth_header).get_json()
        assert stored['revision'] == 2

        response = self._import(client, auth_header, [
            {'id': 'merge_stale_0001', 'mode': 'food', 'title': '过期设备版本', 'revision': 1},
            {'id': 'merge_fresh_0001', 'mode': 'food', 'title': '同批新记录'},
        ])

        assert response.status_code == 200
        data = response.get_json()
        assert data['message'] == '导入成功'
        assert (data['count'], data['created'], data['updated']) == (1, 1, 0)
        assert data['skipped'] == []
        assert data['conflicts'] == [{
            'id': 'merge_stale_0001', 'current_revision': 2, 'current_record': stored,
        }]
        assert [record['id'] for record in data['records']] == ['merge_fresh_0001']
        # 冲突条目保持服务端版本，没有被过期版本覆盖；同批其余记录已经写入
        assert client.get('/api/records/merge_stale_0001', headers=auth_header).get_json() == stored
        assert client.get('/api/records/merge_fresh_0001', headers=auth_header).status_code == 200

    def test_merge_import_with_matching_revision_updates(self, client, auth_header):
        client.post('/api/records', headers=auth_header, json={
            'id': 'merge_exact_0001', 'mode': 'food', 'title': '原始',
        })
        client.put('/api/records/merge_exact_0001', headers=auth_header, json={'title': '第二版'})

        response = self._import(client, auth_header, [
            {'id': 'merge_exact_0001', 'mode': 'food', 'title': '基于第二版的修改', 'revision': 2},
        ])

        assert response.status_code == 200
        data = response.get_json()
        assert (data['count'], data['created'], data['updated']) == (1, 0, 1)
        assert data['conflicts'] == [] and data['skipped'] == []
        stored = client.get('/api/records/merge_exact_0001', headers=auth_header).get_json()
        assert stored['title'] == '基于第二版的修改' and stored['revision'] == 3
        assert data['records'] == [stored]

    def test_merge_import_without_revision_still_updates_and_echoes_stored_rows(self, client, auth_header):
        """不带版本号保持旧的 LWW 语义；records 回显实际落库的行而不是导入的原始载荷。"""
        client.post('/api/records', headers=auth_header, json={
            'id': 'merge_lww_00001', 'mode': 'food', 'title': '旧标题',
        })

        response = self._import(client, auth_header, [
            {'id': 'merge_lww_00001', 'mode': 'food', 'title': '无版本号覆盖'},
            {'id': 'merge_new_000001', 'mode': 'food', 'title': '新记录', 'createdAt': '2020-01-02T03:04:05'},
        ])

        assert response.status_code == 200
        data = response.get_json()
        assert (data['count'], data['created'], data['updated']) == (2, 1, 1)
        assert data['conflicts'] == [] and data['skipped'] == []
        expected = [
            client.get(f'/api/records/{record_id}', headers=auth_header).get_json()
            for record_id in ('merge_lww_00001', 'merge_new_000001')
        ]
        assert data['records'] == expected
        assert [record['revision'] for record in data['records']] == [2, 1]
        assert data['records'][0]['title'] == '无版本号覆盖'
        assert data['records'][1]['createdAt'].startswith('2020-01-02T03:04:05')

    def test_merge_import_counts_concurrent_duplicate_as_skipped(self, client, auth_header, monkeypatch):
        """create 返回 _already_exists：计入 skipped、不计入 count，并回显当前已存储的行。"""
        created = client.post('/api/records', headers=auth_header, json={
            'id': 'merge_exists_001', 'mode': 'food', 'title': '云端已有',
        }).get_json()
        store = helpers_module.get_record_store()
        real_get = store.get
        hide_once = {'active': True}

        def get_with_record_hidden_once(record_id, owner_id=None):
            # 模拟竞态：导入读取时该行尚不可见，随后 create 发现同一 ID 已被并发请求写入
            if record_id == 'merge_exists_001' and hide_once['active']:
                hide_once['active'] = False
                return None
            return real_get(record_id, owner_id)

        monkeypatch.setattr(store, 'get', get_with_record_hidden_once)

        response = self._import(client, auth_header, [
            {'id': 'merge_exists_001', 'mode': 'food', 'title': '并发重复的记录'},
        ])

        assert response.status_code == 200
        data = response.get_json()
        assert (data['count'], data['created'], data['updated']) == (0, 0, 0)
        assert data['skipped'] == [{'id': 'merge_exists_001', 'reason': 'already_exists'}]
        assert data['conflicts'] == []
        assert data['records'] == [created]
        assert client.get('/api/records/merge_exists_001', headers=auth_header).get_json() == created

    def test_merge_import_falls_back_to_create_when_record_disappears_mid_update(self, client, auth_header, monkeypatch):
        """get 命中但 update 返回 None（并发删除）：按创建处理并如实计入 created。"""
        client.post('/api/records', headers=auth_header, json={
            'id': 'merge_raced_0001', 'mode': 'food', 'title': '将被并发删除',
        })
        store = helpers_module.get_record_store()
        real_update, real_delete = store.update, store.delete

        def vanishing_update(record_id, record, owner_id=None):
            # 模拟竞态：读取到记录之后、更新之前，被另一个请求删除
            real_delete(record_id, owner_id)
            return None

        monkeypatch.setattr(store, 'update', vanishing_update)

        response = self._import(client, auth_header, [
            {'id': 'merge_raced_0001', 'mode': 'food', 'title': '删除后重建'},
        ])

        assert response.status_code == 200
        data = response.get_json()
        assert (data['count'], data['created'], data['updated']) == (1, 1, 0)
        assert data['skipped'] == [] and data['conflicts'] == []
        stored = client.get('/api/records/merge_raced_0001', headers=auth_header).get_json()
        assert stored['title'] == '删除后重建' and stored['revision'] == 1
        assert data['records'] == [stored]

    def test_merge_import_cross_owner_id_conflict_is_reported_without_leaking(self, client, auth_header):
        other = register_user(client, f'user_other_{uuid.uuid4().hex[:8]}')
        private = client.post('/api/records', headers=other, json={
            'id': 'merge_foreign_001', 'mode': 'food', 'title': '他人的私密记录',
        }).get_json()

        response = self._import(client, auth_header, [
            {'id': 'merge_foreign_001', 'mode': 'food', 'title': '越权覆盖'},
            {'id': 'merge_own_000001', 'mode': 'food', 'title': '自己的记录'},
        ])

        assert response.status_code == 200
        data = response.get_json()
        assert (data['count'], data['created'], data['updated']) == (1, 1, 0)
        assert data['skipped'] == []
        assert len(data['conflicts']) == 1
        conflict = data['conflicts'][0]
        # 跨属主 ID 冲突按存储层约定不携带任何已存储数据
        assert conflict == {'id': 'merge_foreign_001', 'current_revision': None}
        assert [record['id'] for record in data['records']] == ['merge_own_000001']
        assert client.get('/api/records/merge_foreign_001', headers=other).get_json() == private

    def test_replace_import_response_reports_created_and_updated(self, client, auth_header):
        client.post('/api/records', headers=auth_header, json={
            'id': 'replace_kept_0001', 'mode': 'food', 'title': '旧标题',
        })

        response = self._import(client, auth_header, [
            {'id': 'replace_kept_0001', 'mode': 'food', 'title': '新标题'},
            {'id': 'replace_new_000001', 'mode': 'food', 'title': '新记录'},
        ], replace=True)

        assert response.status_code == 200
        data = response.get_json()
        assert (data['count'], data['created'], data['updated']) == (2, 1, 1)
        assert data['skipped'] == [] and data['conflicts'] == []
        assert [record['revision'] for record in data['records']] == [2, 1]

    def test_replace_import_still_returns_409_on_revision_conflict(self, client, auth_header):
        client.post('/api/records', headers=auth_header, json={
            'id': 'replace_stale_0001', 'mode': 'food', 'title': '原始',
        })
        client.put('/api/records/replace_stale_0001', headers=auth_header, json={'title': '第二版'})

        response = self._import(client, auth_header, [
            {'id': 'replace_stale_0001', 'mode': 'food', 'title': '过期版本', 'revision': 1},
            {'id': 'replace_new_000002', 'mode': 'food', 'title': '不应提交'},
        ], replace=True)

        assert response.status_code == 409
        body = response.get_json()
        assert body['code'] == 409 and body['current_revision'] == 2
        records = json.loads(client.get('/api/records', headers=auth_header).data)
        assert [record['id'] for record in records] == ['replace_stale_0001']
        assert records[0]['title'] == '第二版' and records[0]['revision'] == 2


@pytest.mark.parametrize('revision', [1, 7, 10 ** 12])
def test_normalize_record_payload_carries_valid_revision(revision):
    assert helpers_module.normalize_record_payload({'title': 't', 'revision': revision})['revision'] == revision


@pytest.mark.parametrize('revision', [None, '1', 1.0, True, False, 0, -1, [1], {'a': 1}])
def test_normalize_record_payload_omits_invalid_revision(revision):
    assert 'revision' not in helpers_module.normalize_record_payload({'title': 't', 'revision': revision})


def test_normalize_record_payload_omits_missing_revision():
    assert 'revision' not in helpers_module.normalize_record_payload({'title': 't'})


class TestStatsAPI:
    """统计API测试"""

    def test_get_stats(self, client, auth_header):
        """测试获取统计数据"""
        response = client.get('/api/stats', headers=auth_header)
        assert response.status_code == 200
        data = json.loads(response.data)
        assert 'total_records' in data
        assert 'travel_count' in data
        assert 'food_count' in data
        assert 'love_count' in data
        assert 'total_photos' in data
        assert 'total_places' in data


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
