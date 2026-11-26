"""
附近餐厅推荐 (search_poi_around / /api/nearby-restaurants) 单元与集成测试
所有外部 HTTP 请求均通过 mock requests.get 隔离。
"""
import json

import backend.map_provider as map_provider_module
from backend.map_provider import PROVIDERS


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


AMAP_AROUND_PAYLOAD = {
    'status': '1',
    'count': '2',
    'pois': [
        {
            'name': '张记烤肉',
            'address': '中山路88号',
            'location': '116.407,39.904',
            'type': '餐饮服务;中餐厅',
            'tel': '010-12345678',
            'distance': '350',
            'biz_ext': {'rating': '4.5', 'cost': '98.0'},
            'photos': [{'url': 'https://example.com/p1.jpg'}]
        },
        {
            'name': '无评分小店',
            'location': '116.408,39.905',
            # biz_ext.rating 为空列表时应安全降级为 None
            'biz_ext': {'rating': [], 'cost': None}
        }
    ]
}


BAIDU_AROUND_PAYLOAD = {
    'status': 0,
    'results': [
        {
            'name': '李记火锅',
            'address': '人民路1号',
            'location': {'lat': 39.91, 'lng': 116.41},
            'tag': '美食',
            'telephone': '021-87654321',
            'detail_info': {'distance': 120, 'overall_rating': '4.7', 'price': 150}
        }
    ]
}

TENCENT_AROUND_PAYLOAD = {
    'status': 0,
    'count': 1,
    'data': [
        {
            'title': '王记日料',
            'address': '解放路5号',
            'location': {'lat': 39.92, 'lng': 116.42},
            'category': '美食:日本菜',
            '_distance': 500
        }
    ]
}


# ────────────────── Provider 层 ──────────────────

def test_amap_search_poi_around_params_and_normalize(monkeypatch):
    captured = {}

    def fake_get(url, params=None, timeout=None):
        captured['url'] = url
        captured['params'] = params
        return _FakeResponse(AMAP_AROUND_PAYLOAD)

    monkeypatch.setattr(map_provider_module.requests, 'get', fake_get)
    result = PROVIDERS['amap'].search_poi_around(39.904, 116.407, 'test-key',
                                                 radius=2000, keywords='烤肉', page=2)

    assert captured['url'] == 'https://restapi.amap.com/v3/place/around'
    assert captured['params']['location'] == '116.407,39.904'  # 经度在前
    assert captured['params']['radius'] == 2000
    assert captured['params']['types'] == '020000'  # 餐饮服务类目
    assert captured['params']['keywords'] == '烤肉'
    assert captured['params']['page'] == 2
    assert captured['params']['extensions'] == 'all'

    assert result['success'] is True
    assert result['count'] == 2
    first, second = result['pois']
    assert first['name'] == '张记烤肉'
    assert first['latitude'] == 39.904 and first['longitude'] == 116.407
    assert first['distance'] == 350.0
    assert first['rating'] == 4.5
    assert first['avg_cost'] == 98.0
    assert first['photo'] == 'https://example.com/p1.jpg'
    # 异常 biz_ext 值应安全降级
    assert second['rating'] is None
    assert second['avg_cost'] is None


def test_amap_search_poi_around_failure(monkeypatch):
    monkeypatch.setattr(map_provider_module.requests, 'get',
                        lambda *a, **k: _FakeResponse({'status': '0', 'info': 'INVALID_USER_KEY'}))
    result = PROVIDERS['amap'].search_poi_around(39.9, 116.4, 'bad-key')
    assert result['success'] is False
    assert 'INVALID_USER_KEY' in result['error']


