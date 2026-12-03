"""
轻量只读分享 (share_links / /api/share/*) 集成测试
覆盖：创建/列表/撤销、公开数据获取、密码保护、有效期、媒体代理鉴权与越权防护。
"""
import json
import os

from backend import helpers as helpers_module
from tests.conftest import register_user, PNG_1PX


def _create_record(client, auth_header, mode='food', rating=None, images=None, title='测试美食'):
    payload = {
        'mode': mode,
        'title': title,
        'description': 'share test',
        'location': '浙江杭州 · 西湖',
        'latitude': 30.2590,
        'longitude': 120.1490,
        'date': '2026-01-15'
    }
    if rating is not None:
        payload['rating'] = rating
    if images is not None:
        payload['images'] = images
    resp = client.post('/api/records',
                       data=json.dumps(payload),
                       content_type='application/json',
                       headers=auth_header)
    assert resp.status_code in (200, 201), resp.data
    return json.loads(resp.data)


def _create_share(client, auth_header, **body):
    return client.post('/api/share-links',
                       data=json.dumps(body),
                       content_type='application/json',
                       headers=auth_header)


def _fetch_share(client, token, password=None):
    body = {'password': password} if password is not None else {}
    return client.post(f'/api/share/{token}',
                       data=json.dumps(body),
                       content_type='application/json')


# ────────────────── 创建与校验 ──────────────────

def test_create_share_requires_auth(client):
    resp = client.post('/api/share-links', data='{}', content_type='application/json')
    assert resp.status_code == 401


def test_create_share_validation(client, auth_header):
    # 非法范围
    resp = _create_share(client, auth_header, modeFilter='secret')
    assert resp.status_code == 400
    # 密码过短
    resp = _create_share(client, auth_header, password='ab')
    assert resp.status_code == 400
    # 非法有效期
    resp = _create_share(client, auth_header, expiresInDays=3)
    assert resp.status_code == 400


def test_create_and_list_share(client, auth_header):
    _create_record(client, auth_header, rating=5)
    resp = _create_share(client, auth_header, modeFilter='food', highScoreOnly=True)
    assert resp.status_code == 201
    link = json.loads(resp.data)
    assert link['token']
    assert link['mode_filter'] == 'food'
    assert link['high_score_only'] is True
    assert link['has_password'] is False
    assert 'password_hash' not in link  # 哈希绝不外泄

    resp = client.get('/api/share-links', headers=auth_header)
    assert resp.status_code == 200
    links = json.loads(resp.data)['links']
    assert any(l['token'] == link['token'] for l in links)


# ────────────────── 公开数据获取 ──────────────────

def test_share_data_filtering_and_sanitization(client, auth_header):
    # 用户A：1 条高分美食 + 1 条低分美食 + 1 条旅行
    _create_record(client, auth_header, mode='food', rating=5, title='高分火锅')
    _create_record(client, auth_header, mode='food', rating=2, title='低分快餐')
    _create_record(client, auth_header, mode='travel', title='西湖漫步')
    # 用户B 的记录不应出现在 A 的分享里
    other_header = register_user(client, 'share_other_user')
    _create_record(client, other_header, mode='food', rating=5, title='别人的店')

    resp = _create_share(client, auth_header, modeFilter='food', highScoreOnly=True)
    token = json.loads(resp.data)['token']

    resp = _fetch_share(client, token)
    assert resp.status_code == 200
    data = json.loads(resp.data)
    titles = [r['title'] for r in data['records']]
    assert titles == ['高分火锅']  # 只保留高分美食，且不含他人数据
    assert data['owner_name']


def test_share_password_protection(client, auth_header):
    _create_record(client, auth_header, rating=4)
    resp = _create_share(client, auth_header, password='share8888')
    token = json.loads(resp.data)['token']

    # 无密码 → 401 且提示需要密码
    resp = _fetch_share(client, token)
    assert resp.status_code == 401
    assert json.loads(resp.data)['need_password'] is True
    # 错误密码
    resp = _fetch_share(client, token, password='wrong000')
    assert resp.status_code == 401
    # 正确密码
    resp = _fetch_share(client, token, password='share8888')
    assert resp.status_code == 200


