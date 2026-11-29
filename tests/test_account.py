"""
账号安全集成测试：修改密码、退出全部设备，以及基于 Token 版本的撤销机制。
运行方式: pytest tests/test_account.py -v
"""
import json

from backend.auth import generate_media_token, verify_token
from tests.conftest import png_file, register_user


def _register(client, username, password='testpass123'):
    resp = client.post('/api/auth/register',
                       data=json.dumps({'username': username, 'password': password}),
                       content_type='application/json')
    assert resp.status_code == 201, resp.data
    return json.loads(resp.data)


def _login(client, username, password):
    return client.post('/api/auth/login',
                       data=json.dumps({'username': username, 'password': password}),
                       content_type='application/json')


def _login_headers(client, username, password):
    resp = _login(client, username, password)
    assert resp.status_code == 200, resp.data
    return {'Authorization': f"Bearer {json.loads(resp.data)['token']}"}


def _change(client, headers, current, new):
    return client.post('/api/auth/change-password',
                       data=json.dumps({'currentPassword': current, 'newPassword': new}),
                       content_type='application/json',
                       headers=headers)


def _token_of(resp):
    return {'Authorization': f"Bearer {json.loads(resp.data)['token']}"}


def _me(client, headers):
    """任意受保护接口：200 表示 Token 仍有效，401 表示已被吊销。"""
    return client.get('/api/records', headers=headers).status_code


def test_account_endpoints_require_auth(client):
    change = client.post('/api/auth/change-password',
                         data=json.dumps({'currentPassword': 'a', 'newPassword': 'b'}),
                         content_type='application/json')
    assert change.status_code == 401
    assert client.post('/api/auth/logout-all').status_code == 401


def test_change_password_validates_input(client):
    username = 'pwd_validation'
    headers = register_user(client, username, 'testpass123')

    assert _change(client, headers, 'wrong-password', 'newpass12345').status_code == 401
    assert _change(client, headers, 'testpass123', 'short').status_code == 400
    assert _change(client, headers, 'testpass123', 'testpass123').status_code == 400

    # 校验失败后原密码与原 Token 均不受影响
    assert _me(client, headers) == 200
    assert _login(client, username, 'testpass123').status_code == 200


def test_change_password_revokes_other_sessions(client):
    username = 'pwd_revoke'
    first = register_user(client, username, 'testpass123')
    second = _login_headers(client, username, 'testpass123')  # 另一台设备上的登录

    resp = _change(client, first, 'testpass123', 'newpass12345')
    assert resp.status_code == 200, resp.data
    body = json.loads(resp.data)
    assert body['success'] is True
    assert '其他设备' in body['message']
    current = _token_of(resp)

    # 当前会话换取的新 Token 可用；两份旧 Token 立即失效
    assert _me(client, current) == 200
    assert _me(client, first) == 401
    assert _me(client, second) == 401

    # 旧密码无法登录，新密码可以
    assert _login(client, username, 'testpass123').status_code == 401
    relogin = _login_headers(client, username, 'newpass12345')
    assert _me(client, relogin) == 200

    # 再次改密只保留最新一轮的 Token
    resp = _change(client, relogin, 'newpass12345', 'anotherpass123')
    assert resp.status_code == 200
    newest = _token_of(resp)
    assert _me(client, newest) == 200
    assert _me(client, current) == 401
    assert _me(client, relogin) == 401


def test_login_and_register_tokens_carry_version(client):
    body = _register(client, 'pwd_version')
    assert verify_token(body['token'])['ver'] == 0

    assert client.post('/api/auth/logout-all', headers={'Authorization': f"Bearer {body['token']}"}).status_code == 200
    resp = _login(client, 'pwd_version', 'testpass123')
    assert resp.status_code == 200
    assert verify_token(json.loads(resp.data)['token'])['ver'] == 1


def test_legacy_tokens_without_version_claim_are_honored_until_revoked(client):
    """升级前签发的 Token 没有 ver 声明：版本为 0 时继续可用，版本递增后失效。"""
    import jwt
    from datetime import datetime, timedelta, timezone
    from backend.auth import SECRET_KEY

    body = _register(client, 'pwd_legacy')
    now = datetime.now(timezone.utc)
    legacy_token = jwt.encode({'sub': body['user']['id'], 'username': 'pwd_legacy',
                               'iat': now, 'exp': now + timedelta(hours=1)}, SECRET_KEY, algorithm='HS256')
    assert 'ver' not in verify_token(legacy_token)
    legacy = {'Authorization': f'Bearer {legacy_token}'}
    assert _me(client, legacy) == 200

    resp = client.post('/api/auth/logout-all', headers=legacy)
    assert resp.status_code == 200
    assert _me(client, legacy) == 401
    assert _me(client, _token_of(resp)) == 200


def test_logout_all_devices_keeps_current_session(client):
    first = register_user(client, 'pwd_logout_all', 'testpass123')
    other = _login_headers(client, 'pwd_logout_all', 'testpass123')

    resp = client.post('/api/auth/logout-all', headers=first)
    assert resp.status_code == 200, resp.data
    assert json.loads(resp.data)['success'] is True
    current = _token_of(resp)

    assert _me(client, current) == 200
    assert _me(client, first) == 401
    assert _me(client, other) == 401

    # 密码不变，仍可重新登录
    assert _login(client, 'pwd_logout_all', 'testpass123').status_code == 200


def test_media_tokens_are_revoked_with_the_account(client):
    """改密后，此前签发的短期媒体 Token 同样失效，但新签发的媒体 Token 必须可用。"""
    headers = register_user(client, 'pwd_media_owner', 'testpass123')
    resp = client.post('/api/upload', data={'file': png_file('account.jpg')},
                       content_type='multipart/form-data', headers=headers)
    assert resp.status_code == 200, resp.data
    url = json.loads(resp.data)['url']

    user_id = verify_token(headers['Authorization'].split(' ')[1])['sub']
    media_token = generate_media_token(user_id, 'pwd_media_owner')
    assert client.get(f'{url}?token={media_token}').status_code == 200

    assert _change(client, headers, 'testpass123', 'newpass12345').status_code == 200
    assert client.get(f'{url}?token={media_token}').status_code == 401

    # 改密后登录态的页面会重新换取媒体 Token，必须恢复访问
    relogin = _login(client, 'pwd_media_owner', 'newpass12345')
    fresh = client.get('/api/auth/media-token', headers=_token_of(relogin))
    assert fresh.status_code == 200, fresh.data
    assert verify_token(json.loads(fresh.data)['media_token'])['ver'] == 1
    assert client.get(f"{url}?token={json.loads(fresh.data)['media_token']}").status_code == 200