def test_baidu_search_poi_around(monkeypatch):
    captured = {}

    def fake_get(url, params=None, timeout=None):
        captured['url'] = url
        captured['params'] = params
        return _FakeResponse(BAIDU_AROUND_PAYLOAD)

    monkeypatch.setattr(map_provider_module.requests, 'get', fake_get)
    result = PROVIDERS['baidu'].search_poi_around(39.91, 116.41, 'test-ak', page=1)

    assert 'place/v2/search' in captured['url']
    assert captured['params']['location'] == '39.91,116.41'  # 纬度在前
    assert captured['params']['scope'] == 2
    assert captured['params']['tag'] == '美食'
    assert captured['params']['page_num'] == 0  # 百度页码从 0 开始

    assert result['success'] is True
    poi = result['pois'][0]
    assert poi['name'] == '李记火锅'
    assert poi['rating'] == 4.7
    assert poi['avg_cost'] == 150.0
    assert poi['distance'] == 120.0


def test_tencent_search_poi_around(monkeypatch):
    captured = {}

    def fake_get(url, params=None, timeout=None):
        captured['url'] = url
        captured['params'] = params
        return _FakeResponse(TENCENT_AROUND_PAYLOAD)

    monkeypatch.setattr(map_provider_module.requests, 'get', fake_get)
    result = PROVIDERS['tencent'].search_poi_around(39.92, 116.42, 'test-key', radius=3000)

    assert 'place/v1/search' in captured['url']
    assert captured['params']['boundary'] == 'nearby(39.92,116.42,3000)'
    assert captured['params']['orderby'] == '_distance'
    assert '美食' in captured['params']['filter']

    assert result['success'] is True
    poi = result['pois'][0]
    assert poi['name'] == '王记日料'
    assert poi['distance'] == 500.0
    assert poi['rating'] is None  # 基础检索无评分


def test_bing_search_poi_around_unsupported():
    result = PROVIDERS['bing'].search_poi_around(39.9, 116.4, 'key')
    assert result['success'] is False
    assert '不支持' in result['error']


# ────────────────── 路由层 ──────────────────

def test_nearby_restaurants_requires_auth(client):
    resp = client.get('/api/nearby-restaurants?lat=39.9&lng=116.4')
    assert resp.status_code == 401


def test_nearby_restaurants_param_validation(client, auth_header):
    # 缺坐标
    resp = client.get('/api/nearby-restaurants', headers=auth_header)
    assert resp.status_code == 400
    # 非法坐标
    resp = client.get('/api/nearby-restaurants?lat=abc&lng=116.4', headers=auth_header)
    assert resp.status_code == 400
    # 超范围坐标
    resp = client.get('/api/nearby-restaurants?lat=999&lng=116.4', headers=auth_header)
    assert resp.status_code == 400


def test_nearby_restaurants_key_not_configured(client, auth_header, monkeypatch):
    monkeypatch.delenv('AMAP_KEY', raising=False)
    resp = client.get('/api/nearby-restaurants?lat=39.9&lng=116.4', headers=auth_header)
    assert resp.status_code == 400
    assert 'Key 未配置' in json.loads(resp.data)['error']


def test_nearby_restaurants_success_and_radius_clamp(client, auth_header, monkeypatch):
    captured = {}

    def fake_get(url, params=None, timeout=None):
        captured['params'] = params
        return _FakeResponse(AMAP_AROUND_PAYLOAD)

    monkeypatch.setattr(map_provider_module.requests, 'get', fake_get)
    monkeypatch.setenv('MAP_PROVIDER', 'amap')
    monkeypatch.setenv('AMAP_KEY', 'test-key')

    resp = client.get('/api/nearby-restaurants?lat=39.9&lng=116.4&radius=999999',
                      headers=auth_header)
    assert resp.status_code == 200
    data = json.loads(resp.data)
    assert data['success'] is True
    assert data['pois'][0]['name'] == '张记烤肉'
    # 半径应被钳制到 50000
    assert captured['params']['radius'] == 50000

    # 过小半径钳制到 100
    client.get('/api/nearby-restaurants?lat=39.9&lng=116.4&radius=10', headers=auth_header)
    assert captured['params']['radius'] == 100
