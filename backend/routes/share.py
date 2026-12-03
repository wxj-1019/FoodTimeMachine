"""
足迹 - 轻量只读分享 API 蓝图
生成公开只读链接：好友无需注册即可浏览筛选后的足迹（可选密码保护），
图片经后端代理流式输出，避免向 URL 泄露任何用户凭据。
"""
import io
import os
import secrets
from datetime import datetime, timedelta

from flask import Blueprint, request, jsonify, send_file, send_from_directory, g

from backend import helpers
from backend.auth import login_required, hash_password, check_password, sign_share_media, verify_share_media
from backend.helpers import get_record_store

share_bp = Blueprint('share', __name__)

# 分享有效期选项（天）
ALLOWED_EXPIRY_DAYS = {1, 7, 30, 90, 365}
ALLOWED_MODE_FILTERS = {'all', 'food', 'travel'}

# 连续密码错误达到该次数后锁定分享入口，锁定期间返回与密码错误相同的响应。
MAX_SHARE_PASSWORD_FAILURES = 5
SHARE_PASSWORD_LOCK_MINUTES = 15


def _now():
    """当前时间（测试可替换以推进锁定窗口）。"""
    return datetime.now()


def _share_is_accessible(link: dict) -> bool:
    """校验分享链接可用：未撤销且未过期。"""
    if not link or link.get('revoked'):
        return False
    expires_at = link.get('expires_at')
    if expires_at and expires_at < datetime.now().isoformat():
        return False
    return True


def _password_ok(link: dict, password) -> bool:
    """校验分享密码；无密码的分享直接放行。"""
    if not link.get('password_hash'):
        return True
    return bool(password) and check_password(str(password), link['password_hash'])


def _filtered_records(link: dict) -> list:
    """按分享配置过滤 owner 的记录并做只读脱敏投影。"""
    store = get_record_store()
    mode_filter = link.get('mode_filter') or 'all'
    records = store.list(mode=None if mode_filter == 'all' else mode_filter,
                         owner_id=link['owner_id'])
    if link.get('high_score_only'):
        records = [r for r in records if (r.get('rating') or 0) >= 4]

    token = link['token']
    sanitized = []
    for r in records:
        images = []
        for url in (r.get('images') or []):
            filename = os.path.basename(str(url).split('?')[0])
            if filename:
                images.append(f'/api/share/{token}/media/{filename}')
        sanitized.append({
            'id': r.get('id'),
            'mode': r.get('mode'),
            'title': r.get('title'),
            'description': r.get('description'),
            'location': r.get('location'),
            'latitude': r.get('latitude'),
            'longitude': r.get('longitude'),
            'date': r.get('date'),
            'rating': r.get('rating'),
            'price': r.get('price'),
            'images': images
        })
    sanitized.sort(key=lambda r: r.get('date') or '', reverse=True)
    return sanitized


@share_bp.route('/api/share-links', methods=['POST'])
@login_required
def create_share_link():
    """创建只读分享链接（可选密码保护与有效期）"""
    store = get_record_store()
    owner_id = g.current_user['user_id']

    data = request.get_json(silent=True) or {}
    mode_filter = data.get('modeFilter', 'all')
    if mode_filter not in ALLOWED_MODE_FILTERS:
        return jsonify({'error': '无效的分享范围'}), 400
    high_score_only = bool(data.get('highScoreOnly', False))

    password = (data.get('password') or '').strip()
    if password and len(password) < 8:
        return jsonify({'error': '分享密码至少 8 位'}), 400
    password_hash = hash_password(password) if password else None

    try:
        expires_days = int(data.get('expiresInDays', 0))
    except (TypeError, ValueError):
        expires_days = 0
    expires_at = None
    if expires_days:
        if expires_days not in ALLOWED_EXPIRY_DAYS:
            return jsonify({'error': '无效的有效期选项'}), 400
        expires_at = (datetime.now() + timedelta(days=expires_days)).isoformat()

    token = secrets.token_urlsafe(16)
    link = store.create_share_link(owner_id, token, mode_filter=mode_filter,
                                   high_score_only=high_score_only,
                                   password_hash=password_hash,
                                   expires_at=expires_at)
    link.pop('password_hash', None)
    link['has_password'] = bool(password_hash)
    return jsonify(link), 201


@share_bp.route('/api/share-links', methods=['GET'])
@login_required
def list_share_links():
    """列出我的分享链接"""
    store = get_record_store()
    links = store.list_share_links(g.current_user['user_id'])
    for l in links:
        has_pw = bool(l.pop('password_hash', None))
        l['has_password'] = has_pw
    return jsonify({'links': links})


