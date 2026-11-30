"""记录分页、筛选、稳定排序与分享媒体成员查询测试。"""
import pytest

from backend import helpers as helpers_module
from backend.database import JsonRecordStore, SQLiteRecordStore


@pytest.fixture(params=('json', 'sqlite'))
def record_store(request, tmp_path):
    if request.param == 'json':
        store = JsonRecordStore(str(tmp_path / 'records.json'))
    else:
        store = SQLiteRecordStore(str(tmp_path / 'records.db'))
    yield store
    close = getattr(store, 'close', None)
    if close:
        close()


def _create(store, record_id, owner_id='owner-a', **changes):
    record = {
        'id': record_id,
        'mode': 'food',
        'title': record_id,
        'description': '',
        'location': '',
        'date': '2024-01-01',
        'rating': 5,
        'images': [],
        'createdAt': '2024-01-01T00:00:00',
    }
    record.update(changes)
    result = store.create(record, owner_id)
    assert not result.get('_conflict'), result
    return result


def _ids(result):
    return [item['id'] for item in result['items']]


def test_list_paginated_has_stable_sort_and_response_shape(record_store):
    _create(record_store, 'date-new', date='2025-01-01', createdAt='2020-01-01T00:00:00')
    _create(record_store, 'created-old', createdAt='2024-06-01T00:00:00')
    _create(record_store, 'tie-a', createdAt='2024-06-02T00:00:00')
    _create(record_store, 'tie-b', createdAt='2024-06-02T00:00:00')
    _create(record_store, 'created-new', createdAt='2024-06-03T00:00:00')
    _create(record_store, 'null-a', date=None, createdAt='2024-06-02T00:00:00')
    _create(record_store, 'null-b', date=None, createdAt='2024-06-02T00:00:00')
    _create(record_store, 'null-new', date=None, createdAt='2024-06-03T00:00:00')
    _create(record_store, 'other-owner', owner_id='owner-b', date='2030-01-01')

    expected = [
        'date-new', 'created-new', 'tie-b', 'tie-a', 'created-old',
        'null-new', 'null-b', 'null-a',
    ]
    first = record_store.list_paginated('owner-a', page=1, per_page=3)
    second = record_store.list_paginated('owner-a', page=2, per_page=3)
    third = record_store.list_paginated('owner-a', page=3, per_page=3)

    assert _ids(first) == expected[:3]
    assert _ids(second) == expected[3:6]
    assert _ids(third) == expected[6:]
    assert first['pagination'] == {
        'page': 1,
        'per_page': 3,
        'total': 8,
        'total_pages': 3,
        'has_next': True,
        'has_prev': False,
    }
    assert second['pagination']['has_next'] is True
    assert second['pagination']['has_prev'] is True
    assert third['pagination']['has_next'] is False
    assert third['pagination']['has_prev'] is True
    assert record_store.count_records('owner-a') == 8
    assert record_store.count_records('owner-b') == 1
    assert record_store.count_records('missing-owner') == 0


def test_list_paginated_filters_and_clamps_without_wildcard_expansion(record_store):
    _create(
        record_store, 'filter-match', title='Foo', description='Bar needle',
        location='Paris', date='2024-05-01',
    )
    _create(record_store, 'filter-wrong-year', title='needle', date='2023-05-01')
    _create(record_store, 'filter-wrong-mode', title='needle', mode='travel')
    _create(record_store, 'filter-wrong-owner', owner_id='owner-b', title='needle')
    _create(record_store, 'field-boundary', title='ab', description='cd', date='2024-01-02')
    _create(
        record_store, 'literal-wildcards', title='Literal',
        description=r'100% _done', date='2024-01-03',
    )
    _create(
        record_store, 'not-literal-wildcards', title='Wildcard',
        description='100X adone', date='2024-01-04',
    )

    filtered = record_store.list_paginated(
        'owner-a', mode='food', keyword='NEEDLE', year=2024, per_page=1000,
    )
    assert _ids(filtered) == ['filter-match']
    assert filtered['pagination']['per_page'] == 100
    assert filtered['pagination']['total'] == 1

    boundary = record_store.list_paginated('owner-a', keyword='bc')
    assert _ids(boundary) == ['field-boundary']

    wildcards = record_store.list_paginated('owner-a', keyword=r'100% _')
    assert _ids(wildcards) == ['literal-wildcards']

    clamped = record_store.list_paginated('owner-a', page=0, per_page=0)
    assert clamped['pagination']['page'] == 1
    assert clamped['pagination']['per_page'] == 1
    assert len(clamped['items']) == 1

    empty = record_store.list_paginated('owner-a', keyword='does-not-exist', page=4)
    assert empty['items'] == []
    assert empty['pagination'] == {
        'page': 4,
        'per_page': 20,
        'total': 0,
        'total_pages': 1,
        'has_next': False,
        'has_prev': True,
    }


