import base64
from pathlib import Path

import pytest

from scripts.migrate_browser_to_postgres import MigrationError, prepare_snapshot


PNG_1PX = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ'
    'AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)
DATA_URL = 'data:image/png;base64,' + base64.b64encode(PNG_1PX).decode()


def sample_snapshot():
    record = {
        'id': 'record-1', 'mode': 'food', 'title': '本地餐厅',
        'description': '中文与 🍜', 'date': '2024-01-02', 'rating': 5,
        'tags': ['本地'], 'metadata': {'images': [{'dataUrl': DATA_URL, 'exif': {'iso': 100}}]},
        'images': [DATA_URL, DATA_URL], 'revision': 7,
        'createdAt': '2024-01-02T03:04:05', 'updatedAt': '2024-01-03T03:04:05',
    }
    deleted = {'id': 'record-deleted', 'mode': 'travel', 'title': '已删除'}
    return {
        'format': 'foodtime-machine-browser-snapshot', 'version': 1,
        'exportedAt': '2026-11-27T08:00:00Z', 'sourceOrigin': 'http://localhost:5000',
        'localStorage': {
            'footprint_data': [record, deleted],
            'footprint_outbox': [],
            'footprint_expenses': [
                {'id': 'expense-1', 'record_id': 'record-1', 'category': '餐饮', 'amount': 88.5, 'date': '2024-01-02'},
                {'id': 'expense-orphan', 'record_id': 'missing', 'category': '其他', 'amount': 10},
            ],
            'footprint_features': {'wishes': [{'title': '容器中的愿望'}]},
            'travel_plans': [{'title': '独立旅行计划'}],
            'footprint_packing_list': [{'name': '护照'}],
            'footprint_love_capsules': [{'title': '胶囊'}],
            'footprint_custom_foods': [{'name': '自定义菜'}],
            'footprint_config': {'coupleMode': True, 'amapKey': '[EXCLUDED]'},
            'footprint_theme': 'dark',
        },
        'indexedDB': {
            'records': [record],
            'outbox': [{'id': 'out-1', 'action': 'delete', 'recordId': 'record-deleted', 'createdAt': '2026-01-01T00:00:00Z'}],
            'meta': [{'key': 'schema', 'value': 1}],
        },
        'audit': {'excludedKeys': ['footprint_token', 'footprint_user']},
        'stats': {'localRecords': 2, 'indexedRecords': 1},
    }


def test_prepare_snapshot_merges_all_data_and_deduplicates_media(tmp_path):
    prepared = prepare_snapshot(sample_snapshot(), tmp_path / 'uploads')
    assert len(prepared['records']) == 1
    record = prepared['records'][0]
    assert record['id'] == 'record-1'
    assert record['revision'] == 7
    assert record['created_at'] == '2024-01-02T03:04:05'
    assert len(record['images']) == 2
    assert record['images'][0] == record['images'][1]
    assert record['images'][0].startswith('/uploads/')
    assert record['metadata']['images'][0]['exif'] == {'iso': 100}
    assert len(prepared['media']) == 1
    assert not prepared['conflicts']
    assert not prepared['unresolved']

    assert prepared['features']['travel_plans'] == [{'title': '独立旅行计划'}]
    assert prepared['features']['packing_list'] == [{'name': '护照'}]
    assert prepared['features']['love_capsules'] == [{'title': '胶囊'}]
    assert prepared['features']['custom_foods'] == [{'name': '自定义菜'}]
    assert prepared['features']['browser_preferences']['footprint_theme'] == 'dark'
    audit = prepared['features']['browser_migration_audit']
    assert audit['indexedMeta'] == [{'key': 'schema', 'value': 1}]
    assert len(audit['rawExpenses']) == 2

    assert prepared['expenses'][0]['record_id'] == 'record-1'
    assert prepared['expenses'][1]['record_id'] is None
    assert prepared['warnings']
    # 多次预检得到相同哈希和稳定图片文件名。
    again = prepare_snapshot(sample_snapshot(), tmp_path / 'uploads')
    assert again['snapshotHash'] == prepared['snapshotHash']
    assert set(again['media']) == set(prepared['media'])
    assert not (tmp_path / 'uploads').exists()


def test_prepare_snapshot_reports_unresolved_record_conflict(tmp_path):
    snapshot = sample_snapshot()
    first = {'id': 'same-id', 'title': 'A', 'mode': 'food', 'revision': 1}
    second = {'id': 'same-id', 'title': 'B', 'mode': 'food', 'revision': 1}
    snapshot['localStorage']['footprint_data'] = [first]
    snapshot['indexedDB']['records'] = [second]
    snapshot['indexedDB']['outbox'] = []
    prepared = prepare_snapshot(snapshot, tmp_path / 'uploads')
    assert prepared['conflicts'][0]['id'] == 'same-id'


def test_prepare_snapshot_missing_upload_and_exclude_demo(tmp_path):
    snapshot = sample_snapshot()
    snapshot['localStorage']['footprint_data'] = [
        {'id': 'demo_1', 'title': '演示', 'mode': 'food'},
        {'id': 'real-1', 'title': '真实', 'mode': 'food', 'images': ['/uploads/missing.jpg']},
    ]
    snapshot['indexedDB']['records'] = []
    snapshot['indexedDB']['outbox'] = []
    prepared = prepare_snapshot(snapshot, tmp_path / 'uploads', exclude_demo=True)
    assert [row['id'] for row in prepared['records']] == ['real-1']
    assert '找不到图片文件' in prepared['unresolved'][0]


def test_prepare_snapshot_rejects_invalid_json_and_bad_image(tmp_path):
    snapshot = sample_snapshot()
    snapshot['localStorage']['footprint_features'] = ['not-a-dict']
    with pytest.raises(MigrationError, match='footprint_features'):
        prepare_snapshot(snapshot, tmp_path / 'uploads')

    snapshot = sample_snapshot()
    snapshot['localStorage']['footprint_data'][0]['images'] = ['data:image/png;base64,bm90LWEtcG5n']
    snapshot['indexedDB']['records'] = []
    prepared = prepare_snapshot(snapshot, tmp_path / 'uploads')
    assert '图片内容无效' in prepared['unresolved'][0]


def test_browser_exporter_is_read_only_and_excludes_auth():
    source = (Path(__file__).parents[1] / 'scripts' / 'export_browser_local.js').read_text(encoding='utf-8')
    assert "key === 'footprint_token'" in source
    assert "key === 'footprint_user'" in source
    assert "db.transaction(storeName, 'readonly')" in source
    assert 'localStorage.setItem' not in source
    assert 'localStorage.removeItem' not in source
    assert 'fetch(' not in source
