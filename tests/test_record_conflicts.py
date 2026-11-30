"""Record retry, optimistic-concurrency, and update-only regression tests."""
import threading
import uuid

import pytest

from backend.database import JsonRecordStore, SQLiteRecordStore
from tests.conftest import register_user


def _record(record_id='record-0001', title='original', **extra):
    record = {
        'id': record_id,
        'mode': 'travel',
        'title': title,
        'description': 'description',
        'location': 'Shanghai',
        'latitude': 31.2304,
        'longitude': 121.4737,
        'date': '2026-01-02',
        'rating': 5,
        'price': 88.5,
        'tags': ['one'],
        'metadata': {'source': 'test'},
        'images': [],
        'createdAt': '2026-01-02T03:04:05',
        'updatedAt': '2026-01-02T03:04:05',
    }
    record.update(extra)
    return record


@pytest.fixture(params=['json', 'sqlite'])
def store_factory(request, tmp_path):
    stores = []

    def factory():
        if request.param == 'json':
            store = JsonRecordStore(str(tmp_path / 'records.json'))
        else:
            store = SQLiteRecordStore(str(tmp_path / 'records.db'))
        stores.append(store)
        return store

    yield factory
    for store in stores:
        close = getattr(store, 'close', None)
        if close:
            close()


@pytest.fixture
def store(store_factory):
    return store_factory()


def _run_store_calls(stores, call):
    barrier = threading.Barrier(len(stores))
    results = [None] * len(stores)

    def worker(index):
        try:
            barrier.wait(timeout=10)
            results[index] = call(stores[index], index)
        except BaseException as exc:  # Surface thread failures in the test thread.
            results[index] = exc
        finally:
            close = getattr(stores[index], 'close', None)
            if close:
                close()

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(len(stores))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert all(not thread.is_alive() for thread in threads), 'concurrent store call timed out'
    assert not any(isinstance(result, BaseException) for result in results), results
    return results


def _run_api_calls(application, calls):
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(index):
        try:
            with application.test_client() as thread_client:
                barrier.wait(timeout=10)
                response = calls[index](thread_client)
                results[index] = (response.status_code, response.get_json())
        except BaseException as exc:
            results[index] = exc

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert all(not thread.is_alive() for thread in threads), 'concurrent API call timed out'
    assert not any(isinstance(result, BaseException) for result in results), results
    return results


def test_create_is_insert_only_and_returns_current_for_same_owner(store):
    original = _record()
    created = store.create(dict(original), 'owner-a')
    assert created['revision'] == 1

    retry = store.create(dict(original, title='must not overwrite', revision=99), 'owner-a')

    assert retry['_already_exists'] is True
    assert retry['_current_record']['title'] == 'original'
    assert retry['_current_record']['revision'] == 1
    stored = store.get(original['id'], 'owner-a')
    assert stored['title'] == 'original'
    assert stored['revision'] == 1
    assert stored['updatedAt'] == original['updatedAt']


def test_create_cross_owner_conflict_is_generic_and_does_not_leak(store):
    store.create(_record(), 'owner-a')

    conflict = store.create(_record(title='attacker'), 'owner-b')

    assert conflict['_conflict'] is True
    assert conflict['_owner_conflict'] is True
    assert '_current_record' not in conflict
    assert '_current_revision' not in conflict
    assert 'title' not in conflict
    assert store.get('record-0001', 'owner-a')['title'] == 'original'
    assert store.get('record-0001', 'owner-b') is None


def test_update_is_update_only_and_path_id_wins(store):
    missing = _record('missing-0001')
    assert store.update('missing-0001', missing, 'owner-a') is None
    assert store.get('missing-0001', 'owner-a') is None

    store.create(_record(), 'owner-a')
    updated = store.update(
        'record-0001', _record('body-id-0001', 'updated'), 'owner-a',
    )

    assert updated['id'] == 'record-0001'
    assert updated['revision'] == 2
    assert updated['title'] == 'updated'
    assert store.get('body-id-0001', 'owner-a') is None
    assert store.get('record-0001', 'owner-a')['revision'] == 2