def test_share_contains_media_is_exact_and_respects_all_filters(record_store):
    _create(record_store, 'shared', images=['/uploads/shared.png'])
    _create(record_store, 'legacy', images=['/uploads/legacy.png?token=abc&size=2'])
    _create(record_store, 'low-score', rating=3, images=['/uploads/low.png'])
    _create(record_store, 'travel', mode='travel', images=['/uploads/travel.png'])
    _create(record_store, 'other', owner_id='owner-b', images=['/uploads/other.png'])
    _create(
        record_store, 'metadata-is-not-share-media',
        metadata={'images': [{'url': '/uploads/metadata.png'}]},
    )
    _create(
        record_store, 'prefixes',
        images=['/uploads/notexact.png', '/uploads/exact.png.backup'],
    )
    _create(record_store, 'own-low-collision', rating=2, images=['/uploads/collision.png'])
    _create(record_store, 'other-high-collision', owner_id='owner-b', images=['/uploads/collision.png'])

    assert record_store.share_contains_media('owner-a', 'shared.png') is True
    assert record_store.share_contains_media('owner-a', 'shared.png', mode='food') is True
    assert record_store.share_contains_media('owner-a', 'shared.png', high_score_only=True) is True
    assert record_store.share_contains_media('owner-a', 'shared.png', mode='travel') is False
    assert record_store.share_contains_media('owner-a', 'legacy.png') is True
    assert record_store.share_contains_media('owner-a', 'legacy.png', mode='food', high_score_only=True) is True
    assert record_store.share_contains_media('owner-a', 'low.png') is True
    assert record_store.share_contains_media('owner-a', 'low.png', high_score_only=True) is False
    assert record_store.share_contains_media('owner-a', 'travel.png', mode='travel') is True
    assert record_store.share_contains_media('owner-a', 'travel.png', mode='food') is False
    assert record_store.share_contains_media('owner-a', 'other.png') is False
    assert record_store.share_contains_media('owner-b', 'other.png') is True
    assert record_store.share_contains_media('owner-a', 'metadata.png') is False
    assert record_store.share_contains_media('owner-a', 'exact.png') is False
    assert record_store.share_contains_media('owner-a', 'exact') is False
    assert record_store.share_contains_media('owner-a', 'shared.png?token=abc') is False
    assert record_store.share_contains_media('owner-a', 'collision.png') is True
    assert record_store.share_contains_media('owner-a', 'collision.png', high_score_only=True) is False
    assert record_store.share_contains_media('owner-b', 'collision.png', high_score_only=True) is True
    assert record_store.share_contains_media('', 'shared.png') is False


def _post_record(client, headers, record_id, **changes):
    payload = {
        'id': record_id,
        'mode': 'food',
        'title': 'needle',
        'description': '',
        'location': 'Paris',
        'date': '2024-01-01',
        'createdAt': '2024-01-01T00:00:00',
    }
    payload.update(changes)
    response = client.post('/api/records', headers=headers, json=payload)
    assert response.status_code == 201, response.get_data(as_text=True)


def test_records_api_preserves_array_and_uses_store_pagination(client, auth_header, monkeypatch):
    _post_record(client, auth_header, 'api-record-a', createdAt='2024-01-02T00:00:00')
    _post_record(client, auth_header, 'api-record-b', title='other', createdAt='2024-01-03T00:00:00')
    _post_record(client, auth_header, 'api-record-c', mode='travel', createdAt='2024-01-04T00:00:00')
    _post_record(client, auth_header, 'api-record-old', date='2023-01-01')

    unpaginated = client.get('/api/records?mode=food', headers=auth_header)
    assert unpaginated.status_code == 200
    assert isinstance(unpaginated.get_json(), list)
    assert len(unpaginated.get_json()) == 3

    store = helpers_module.get_record_store()

    def list_must_not_be_called(*args, **kwargs):
        raise AssertionError('paginated API must not load the full record list')

    monkeypatch.setattr(store, 'list', list_must_not_be_called)
    response = client.get(
        '/api/records?page=1&per_page=1&mode=food&keyword=NEEDLE&year=2024',
        headers=auth_header,
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert [item['id'] for item in body['items']] == ['api-record-a']
    assert body['pagination']['total'] == 1
    assert body['pagination']['total_pages'] == 1


def test_admin_db_status_uses_count_without_listing_records(client, auth_header, monkeypatch):
    store = helpers_module.get_record_store()
    calls = []

    def count_records(owner_id):
        calls.append(owner_id)
        return 17

    def list_must_not_be_called(*args, **kwargs):
        raise AssertionError('database status must not list records')

    monkeypatch.setattr(store, 'count_records', count_records)
    monkeypatch.setattr(store, 'list', list_must_not_be_called)

    response = client.get('/api/admin/db/status', headers=auth_header)
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()['records_count'] == 17
    assert len(calls) == 1
    assert calls[0]