@share_bp.route('/api/share-links/<token>', methods=['DELETE'])
@login_required
def revoke_share_link(token):
    """撤销分享链接"""
    store = get_record_store()
    ok = store.revoke_share_link(token, g.current_user['user_id'])
    if not ok:
        return jsonify({'error': '分享链接不存在或无权操作'}), 404
    return jsonify({'success': True})


@share_bp.route('/api/share/<token>', methods=['POST'])
def get_share_data(token):
    """公开只读获取分享数据（带密码的分享需提交 password）"""
    store = get_record_store()
    link = store.get_share_link(token)
    if not _share_is_accessible(link):
        return jsonify({'error': '分享不存在或已失效'}), 404

    data = request.get_json(silent=True) or {}
    now = _now()

    locked_until = link.get('locked_until')
    if locked_until:
        if str(locked_until) > now.isoformat():
            # 锁定期间与密码错误使用完全相同的响应，不泄露锁定状态。
            return jsonify({'error': '密码错误', 'need_password': True}), 401
        # 锁定已过期：清零计数后允许本次正常校验。
        store.reset_share_password_failures(token)
        link['failed_attempts'] = 0
        link['locked_until'] = None

    password = data.get('password')
    if not _password_ok(link, password):
        # 空密码只是提示需要密码，不消耗失败次数；非空错误密码才累计。
        if password:
            store.record_share_password_failure(
                token,
                MAX_SHARE_PASSWORD_FAILURES,
                (now + timedelta(minutes=SHARE_PASSWORD_LOCK_MINUTES)).isoformat(),
            )
        return jsonify({'error': '密码错误', 'need_password': True}), 401

    if link.get('password_hash'):
        store.reset_share_password_failures(token)

    owner = store.get_user_by_id(link['owner_id'])
    records = _filtered_records(link)
    media_expires_at = None
    if link.get('password_hash'):
        # 密码只在这里校验一次；图片改用短时效签名令牌，密码不再进入 URL。
        media_expires_at = (datetime.now() + timedelta(hours=12)).isoformat()
        if link.get('expires_at'):
            media_expires_at = min(media_expires_at, link['expires_at'])
        signed = sign_share_media(token, media_expires_at)
        for record in records:
            record['images'] = [f'{url}?mt={signed}' for url in record.get('images', [])]
    return jsonify({
        'success': True,
        'owner_name': owner.get('username') if owner else '',
        'mode_filter': link.get('mode_filter') or 'all',
        'high_score_only': bool(link.get('high_score_only')),
        'media_expires_at': media_expires_at,
        'records': records
    })


@share_bp.route('/api/share/<token>/media/<path:filename>', methods=['GET'])
def share_media(token, filename):
    """公开媒体代理：仅允许输出该分享记录实际引用的本地图片文件"""
    store = get_record_store()
    link = store.get_share_link(token)
    if not _share_is_accessible(link):
        return jsonify({'error': '分享不存在或已失效'}), 404

    # 带密码的分享只接受后端签发的短期签名令牌，不再接受 URL 中的明文密码。
    if link.get('password_hash'):
        if not verify_share_media(token, request.args.get('mt', '')):
            return jsonify({'error': '分享媒体令牌无效或已过期'}), 401

    # 安全校验：存储层按分享范围直接判断成员关系，无需重建整个分享相册。
    requested_filename = filename
    filename = os.path.basename(filename)
    mode_filter = link.get('mode_filter') or 'all'
    if not store.share_contains_media(
            link['owner_id'], filename,
            mode=None if mode_filter == 'all' else mode_filter,
            high_score_only=bool(link.get('high_score_only'))):
        return jsonify({'error': '未找到该分享图片'}), 404

    variant = request.args.get('variant')
    if variant not in (None, 'full', 'thumb'):
        return jsonify({'error': '无效的图片变体'}), 400
    if variant == 'thumb':
        try:
            thumbnail = helpers.get_or_create_thumbnail(requested_filename)
        except (OSError, ValueError):
            return jsonify({'error': '无法生成图片缩略图'}), 422
        if not thumbnail:
            return jsonify({'error': '未找到该分享图片'}), 404
        try:
            with open(thumbnail, 'rb') as cached:
                thumbnail_data = cached.read()
        except OSError:
            return jsonify({'error': '未找到该分享图片'}), 404
        return send_file(io.BytesIO(thumbnail_data), mimetype='image/webp')
    return send_from_directory(helpers.UPLOAD_FOLDER, filename)