def test_share_password_lockout(client, auth_header, monkeypatch):
    """连续 5 次错误后锁定 15 分钟：期间正确密码同样 401，过期后恢复。"""
    from datetime import datetime, timedelta
    from backend.helpers import get_record_store
    from backend.routes import share as share_route

    _create_record(client, auth_header, rating=4)
    token = json.loads(_create_share(client, auth_header, password='share8888').data)['token']
    base = datetime(2026, 1, 1, 12, 0, 0)
    monkeypatch.setattr(share_route, '_now', lambda: base)

    # 空密码只是提示需要密码，不累计失败次数。
    for _ in range(share_route.MAX_SHARE_PASSWORD_FAILURES + 1):
        resp = _fetch_share(client, token)
        assert resp.status_code == 401
        assert json.loads(resp.data) == {'error': '密码错误', 'need_password': True}
    assert get_record_store().get_share_link(token)['failed_attempts'] == 0

    for _ in range(share_route.MAX_SHARE_PASSWORD_FAILURES):
        resp = _fetch_share(client, token, 'wrong000')
        assert resp.status_code == 401
        assert json.loads(resp.data) == {'error': '密码错误', 'need_password': True}

    link = get_record_store().get_share_link(token)
    assert link['failed_attempts'] == share_route.MAX_SHARE_PASSWORD_FAILURES
    assert link['locked_until'] == (
        base + timedelta(minutes=share_route.SHARE_PASSWORD_LOCK_MINUTES)
    ).isoformat()

    # 锁定期间正确密码返回完全相同的 401 响应体。
    locked = _fetch_share(client, token, 'share8888')
    assert locked.status_code == 401
    assert json.loads(locked.data) == {'error': '密码错误', 'need_password': True}
    assert get_record_store().get_share_link(token)['failed_attempts'] == (
        share_route.MAX_SHARE_PASSWORD_FAILURES
    )

    # 锁定过期后正确密码恢复访问并清零计数。
    monkeypatch.setattr(
        share_route, '_now',
        lambda: base + timedelta(minutes=share_route.SHARE_PASSWORD_LOCK_MINUTES + 1),
    )
    unlocked = _fetch_share(client, token, 'share8888')
    assert unlocked.status_code == 200, unlocked.data
    link = get_record_store().get_share_link(token)
    assert link['failed_attempts'] == 0
    assert link['locked_until'] is None


def test_share_media_signed_urls_keep_working_while_locked(client, auth_header, monkeypatch):
    """分享入口锁定不应影响已签发的媒体令牌。"""
    from datetime import datetime
    from backend.routes import share as share_route

    filename = 'share_lockout_media.png'
    with open(os.path.join(helpers_module.UPLOAD_FOLDER, filename), 'wb') as handle:
        handle.write(PNG_1PX)
    _create_record(client, auth_header, mode='food', rating=5,
                   images=[f'/uploads/{filename}'])

    token = json.loads(_create_share(
        client, auth_header, modeFilter='food', password='share8888',
    ).data)['token']
    unlocked = json.loads(_fetch_share(client, token, 'share8888').data)
    media_url = unlocked['records'][0]['images'][0]
    assert client.get(media_url).status_code == 200

    monkeypatch.setattr(share_route, '_now', lambda: datetime(2026, 1, 1, 12, 0, 0))
    for _ in range(share_route.MAX_SHARE_PASSWORD_FAILURES):
        assert _fetch_share(client, token, 'wrong000').status_code == 401

    # 入口已锁定：正确密码仍 401，但之前签发的签名媒体 URL 必须保持可用。
    locked = _fetch_share(client, token, 'share8888')
    assert locked.status_code == 401
    assert json.loads(locked.data) == {'error': '密码错误', 'need_password': True}
    assert client.get(media_url).status_code == 200


def test_share_revocation_and_expiry(client, auth_header):
    from datetime import datetime, timedelta
    from backend.helpers import get_record_store

    _create_record(client, auth_header, rating=4)
    resp = _create_share(client, auth_header)
    token = json.loads(resp.data)['token']
    assert _fetch_share(client, token).status_code == 200

    # 他人无法撤销
    other_header = register_user(client, 'share_stranger')
    resp = client.delete(f'/api/share-links/{token}', headers=other_header)
    assert resp.status_code == 404
    # 本人撤销后失效
    resp = client.delete(f'/api/share-links/{token}', headers=auth_header)
    assert resp.status_code == 200
    assert _fetch_share(client, token).status_code == 404

    # 过期链接直接失效（绕过路由用 store 造一条昨天的）
    store = get_record_store()
    expired_token = 'expiredtokentest123'
    store.create_share_link('u1', expired_token,
                            expires_at=(datetime.now() - timedelta(days=1)).isoformat())
    resp = _fetch_share(client, expired_token)
    assert resp.status_code == 404