def test_update_revision_must_match_exactly_and_returns_current(store):
    store.create(_record(), 'owner-a')
    current = store.update('record-0001', _record(title='version two', revision=1), 'owner-a')
    assert current['revision'] == 2

    for supplied_revision in (1, 3):
        conflict = store.update(
            'record-0001',
            _record(title=f'revision {supplied_revision}', revision=supplied_revision),
            'owner-a',
        )
        assert conflict['_conflict'] is True
        assert conflict['_current_revision'] == 2
        assert conflict['_current_record']['title'] == 'version two'
        assert conflict['_current_record']['revision'] == 2

    stored = store.get('record-0001', 'owner-a')
    assert stored['title'] == 'version two'
    assert stored['revision'] == 2


def test_legacy_update_without_revision_uses_atomic_last_writer_wins_increment(store):
    store.create(_record(), 'owner-a')

    second = store.update('record-0001', _record(title='legacy two'), 'owner-a')
    third = store.update('record-0001', _record(title='legacy three'), 'owner-a')

    assert second['revision'] == 2
    assert third['revision'] == 3
    assert store.get('record-0001', 'owner-a')['title'] == 'legacy three'
    assert store.get('record-0001', 'owner-a')['revision'] == 3


def test_deleted_record_update_returns_none_and_never_resurrects(store):
    store.create(_record(), 'owner-a')
    assert store.delete('record-0001', 'owner-a') is not None

    assert store.update('record-0001', _record(title='resurrection'), 'owner-a') is None
    assert store.get('record-0001', 'owner-a') is None


def test_concurrent_identical_create_has_one_insert_and_no_revision_bump(store_factory):
    stores = [store_factory(), store_factory()]
    payload = _record('concurrent-create')

    results = _run_store_calls(
        stores,
        lambda current_store, index: current_store.create(dict(payload), 'owner-a'),
    )

    successes = [result for result in results if not result.get('_already_exists')]
    retries = [result for result in results if result.get('_already_exists')]
    assert len(successes) == 1
    assert len(retries) == 1
    assert successes[0]['revision'] == 1
    assert retries[0]['_current_record']['revision'] == 1
    stored = stores[0].get(payload['id'], 'owner-a')
    assert stored['title'] == payload['title']
    assert stored['revision'] == 1


def test_concurrent_same_revision_updates_have_one_winner(store_factory):
    initializer = store_factory()
    initializer.create(_record('concurrent-update'), 'owner-a')
    stores = [store_factory(), store_factory()]

    results = _run_store_calls(
        stores,
        lambda current_store, index: current_store.update(
            'concurrent-update',
            _record(title=f'writer {index}', revision=1),
            'owner-a',
        ),
    )

    successes = [result for result in results if not result.get('_conflict')]
    conflicts = [result for result in results if result.get('_conflict')]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert successes[0]['revision'] == 2
    assert conflicts[0]['_current_revision'] == 2
    assert conflicts[0]['_current_record']['revision'] == 2
    stored = initializer.get('concurrent-update', 'owner-a')
    assert stored['revision'] == 2
    assert stored['title'] == successes[0]['title']


def test_concurrent_legacy_updates_both_increment_from_actual_current_revision(store_factory):
    initializer = store_factory()
    initializer.create(_record('legacy-concurrent'), 'owner-a')
    stores = [store_factory(), store_factory()]

    results = _run_store_calls(
        stores,
        lambda current_store, index: current_store.update(
            'legacy-concurrent', _record(title=f'legacy writer {index}'), 'owner-a',
        ),
    )

    assert sorted(result['revision'] for result in results) == [2, 3]
    assert initializer.get('legacy-concurrent', 'owner-a')['revision'] == 3


def test_concurrent_delete_and_update_never_resurrects_record(store_factory):
    for attempt in range(4):
        record_id = f'delete-race-{attempt}'
        initializer = store_factory()
        initializer.create(_record(record_id), 'owner-a')
        stores = [store_factory(), store_factory()]

        results = _run_store_calls(
            stores,
            lambda current_store, index: (
                current_store.update(record_id, _record(record_id, 'racing update'), 'owner-a')
                if index == 0 else current_store.delete(record_id, 'owner-a')
            ),
        )

        assert results[1] is not None
        assert results[0] is None or results[0].get('revision') == 2
        assert initializer.get(record_id, 'owner-a') is None


