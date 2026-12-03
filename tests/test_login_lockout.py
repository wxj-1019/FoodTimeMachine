"""登录失败锁定：连续失败、锁定期统一 401、解锁后成功并清零、未知用户不写库。"""
import json
from datetime import datetime, timedelta

from backend.helpers import get_record_store
from backend.routes import auth as auth_route
from tests.conftest import register_user


def _login(client, username, password):
    return client.post(
        '/api/auth/login',
        data=json.dumps({'username': username, 'password': password}),
        content_type='application/json',
    )


def test_five_wrong_passwords_lock_the_account(client, monkeypatch):
    username = 'lockout_user'
    register_user(client, username, 'correctpass123')
    base = datetime(2026, 1, 1, 12, 0, 0)
    monkeypatch.setattr(auth_route, '_now', lambda: base)

    for _ in range(auth_route.MAX_LOGIN_FAILURES):
        resp = _login(client, username, 'wrongpass123')
        assert resp.status_code == 401
        assert json.loads(resp.data) == {'error': '用户名或密码错误'}

    store = get_record_store()
    user = store.get_user_by_username(username)
    assert user['failed_login_attempts'] == auth_route.MAX_LOGIN_FAILURES
    assert user['locked_until'] == (
        base + timedelta(minutes=auth_route.LOGIN_LOCK_MINUTES)
    ).isoformat()

    # 锁定期内正确密码同样返回与密码错误完全一致的 401，且不重置计数。
    locked = _login(client, username, 'correctpass123')
    assert locked.status_code == 401
    assert json.loads(locked.data) == {'error': '用户名或密码错误'}
    assert store.get_user_by_username(username)['failed_login_attempts'] == auth_route.MAX_LOGIN_FAILURES

    # 锁定过期后正确密码可以登录，失败计数与锁定时间一并清零。
    monkeypatch.setattr(
        auth_route, '_now',
        lambda: base + timedelta(minutes=auth_route.LOGIN_LOCK_MINUTES + 1),
    )
    resp = _login(client, username, 'correctpass123')
    assert resp.status_code == 200, resp.data
    assert json.loads(resp.data)['token']
    user = store.get_user_by_username(username)
    assert user['failed_login_attempts'] == 0
    assert user['locked_until'] is None


def test_successful_login_before_threshold_resets_counter(client, monkeypatch):
    username = 'lockout_reset'
    register_user(client, username, 'correctpass123')
    base = datetime(2026, 2, 1, 9, 0, 0)
    monkeypatch.setattr(auth_route, '_now', lambda: base)

    for _ in range(auth_route.MAX_LOGIN_FAILURES - 1):
        assert _login(client, username, 'wrongpass123').status_code == 401

    assert _login(client, username, 'correctpass123').status_code == 200
    user = get_record_store().get_user_by_username(username)
    assert user['failed_login_attempts'] == 0
    assert user['locked_until'] is None

    # 成功登录清零后，仍需重新累计满阈值才会锁定。
    assert _login(client, username, 'wrongpass123').status_code == 401
    assert get_record_store().get_user_by_username(username)['failed_login_attempts'] == 1


def test_unknown_username_never_writes_to_store(client, monkeypatch):
    base = datetime(2026, 3, 1, 9, 0, 0)
    monkeypatch.setattr(auth_route, '_now', lambda: base)
    store = get_record_store()
    before = len(store.list_users())

    resp = _login(client, 'ghost_user_not_here', 'whatever123')

    assert resp.status_code == 401
    assert json.loads(resp.data) == {'error': '用户名或密码错误'}
    assert len(store.list_users()) == before
