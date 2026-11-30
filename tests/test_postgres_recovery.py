"""PostgreSQL 空库上的真实 API 灾备恢复演练；默认由共享 fixture 跳过。"""
import hashlib
import io
import json
import zipfile

import pytest

from backend.auth import hash_password
from backend.database import PostgresRecordStore
from tests.conftest import PNG_1PX
# 复用带 ftm_test_<uuid> 名称保护、自动创建/销毁临时库的 fixtures。
from tests.test_postgres import postgres_admin, postgres_db, postgres_client  # noqa: F401


pytestmark = pytest.mark.postgres


def _valid_recovery_archive():
    media = PNG_1PX
    filename = 'pg-recovery.png'
    password_hash = hash_password('pg-recovery-pass')
    records = [{
        'id': 'pg_recovery_record', 'mode': 'food', 'title': 'PG 恢复餐厅',
        'description': '合成 ZIP 恢复到空库', 'location': '杭州',
        'date': '2026-03-04', 'rating': 5, 'price': 88.5,
        'tags': ['杭帮菜'], 'images': [f'/uploads/{filename}?source=zip#media'],
        'metadata': {'images': [
            {
                'filename': filename, 'storage_key': filename,
                'storage_provider': 'local', 'url': f'/uploads/{filename}',
            },
            {
                'filename': 'pg-cloud-only.jpg', 'storage_provider': 'aws',
                'url': 'https://example.invalid/pg-cloud-only.jpg',
            },
        ]},
        'revision': 1, 'createdAt': '2026-03-04T05:06:07',
        'updatedAt': '2026-03-04T05:06:07',
    }]
    expenses = [{
        'id': 'pg_recovery_expense', 'record_id': 'pg_recovery_record',
        'mode': 'food', 'category': '餐饮', 'amount': 88.5,
        'currency': 'CNY', 'description': '保持记录关联', 'date': '2026-03-04',
        'created_at': '2026-03-04T05:07:08',
    }]
    features = {
        'custom_foods': [{'name': '西湖醋鱼', 'source': 'recovery'}],
        'packing_list': [{'name': '相机', 'done': False}],
    }
    share_links = [{
        'token': 'pg_recovery_share_token', 'mode_filter': 'food',
        'high_score_only': True, 'password_hash': password_hash,
        'revoked': False, 'created_at': '2026-03-04T05:08:09', 'expires_at': None,
    }]
    manifest = {
        'version': '1.0', 'type': 'footprint_disaster_recovery_backup',
        'export_time': '2026-03-04T05:09:10Z', 'user': 'synthetic-source',
        'record_count': 1, 'features_count': 2, 'expense_count': 1,
        'share_link_count': 1, 'media_count': 1, 'expected_media_count': 1,
        'media': [{
            'name': filename, 'archive': f'media/{filename}',
            'size': len(media), 'sha256': hashlib.sha256(media).hexdigest(),
        }],
        'missing_media': [],
    }

    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, value in (
            ('records.json', records), ('features.json', features),
            ('expenses.json', expenses), ('share_links.json', share_links),
            ('manifest.json', manifest),
        ):
            archive.writestr(name, json.dumps(value, ensure_ascii=False))
        archive.writestr(f'media/{filename}', media)
    return output.getvalue(), password_hash


def test_postgres_synthetic_zip_restores_into_empty_database(postgres_client, postgres_db, tmp_path):
    """不触碰正式库：postgres_client 指向本用例专属的空 PostgreSQL 数据库。"""
    registered = postgres_client.post('/api/auth/register', json={
        'username': 'pg_recovery_admin', 'password': 'testpass123',
    })
    assert registered.status_code == 201, registered.data
    user = registered.get_json()['user']
    headers = {'Authorization': f"Bearer {registered.get_json()['token']}"}
    assert user['is_admin'] is True
    assert postgres_client.get('/api/records', headers=headers).get_json() == []
    assert postgres_client.get('/api/expenses', headers=headers).get_json() == []
    assert postgres_client.get('/api/features', headers=headers).get_json()['features'] == {}

    archive_bytes, original_password_hash = _valid_recovery_archive()
    response = postgres_client.post('/api/admin/restore/full', headers=headers, data={
        'file': (io.BytesIO(archive_bytes), 'pg-recovery.zip'),
    }, content_type='multipart/form-data')
    assert response.status_code == 200, response.data
    result = response.get_json()
    assert result['checksum_status'] == 'verified'
    assert result['partial'] is False
    assert result['records_restored'] == 1
    assert result['features_restored'] == 2
    assert result['expenses_restored'] == 1
    assert result['share_links_restored'] == 1
    assert result['media_restored'] == 1
    assert result['missing_media'] == []
    assert result['skipped_records'] == []
    assert result['skipped_expenses'] == []
    assert result['skipped_share_links'] == []

    # 直接核对临时 PG 中的持久化记录、外键关联、功能、分享哈希与媒体 ACL。
    store = PostgresRecordStore(postgres_db)
    record = store.get('pg_recovery_record', user['id'])
    assert record['title'] == 'PG 恢复餐厅'
    assert record['images'] == ['/uploads/pg-recovery.png?source=zip#media']
    assert record['metadata']['images'][0]['storage_provider'] == 'local'
    expenses = store.list_expenses(record_id='pg_recovery_record', owner_id=user['id'])
    assert len(expenses) == 1
    assert expenses[0]['id'] == 'pg_recovery_expense'
    assert expenses[0]['record_id'] == 'pg_recovery_record'
    assert expenses[0]['amount'] == 88.5
    features = store.get_user_features(user['id'])
    assert features['custom_foods'] == [{'name': '西湖醋鱼', 'source': 'recovery'}]
    assert features['packing_list'] == [{'name': '相机', 'done': False}]
    share = store.get_share_link('pg_recovery_share_token')
    assert share['owner_id'] == user['id']
    assert share['mode_filter'] == 'food'
    assert bool(share['high_score_only']) is True
    assert share['password_hash'] == original_password_hash
    assert store.check_media_access('pg-recovery.png', user['id']) is True

    media_path = tmp_path / 'uploads' / 'pg-recovery.png'
    assert media_path.read_bytes() == PNG_1PX
    assert hashlib.sha256(media_path.read_bytes()).hexdigest() == hashlib.sha256(PNG_1PX).hexdigest()
    direct = postgres_client.get('/uploads/pg-recovery.png', headers=headers)
    assert direct.status_code == 200 and direct.data == PNG_1PX

    assert postgres_client.post('/api/share/pg_recovery_share_token', json={
        'password': 'wrong-password',
    }).status_code == 401
    public = postgres_client.post('/api/share/pg_recovery_share_token', json={
        'password': 'pg-recovery-pass',
    })
    assert public.status_code == 200, public.data
    public_records = public.get_json()['records']
    assert [item['id'] for item in public_records] == ['pg_recovery_record']
    shared_media = postgres_client.get(public_records[0]['images'][0])
    assert shared_media.status_code == 200 and shared_media.data == PNG_1PX
    store.close()