def test_share_not_found(client):
    assert _fetch_share(client, 'no-such-token').status_code == 404


# ────────────────── 媒体代理 ──────────────────

def test_share_media_proxy(client, auth_header, monkeypatch):
    # 上传一张真实图片并挂到记录
    filename = 'share_test_img.png'
    with open(os.path.join(helpers_module.UPLOAD_FOLDER, filename), 'wb') as f:
        f.write(PNG_1PX)
    _create_record(client, auth_header, mode='food', rating=5,
                   images=[f'/uploads/{filename}'], title='带图美食')

    resp = _create_share(client, auth_header, modeFilter='food')
    token = json.loads(resp.data)['token']

    # 数据里的图片 URL 已重写为代理地址
    data = json.loads(_fetch_share(client, token).data)
    assert data['records'][0]['images'] == [f'/api/share/{token}/media/{filename}']

    # 单张媒体校验走存储层成员查询，不能再次调用 _filtered_records 重建相册。
    from backend.routes import share as share_route
    store = helpers_module.get_record_store()
    owner_id = store.get_share_link(token)['owner_id']
    membership_calls = []
    real_membership = store.share_contains_media

    def tracked_membership(*args, **kwargs):
        membership_calls.append((args, kwargs))
        return real_membership(*args, **kwargs)

    def fail_filtered_records(link):
        raise AssertionError('share media must not rebuild the album')

    monkeypatch.setattr(store, 'share_contains_media', tracked_membership)
    monkeypatch.setattr(share_route, '_filtered_records', fail_filtered_records)

    # 代理可正常输出被引用的图片
    resp = client.get(f'/api/share/{token}/media/{filename}')
    assert resp.status_code == 200
    assert resp.data == PNG_1PX
    assert membership_calls[0] == (
        (owner_id, filename), {'mode': 'food', 'high_score_only': False},
    )

    # 未被引用的文件（即使存在于 uploads）拒绝访问 —— 防越权遍历
    secret = 'someone_else_secret.png'
    with open(os.path.join(helpers_module.UPLOAD_FOLDER, secret), 'wb') as f:
        f.write(PNG_1PX)
    resp = client.get(f'/api/share/{token}/media/{secret}')
    assert resp.status_code == 404

    # 目录穿越风格文件名被规范化拒绝
    resp = client.get(f'/api/share/{token}/media/..%2F..%2Fapp.py')
    assert resp.status_code == 404