def test_post_replay_returns_unchanged_current_and_ignores_version_timestamps(client, auth_header):
    payload = _record('api-replay-0001', 'replay me')
    first = client.post('/api/records', json=payload, headers=auth_header)
    assert first.status_code == 201
    before = client.get(f"/api/records/{payload['id']}", headers=auth_header).get_json()

    retry_payload = dict(
        payload,
        revision=999,
        createdAt='2030-01-01T00:00:00',
        updatedAt='2030-01-01T00:00:00',
    )
    retry = client.post('/api/records', json=retry_payload, headers=auth_header)

    assert retry.status_code == 200
    assert retry.get_json() == before
    after = client.get(f"/api/records/{payload['id']}", headers=auth_header).get_json()
    assert after == before
    assert after['revision'] == 1


def test_post_changed_or_previously_edited_payload_returns_current_conflict(client, auth_header):
    payload = _record('api-post-conflict', 'original')
    assert client.post('/api/records', json=payload, headers=auth_header).status_code == 201

    changed = client.post(
        '/api/records', json=dict(payload, title='different'), headers=auth_header,
    )
    assert changed.status_code == 409
    assert changed.get_json()['code'] == 409
    assert changed.get_json()['current_revision'] == 1
    assert changed.get_json()['current_record']['title'] == 'original'

    updated = client.put(
        f"/api/records/{payload['id']}",
        json={'title': 'newer edit', 'revision': 1},
        headers=auth_header,
    )
    assert updated.status_code == 200
    replay_after_edit = client.post('/api/records', json=payload, headers=auth_header)
    assert replay_after_edit.status_code == 409
    assert replay_after_edit.get_json()['current_revision'] == 2
    assert replay_after_edit.get_json()['current_record']['title'] == 'newer edit'
    stored = client.get(f"/api/records/{payload['id']}", headers=auth_header).get_json()
    assert stored['title'] == 'newer edit'
    assert stored['revision'] == 2


def test_post_cross_owner_conflict_has_no_current_record_or_revision(client, auth_header):
    payload = _record('api-owner-conflict', 'private')
    assert client.post('/api/records', json=payload, headers=auth_header).status_code == 201
    other = register_user(client, f'other_{uuid.uuid4().hex[:10]}')

    conflict = client.post(
        '/api/records', json=dict(payload, title='attacker'), headers=other,
    )

    assert conflict.status_code == 409
    assert set(conflict.get_json()) == {'error', 'code'}
    assert conflict.get_json()['code'] == 409
    assert client.get(f"/api/records/{payload['id']}", headers=auth_header).get_json()['title'] == 'private'


@pytest.mark.parametrize('revision', [None, '1', 1.0, True, 0, -2])
def test_put_rejects_malformed_revision(client, auth_header, revision):
    payload = _record('invalid-revision-0001', 'original')
    assert client.post('/api/records', json=payload, headers=auth_header).status_code == 201

    response = client.put(
        f"/api/records/{payload['id']}",
        json={'title': 'invalid', 'revision': revision},
        headers=auth_header,
    )

    assert response.status_code == 400
    stored = client.get(f"/api/records/{payload['id']}", headers=auth_header).get_json()
    assert stored['title'] == 'original'
    assert stored['revision'] == 1


