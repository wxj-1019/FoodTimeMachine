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
    resp = _create_share(client, auth_header, password='8888')
    token = json.loads(resp.data)['token']

    # 无密码 → 401 且提示需要密码
    resp = _fetch_share(client, token)
    assert resp.status_code == 401
    assert json.loads(resp.data)['need_password'] is True
    # 错误密码
    resp = _fetch_share(client, token, password='0000')
    assert resp.status_code == 401
    # 正确密码
    resp = _fetch_share(client, token, password='8888')
    assert resp.status_code == 200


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

def test_share_media_proxy(client, auth_header):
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

    # 代理可正常输出被引用的图片
    resp = client.get(f'/api/share/{token}/media/{filename}')
    assert resp.status_code == 200
    assert resp.data == PNG_1PX

    # 未被引用的文件（即使存在于 uploads）拒绝访问 —— 防越权遍历
    secret = 'someone_else_secret.png'
    with open(os.path.join(helpers_module.UPLOAD_FOLDER, secret), 'wb') as f:
        f.write(PNG_1PX)
    resp = client.get(f'/api/share/{token}/media/{secret}')
    assert resp.status_code == 404

    # 目录穿越风格文件名被规范化拒绝
    resp = client.get(f'/api/share/{token}/media/..%2F..%2Fapp.py')
    assert resp.status_code == 404


def test_share_media_password(client, auth_header):
    filename = 'share_pw_img.png'
    with open(os.path.join(helpers_module.UPLOAD_FOLDER, filename), 'wb') as f:
        f.write(PNG_1PX)
    _create_record(client, auth_header, mode='food', rating=5,
                   images=[f'/uploads/{filename}'])

    resp = _create_share(client, auth_header, modeFilter='food', password='9527')
    token = json.loads(resp.data)['token']

    # 无密码 / 错密码 → 401
    assert client.get(f'/api/share/{token}/media/{filename}').status_code == 401
    assert client.get(f'/api/share/{token}/media/{filename}?pw=0000').status_code == 401
    # 正确密码 → 200
    resp = client.get(f'/api/share/{token}/media/{filename}?pw=9527')
    assert resp.status_code == 200