def test_share_media_password_uses_signed_token(client, auth_header):
    """带密码的分享：密码只在解锁时校验一次，图片改用短期签名令牌，密码不再进入 URL。"""
    import base64
    from datetime import datetime, timedelta
    from backend.auth import sign_share_media

    filename = 'share_pw_img.png'
    with open(os.path.join(helpers_module.UPLOAD_FOLDER, filename), 'wb') as f:
        f.write(PNG_1PX)
    _create_record(client, auth_header, mode='food', rating=5,
                   images=[f'/uploads/{filename}'])

    resp = _create_share(client, auth_header, modeFilter='food', password='share9527')
    token = json.loads(resp.data)['token']
    media_url = f'/api/share/{token}/media/{filename}'

    # 未解锁：不带参数、带明文密码（旧方案，已废弃）或伪造令牌，一律 401
    assert client.get(media_url).status_code == 401
    assert client.get(f'{media_url}?pw=share9527').status_code == 401
    assert client.get(f'{media_url}?mt=forged').status_code == 401

    # 密码错误时不下发任何图片地址
    wrong = client.post(f'/api/share/{token}', data=json.dumps({'password': '0000'}),
                        content_type='application/json')
    assert wrong.status_code == 401
    assert 'records' not in json.loads(wrong.data)

    # 正确密码解锁后得到带签名令牌的图片地址；密码本身不出现在 URL 中
    unlocked = json.loads(_fetch_share(client, token, 'share9527').data)
    assert unlocked['media_expires_at']
    image = unlocked['records'][0]['images'][0]
    assert image.startswith(f'{media_url}?mt=')
    assert 'share9527' not in image
    resp = client.get(image)
    assert resp.status_code == 200
    assert resp.data == PNG_1PX

    signed = image.split('?mt=', 1)[1]

    # 令牌与分享绑定：拿到别的分享上使用无效
    other_token = json.loads(_create_share(client, auth_header, modeFilter='food', password='share2468').data)['token']
    assert client.get(f'/api/share/{other_token}/media/{filename}?mt={signed}').status_code == 401

    # 过期令牌失效
    expired = sign_share_media(token, (datetime.now() - timedelta(minutes=1)).isoformat())
    assert client.get(f'{media_url}?mt={expired}').status_code == 401

    # 篡改令牌内容（替换为其他分享的 token）而保留原签名，校验失败
    body, signature = signed.split('.', 1)
    forged_payload = base64.urlsafe_b64encode(json.dumps(
        {'exp': unlocked['media_expires_at'], 't': other_token}, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')).rstrip(b'=').decode('ascii')
    assert client.get(f'{media_url}?mt={forged_payload}.{signature}').status_code == 401

    # 分享本身不足 12 小时过期时，媒体令牌的过期时间被压到分享的过期时间
    from datetime import datetime, timedelta
    from backend.auth import hash_password, sign_share_media, verify_token
    from backend.helpers import get_record_store
    owner_id = verify_token(auth_header['Authorization'].split(' ')[1])['sub']
    soon = (datetime.now() + timedelta(hours=1)).isoformat()
    brief_token = 'brief' + os.urandom(8).hex()
    get_record_store().create_share_link(owner_id, brief_token, mode_filter='food', high_score_only=False,
                                         password_hash=hash_password('share9527'), expires_at=soon)
    brief = json.loads(_fetch_share(client, brief_token, 'share9527').data)
    assert brief['media_expires_at'] == soon
    assert client.get(brief['records'][0]['images'][0]).status_code == 200


def test_share_thumbnail_requires_mt_rejects_traversal_and_keeps_full_original(client, auth_header):
    import io
    from PIL import Image

    filename = 'share_thumb.jpg'
    original_path = os.path.join(helpers_module.UPLOAD_FOLDER, filename)
    source = Image.new('RGB', (1200, 600), (30, 120, 200))
    source.save(original_path, format='JPEG', quality=95)
    with open(original_path, 'rb') as original_file:
        original_bytes = original_file.read()
    _create_record(client, auth_header, mode='food', rating=5,
                   images=[f'/uploads/{filename}'])

    token = json.loads(_create_share(
        client, auth_header, modeFilter='food', password='share9527',
    ).data)['token']
    media_url = f'/api/share/{token}/media/{filename}'
    cache_path = os.path.join(helpers_module.UPLOAD_FOLDER, '.thumbnails', f'{filename}.webp')

    assert client.get(f'{media_url}?variant=thumb').status_code == 401
    assert client.get(f'{media_url}?variant=thumb&mt=forged').status_code == 401
    assert not os.path.exists(cache_path)

    unlocked = json.loads(_fetch_share(client, token, 'share9527').data)
    image_url = unlocked['records'][0]['images'][0]
    assert image_url.startswith(f'{media_url}?mt=')
    assert 'variant=' not in image_url  # 相册 JSON 与画廊仍保存原图地址

    assert client.get(f'{image_url}&variant=large').status_code == 400
    assert not os.path.exists(cache_path)
    traversal_url = image_url.replace(f'/media/{filename}', f'/media/..%2F{filename}')
    assert client.get(f'{traversal_url}&variant=thumb').status_code == 404
    assert not os.path.exists(cache_path)

    thumbnail = client.get(f'{image_url}&variant=thumb')
    assert thumbnail.status_code == 200, thumbnail.data
    assert thumbnail.mimetype == 'image/webp'
    with Image.open(io.BytesIO(thumbnail.data)) as image:
        assert image.format == 'WEBP'
        assert image.size == (640, 320)
    assert os.path.isfile(cache_path)

    full = client.get(image_url)
    assert full.status_code == 200
    assert full.data == original_bytes
