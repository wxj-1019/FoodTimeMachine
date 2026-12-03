"""
足迹 - 认证 API 蓝图
"""
import uuid
from datetime import datetime, timedelta

from flask import Blueprint, request, jsonify, g

from backend.helpers import get_record_store
from backend.auth import hash_password, check_password, generate_token, generate_media_token, login_required

auth_bp = Blueprint('auth', __name__)

# 连续登录失败达到该次数后锁定账号，锁定期间统一返回与密码错误相同的 401 响应。
MAX_LOGIN_FAILURES = 5
LOGIN_LOCK_MINUTES = 15


def _now():
    """当前时间（测试可替换以推进锁定窗口）。"""
    return datetime.now()


@auth_bp.route('/api/auth/register', methods=['POST'])
def register():
    """用户注册"""
    import os
    allow_reg = os.environ.get('ALLOW_REGISTRATION', 'true').lower() in ('true', '1', 'yes')
    if not allow_reg:
        return jsonify({'error': '当前站点已暂停开放新用户注册'}), 403

    data = request.get_json()
    if not data:
        return jsonify({'error': '无效的数据'}), 400
    
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    
    if not username or not password:
        return jsonify({'error': '用户名和密码不能为空'}), 400
    
    if len(username) < 3 or len(username) > 32:
        return jsonify({'error': '用户名长度应为 3-32 个字符'}), 400
    
    if len(password) < 8:
        return jsonify({'error': '密码长度不能少于 8 个字符'}), 400
    
    store = get_record_store()
    if store.get_user_by_username(username):
        return jsonify({'error': '用户名已存在'}), 409
    
    user_id = uuid.uuid4().hex
    password_hash = hash_password(password)
    user = store.create_user(user_id, username, password_hash)
    token = generate_token(user_id, username, user.get('token_version', 0))
    
    return jsonify({
        'message': '注册成功',
        'token': token,
        'user': {'id': user_id, 'username': username, 'is_admin': bool(user.get('is_admin'))}
    }), 201


@auth_bp.route('/api/auth/login', methods=['POST'])
def login():
    """用户登录"""
    data = request.get_json()
    if not data:
        return jsonify({'error': '无效的数据'}), 400
    
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    
    if not username or not password:
        return jsonify({'error': '用户名和密码不能为空'}), 400
    
    store = get_record_store()
    user = store.get_user_by_username(username)
    now = _now()

    if user:
        locked_until = user.get('locked_until')
        if locked_until:
            if str(locked_until) > now.isoformat():
                # 锁定期间不区分“密码错误”和“账号锁定”，避免枚举账号状态。
                return jsonify({'error': '用户名或密码错误'}), 401
            # 锁定已过期：先清零再按正常流程校验。
            store.reset_login_failures(user['id'])
            user['failed_login_attempts'] = 0
            user['locked_until'] = None

    if not user or not check_password(password, user['password_hash']):
        if user:
            store.record_login_failure(
                user['id'],
                MAX_LOGIN_FAILURES,
                (now + timedelta(minutes=LOGIN_LOCK_MINUTES)).isoformat(),
            )
        return jsonify({'error': '用户名或密码错误'}), 401

    store.reset_login_failures(user['id'])
    token = generate_token(user['id'], username, user.get('token_version', 0))
    return jsonify({
        'token': token,
        'user': {'id': user['id'], 'username': username, 'is_admin': bool(user.get('is_admin'))}
    })


@auth_bp.route('/api/auth/me', methods=['GET'])
@login_required
def get_me():
    """获取当前用户信息"""
    return jsonify(g.current_user)


@auth_bp.route('/api/auth/media-token', methods=['GET'])
@login_required
def get_media_token():
    """获取仅用于媒体访问的短期受限 Token (有效期 15 分钟)"""
    user_id = g.current_user['user_id']
    username = g.current_user['username']
    media_token = generate_media_token(user_id, username, expiry_minutes=15,
                                       token_version=g.current_user.get('token_version', 0))
    return jsonify({
        'success': True,
        'media_token': media_token,
        'expires_in': 900
    })


@auth_bp.route('/api/auth/change-password', methods=['POST'])
@login_required
def change_password():
    """修改当前用户密码；成功后其他设备上的旧 Token 全部失效，当前会话换取新 Token。"""
    data = request.get_json(silent=True) or {}
    current_password = data.get('currentPassword') or data.get('current_password') or ''
    new_password = data.get('newPassword') or data.get('new_password') or ''

    if len(new_password) < 8:
        return jsonify({'error': '新密码长度不能少于 8 个字符'}), 400

    store = get_record_store()
    user = store.get_user_by_id(g.current_user['user_id'])
    if not user or not check_password(current_password, user['password_hash']):
        return jsonify({'error': '当前密码不正确'}), 401
    if check_password(new_password, user['password_hash']):
        return jsonify({'error': '新密码不能与当前密码相同'}), 400

    store.update_user_password(user['id'], hash_password(new_password))
    version = store.bump_token_version(user['id'])
    return jsonify({
        'success': True,
        'message': '密码已更新，其他设备需要重新登录',
        'token': generate_token(user['id'], user['username'], version),
    })


@auth_bp.route('/api/auth/logout-all', methods=['POST'])
@login_required
def logout_all_devices():
    """退出全部设备：递增 Token 版本使所有旧 Token 失效，当前会话换取新 Token。"""
    store = get_record_store()
    user = store.get_user_by_id(g.current_user['user_id'])
    if not user:
        return jsonify({'error': '用户不存在'}), 404
    version = store.bump_token_version(user['id'])
    return jsonify({
        'success': True,
        'message': '已退出全部其他设备',
        'token': generate_token(user['id'], user['username'], version),
    })
