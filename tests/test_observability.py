"""可观测性与限流存储回归：请求 ID、API 异常 JSON 500、健康检查磁盘/可写探针。"""
import json
from types import SimpleNamespace

from backend import app as app_module
from backend.routes import misc as misc_module


# ── 限流存储解析 ──

def test_memory_rate_limit_storage_is_passed_through():
    assert app_module._resolve_rate_limit_storage('memory://') == 'memory://'
    assert app_module._resolve_rate_limit_storage('') == 'memory://'
    assert app_module._resolve_rate_limit_storage(None) == 'memory://'


def test_healthy_rate_limit_storage_is_kept(monkeypatch):
    class FakeStorage:
        def check(self):
            return True

    monkeypatch.setattr(app_module, 'storage_from_string', lambda uri: FakeStorage())
    assert app_module._resolve_rate_limit_storage('redis://cache:6379/0') == 'redis://cache:6379/0'


def test_unhealthy_rate_limit_storage_falls_back_to_memory(monkeypatch):
    class FakeStorage:
        def check(self):
            return False

    monkeypatch.setattr(app_module, 'storage_from_string', lambda uri: FakeStorage())
    assert app_module._resolve_rate_limit_storage('redis://cache:6379/0') == 'memory://'


def test_rate_limit_storage_factory_error_falls_back_to_memory(monkeypatch):
    def broken_factory(uri):
        raise RuntimeError('cannot connect')

    monkeypatch.setattr(app_module, 'storage_from_string', broken_factory)
    assert app_module._resolve_rate_limit_storage('redis://cache:6379/0') == 'memory://'


# ── 请求 ID 与异常响应 ──

def test_valid_request_id_is_echoed(client):
    resp = client.get('/api/health', headers={'X-Request-ID': 'trace-abc.123_456'})
    assert resp.headers.get('X-Request-ID') == 'trace-abc.123_456'


def test_invalid_request_id_is_replaced(client):
    resp = client.get('/api/health', headers={'X-Request-ID': 'bad id!'})
    request_id = resp.headers.get('X-Request-ID')
    assert request_id and request_id != 'bad id!'
    assert len(request_id) == 32


def test_api_exception_returns_json_500_with_request_id(client, monkeypatch):
    def boom():
        raise RuntimeError('simulated failure')

    monkeypatch.setitem(client.application.view_functions, 'misc.get_stats', boom)
    monkeypatch.setitem(client.application.config, 'TESTING', False)
    resp = client.get('/api/stats', headers={'X-Request-ID': 'trace-abcdef12'})

    assert resp.status_code == 500
    body = json.loads(resp.data)
    assert body == {'error': '服务器内部错误', 'code': 500, 'request_id': 'trace-abcdef12'}
    assert resp.headers.get('X-Request-ID') == 'trace-abcdef12'


def test_static_404_is_not_converted_to_json(client):
    resp = client.get('/definitely-not-a-page')
    assert resp.status_code == 404
    assert resp.mimetype == 'text/html'
    assert resp.headers.get('X-Request-ID')


# ── 健康检查 ──

def test_health_ok_body_is_exactly_status(client):
    resp = client.get('/api/health')
    assert resp.status_code == 200
    assert json.loads(resp.data) == {'status': 'ok'}


def test_health_reports_low_disk_as_503(client, monkeypatch):
    monkeypatch.setattr(
        misc_module.shutil, 'disk_usage',
        lambda path: SimpleNamespace(total=1, used=1, free=0),
    )
    resp = client.get('/api/health')
    assert resp.status_code == 503
    assert json.loads(resp.data) == {'status': 'error'}


def test_health_reports_unwritable_upload_folder_as_503(client, monkeypatch):
    def failing_probe(folder):
        raise OSError('read-only upload folder')

    monkeypatch.setattr(misc_module, '_probe_upload_folder', failing_probe)
    resp = client.get('/api/health')
    assert resp.status_code == 503
    assert json.loads(resp.data) == {'status': 'error'}