def test_put_returns_stored_result_and_stale_or_future_conflicts_include_current(client, auth_header):
    payload = _record('api-put-conflict', 'original')
    assert client.post('/api/records', json=payload, headers=auth_header).status_code == 201

    updated = client.put(
        f"/api/records/{payload['id']}",
        json={'title': 'version two', 'revision': 1},
        headers=auth_header,
    )
    assert updated.status_code == 200
    assert updated.get_json()['id'] == payload['id']
    assert updated.get_json()['title'] == 'version two'
    assert updated.get_json()['revision'] == 2
    assert updated.get_json()['createdAt'] == payload['createdAt']

    for supplied_revision in (1, 3):
        conflict = client.put(
            f"/api/records/{payload['id']}",
            json={'title': f'wrong {supplied_revision}', 'revision': supplied_revision},
            headers=auth_header,
        )
        assert conflict.status_code == 409
        assert conflict.get_json()['current_revision'] == 2
        assert conflict.get_json()['current_record']['title'] == 'version two'
        assert conflict.get_json()['current_record']['revision'] == 2

    stored = client.get(f"/api/records/{payload['id']}", headers=auth_header).get_json()
    assert stored['title'] == 'version two'
    assert stored['revision'] == 2


def test_put_legacy_updates_path_id_and_missing_or_deleted_records(client, auth_header):
    missing_id = 'api-missing-0001'
    missing = client.put(
        f'/api/records/{missing_id}',
        json={'id': 'body-created-id', 'title': 'must not insert'},
        headers=auth_header,
    )
    assert missing.status_code == 404
    assert client.get(f'/api/records/{missing_id}', headers=auth_header).status_code == 404
    assert client.get('/api/records/body-created-id', headers=auth_header).status_code == 404

    payload = _record('api-legacy-put', 'original')
    assert client.post('/api/records', json=payload, headers=auth_header).status_code == 201
    second = client.put(
        f"/api/records/{payload['id']}",
        json={'id': 'body-id-must-lose', 'title': 'legacy two'},
        headers=auth_header,
    )
    third = client.put(
        f"/api/records/{payload['id']}",
        json={'title': 'legacy three'},
        headers=auth_header,
    )
    assert second.status_code == 200
    assert third.status_code == 200
    assert second.get_json()['id'] == payload['id']
    assert second.get_json()['revision'] == 2
    assert third.get_json()['revision'] == 3
    assert client.get('/api/records/body-id-must-lose', headers=auth_header).status_code == 404

    assert client.delete(f"/api/records/{payload['id']}", headers=auth_header).status_code == 200
    deleted = client.put(
        f"/api/records/{payload['id']}", json={'title': 'resurrection'}, headers=auth_header,
    )
    assert deleted.status_code == 404
    assert client.get(f"/api/records/{payload['id']}", headers=auth_header).status_code == 404


def test_sqlite_concurrent_identical_post_returns_200_and_201_with_one_revision_one_row(client, auth_header):
    payload = _record('api-concurrent-post', 'same payload')

    results = _run_api_calls(client.application, [
        lambda thread_client: thread_client.post('/api/records', json=payload, headers=auth_header),
        lambda thread_client: thread_client.post('/api/records', json=payload, headers=auth_header),
    ])

    assert sorted(status for status, body in results) == [200, 201]
    rows = client.get('/api/records', headers=auth_header).get_json()
    assert len(rows) == 1
    assert rows[0]['id'] == payload['id']
    assert rows[0]['revision'] == 1


def test_sqlite_concurrent_revision_one_puts_return_200_and_409(client, auth_header):
    payload = _record('api-concurrent-put', 'original')
    assert client.post('/api/records', json=payload, headers=auth_header).status_code == 201

    results = _run_api_calls(client.application, [
        lambda thread_client: thread_client.put(
            f"/api/records/{payload['id']}",
            json={'title': 'writer A', 'revision': 1}, headers=auth_header,
        ),
        lambda thread_client: thread_client.put(
            f"/api/records/{payload['id']}",
            json={'title': 'writer B', 'revision': 1}, headers=auth_header,
        ),
    ])

    assert sorted(status for status, body in results) == [200, 409]
    success = next(body for status, body in results if status == 200)
    conflict = next(body for status, body in results if status == 409)
    assert success['revision'] == 2
    assert conflict['current_revision'] == 2
    assert conflict['current_record']['title'] == success['title']
    stored = client.get(f"/api/records/{payload['id']}", headers=auth_header).get_json()
    assert stored['revision'] == 2
    assert stored['title'] == success['title']
