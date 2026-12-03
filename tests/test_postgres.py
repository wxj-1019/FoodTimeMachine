"""真实 PostgreSQL 集成测试。

默认跳过；仅在 RUN_POSTGRES_TESTS=1 时连接管理员数据库并为每个用例
创建 ftm_test_<uuid> 一次性数据库，结束后强制删除。
"""
import base64
import io
import json
import os
import threading
import uuid
from datetime import datetime, timedelta

import pytest

from backend.database import PostgresRecordStore
from tests.conftest import PNG_1PX


pytestmark = pytest.mark.postgres
_TEST_DB_PREFIX = 'ftm_test_'


def _import_psycopg2():
    try:
        import psycopg2
        from psycopg2 import sql
        from psycopg2.extras import Json
    except ImportError as exc:
        raise RuntimeError('PostgreSQL 测试需要安装 psycopg2-binary') from exc
    return psycopg2, sql, Json


def _connect_admin(admin_config, database=None):
    psycopg2, _, _ = _import_psycopg2()
    return psycopg2.connect(
        host=admin_config['host'],
        port=admin_config['port'],
        user=admin_config['user'],
        password=admin_config['password'],
        database=database or admin_config['admin_database'],
        connect_timeout=5,
        sslmode=admin_config['sslmode'],
    )


@pytest.fixture(scope='session')
def postgres_admin():
    if os.environ.get('RUN_POSTGRES_TESTS') != '1':
        pytest.skip('未启用 PostgreSQL 集成测试（RUN_POSTGRES_TESTS=1）')
    config = {
        'host': os.environ.get('POSTGRES_TEST_HOST', '127.0.0.1'),
        'port': int(os.environ.get('POSTGRES_TEST_PORT', '5432')),
        'user': os.environ.get('POSTGRES_TEST_USER', 'postgres'),
        'password': os.environ.get('POSTGRES_TEST_PASSWORD', 'postgres'),
        'admin_database': os.environ.get('POSTGRES_TEST_ADMIN_DB', 'postgres'),
        'sslmode': os.environ.get('POSTGRES_TEST_SSLMODE', 'prefer'),
    }
    with _connect_admin(config) as conn:
        with conn.cursor() as cursor:
            cursor.execute('SELECT version()')
            cursor.fetchone()
    return config


@pytest.fixture
def postgres_db(postgres_admin):
    """创建有名称保护的一次性数据库，绝不清理用户通过环境变量指定的库。"""
    _, sql, _ = _import_psycopg2()
    database = f'{_TEST_DB_PREFIX}{uuid.uuid4().hex}'
    conn = _connect_admin(postgres_admin)
    conn.autocommit = True
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(database)))
        yield {
            'type': 'postgres',
            'host': postgres_admin['host'],
            'port': postgres_admin['port'],
            'name': database,
            'user': postgres_admin['user'],
            'password': postgres_admin['password'],
            'connect_timeout': 5,
            'sslmode': postgres_admin['sslmode'],
        }
    finally:
        conn.close()
        if database.startswith(_TEST_DB_PREFIX):
            cleanup = _connect_admin(postgres_admin)
            cleanup.autocommit = True
            try:
                with cleanup.cursor() as cursor:
                    cursor.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(
                        sql.Identifier(database)
                    ))
            finally:
                cleanup.close()


@pytest.fixture
def store(postgres_db):
    return PostgresRecordStore(postgres_db)


@pytest.fixture
def postgres_client(postgres_db, tmp_path, monkeypatch):
    from backend import app as app_module
    from backend import database as database_module
    from backend import helpers as helpers_module

    upload_dir = tmp_path / 'uploads'
    upload_dir.mkdir()
    monkeypatch.setattr(helpers_module, 'METADATA_FILE', str(tmp_path / 'records.json'))
    monkeypatch.setattr(helpers_module, 'UPLOAD_FOLDER', str(upload_dir))
    monkeypatch.setattr(app_module, 'UPLOAD_FOLDER', str(upload_dir))
    monkeypatch.setattr(database_module, 'RUNTIME_CONFIG_FILE', str(tmp_path / 'runtime_config.json'))
    monkeypatch.setattr(database_module, 'RUNTIME_SECRETS_FILE', str(tmp_path / 'runtime_secrets.json'))
    monkeypatch.setenv('DB_TYPE', 'postgres')
    monkeypatch.setenv('DB_HOST', postgres_db['host'])
    monkeypatch.setenv('DB_PORT', str(postgres_db['port']))
    monkeypatch.setenv('DB_NAME', postgres_db['name'])
    monkeypatch.setenv('DB_USER', postgres_db['user'])
    monkeypatch.setenv('DB_PASSWORD', postgres_db['password'])
    monkeypatch.setenv('DB_CONNECT_TIMEOUT', '5')
    monkeypatch.setenv('DB_SSLMODE', postgres_db['sslmode'])
    monkeypatch.setenv('JWT_SECRET_KEY', 'postgres-test-secret-key-1234567890')
    monkeypatch.setenv('ALLOW_REGISTRATION', 'true')

    app = app_module.create_app()
    app.config['TESTING'] = True
    for limiter in app.extensions.get('limiter', set()):
        limiter.enabled = False
    with app.test_client() as client:
        yield client


def _register(client, username):
    response = client.post('/api/auth/register', json={
        'username': username,
        'password': 'testpass123',
    })
    assert response.status_code == 201, response.get_data(as_text=True)
    body = response.get_json()
    return body, {'Authorization': f"Bearer {body['token']}"}


def _create_user(store, suffix):
    user_id = f'user_{suffix}'
    return store.create_user(user_id, f'name_{suffix}', 'hash')


def _raw_connection(config):
    psycopg2, _, _ = _import_psycopg2()
    return psycopg2.connect(
        host=config['host'], port=config['port'], database=config['name'],
        user=config['user'], password=config['password'],
        connect_timeout=5, sslmode=config['sslmode'],
    )


def test_fresh_schema_and_reinitialization(postgres_db):
    store = PostgresRecordStore(postgres_db)
    expected_tables = {
        'records', 'users', 'expenses', 'user_features', 'media_assets', 'share_links',
    }
    required_columns = {
        'records': {'owner_id', 'revision', 'created_at', 'updated_at'},
        'users': {'expires_at', 'partner_id', 'couple_space_id', 'is_admin', 'token_version'},
        'expenses': {'owner_id'},
        'share_links': {'mode_filter', 'high_score_only', 'password_hash', 'revoked', 'expires_at'},
    }
    with store._connection() as cursor:
        cursor.execute("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = current_schema()
        """)
        tables = {row['table_name'] for row in cursor.fetchall()}
        assert expected_tables <= tables
        for table, expected in required_columns.items():
            cursor.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = %s
            """, (table,))
            columns = {row['column_name'] for row in cursor.fetchall()}
            assert expected <= columns
        cursor.execute("""
            SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()
        """)
        indexes = {row['indexname'] for row in cursor.fetchall()}
        assert {
            'idx_records_owner_date', 'idx_records_owner_pagination',
            'idx_records_images_gin', 'idx_expenses_owner_date', 'idx_share_links_owner',
        } <= indexes

    # 第二次初始化不得改表、重复迁移或清空数据。
    store.create({'id': 'stable-record', 'title': '保留我', 'mode': 'food'}, 'owner-a')
    PostgresRecordStore(postgres_db)
    assert store.get('stable-record', 'owner-a')['title'] == '保留我'


def test_record_query_indexes_and_explain_match_pagination_and_containment(store):
    with store._connection() as cursor:
        cursor.execute("""
            SELECT indexname, indexdef FROM pg_indexes
            WHERE schemaname = current_schema()
              AND indexname IN ('idx_records_owner_pagination', 'idx_records_images_gin')
        """)
        definitions = {row['indexname']: ' '.join(row['indexdef'].lower().split())
                       for row in cursor.fetchall()}
        assert '(owner_id, date desc nulls last, created_at desc nulls last, id desc)' in (
            definitions['idx_records_owner_pagination']
        )
        assert 'using gin (images)' in definitions['idx_records_images_gin']

        # 禁掉顺序扫描后，实际分页排序应直接由复合索引提供；JSONB 包含可走 GIN。
        cursor.execute('SET LOCAL enable_seqscan = off')
        cursor.execute("""
            EXPLAIN (COSTS OFF)
            SELECT id FROM records WHERE owner_id = 'owner-a'
            ORDER BY date DESC NULLS LAST, created_at DESC NULLS LAST, id DESC
            LIMIT 20 OFFSET 0
        """)
        pagination_plan = '\n'.join(row['QUERY PLAN'] for row in cursor.fetchall())
        assert 'idx_records_owner_pagination' in pagination_plan.lower()

        cursor.execute("""
            EXPLAIN (COSTS OFF)
            SELECT id FROM records WHERE images @> '["/uploads/shared.png"]'::jsonb
        """)
        images_plan = '\n'.join(row['QUERY PLAN'] for row in cursor.fetchall())
        assert 'idx_records_images_gin' in images_plan.lower()


def _pg_record(store, record_id, owner_id='owner-a', **changes):
    record = {
        'id': record_id, 'mode': 'food', 'title': record_id,
        'description': '', 'location': '', 'date': '2024-01-01',
        'rating': 5, 'images': [], 'createdAt': '2024-01-01T00:00:00',
    }
    record.update(changes)
    result = store.create(record, owner_id)
    assert not result.get('_conflict'), result
    return result


def test_postgres_record_pagination_filters_sort_and_count(store):
    _pg_record(store, 'date-new', date='2025-01-01', createdAt='2020-01-01T00:00:00')
    _pg_record(store, 'tie-a', createdAt='2024-06-02T00:00:00')
    _pg_record(store, 'tie-b', createdAt='2024-06-02T00:00:00')
    _pg_record(store, 'created-new', createdAt='2024-06-03T00:00:00')
    _pg_record(store, 'null-date', date=None, createdAt='2024-06-04T00:00:00')
    _pg_record(store, 'other-owner', owner_id='owner-b', date='2030-01-01')

    page = store.list_paginated('owner-a', page=1, per_page=3)
    assert [item['id'] for item in page['items']] == ['date-new', 'created-new', 'tie-b']
    assert page['pagination'] == {
        'page': 1, 'per_page': 3, 'total': 5, 'total_pages': 2,
        'has_next': True, 'has_prev': False,
    }
    last = store.list_paginated('owner-a', page=2, per_page=3)
    assert [item['id'] for item in last['items']] == ['tie-a', 'null-date']
    assert store.count_records('owner-a') == 5
    assert store.count_records('owner-b') == 1

    _pg_record(store, 'literal', title='Foo', description=r'100% _done', date='2024-05-01')
    _pg_record(store, 'not-literal', title='Foo', description='100X adone', date='2024-05-02')
    _pg_record(store, 'wrong-year', title='needle', date='2023-01-01')
    _pg_record(store, 'wrong-mode', title='needle', mode='travel')
    filtered = store.list_paginated('owner-a', mode='food', keyword='needle', year=2024)
    assert filtered['items'] == []
    literal = store.list_paginated('owner-a', keyword=r'100% _')
    assert [item['id'] for item in literal['items']] == ['literal']


def test_postgres_share_media_common_fallback_and_filters(store):
    _pg_record(store, 'common', images=['/uploads/shared.png'])
    _pg_record(store, 'legacy', images=['/uploads/legacy.png?token=abc&size=2'])
    _pg_record(store, 'prefix-only', images=[
        '/uploads/notexact.png?token=abc', '/uploads/exact.png.backup?token=abc',
    ])
    _pg_record(store, 'own-low', rating=2, images=['/uploads/collision.png'])
    _pg_record(store, 'other-high', owner_id='owner-b', images=['/uploads/collision.png'])
    _pg_record(store, 'travel', mode='travel', images=['/uploads/travel.png'])

    assert store.share_contains_media('owner-a', 'shared.png') is True
    assert store.share_contains_media('owner-a', 'legacy.png') is True
    assert store.share_contains_media('owner-a', 'exact.png') is False
    assert store.share_contains_media('owner-a', 'collision.png') is True
    assert store.share_contains_media('owner-a', 'collision.png', high_score_only=True) is False
    assert store.share_contains_media('owner-b', 'collision.png', high_score_only=True) is True
    assert store.share_contains_media('owner-a', 'travel.png', mode='travel') is True
    assert store.share_contains_media('owner-a', 'travel.png', mode='food') is False


def test_legacy_normalized_schema_upgrade_and_admin_backfill(postgres_db):
    conn = _raw_connection(postgres_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE records (
                    id TEXT PRIMARY KEY, mode TEXT NOT NULL, title TEXT NOT NULL,
                    description TEXT DEFAULT '', location TEXT,
                    latitude DOUBLE PRECISION, longitude DOUBLE PRECISION,
                    date DATE, rating INTEGER, price REAL,
                    tags JSONB DEFAULT '[]', metadata JSONB DEFAULT '{}', images JSONB DEFAULT '[]',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP
                );
                CREATE TABLE users (
                    id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE expenses (
                    id TEXT PRIMARY KEY, record_id TEXT REFERENCES records(id) ON DELETE SET NULL,
                    mode TEXT DEFAULT 'travel', category TEXT DEFAULT '其他', amount REAL NOT NULL,
                    currency TEXT DEFAULT 'CNY', description TEXT DEFAULT '', date DATE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE user_features (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, feature_key TEXT NOT NULL,
                    data_json JSONB NOT NULL, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(owner_id, feature_key)
                );
                INSERT INTO users (id, username, password_hash, created_at) VALUES
                    ('u-first', 'first', 'x', '2020-01-01T00:00:00'),
                    ('u-second', 'second', 'x', '2021-01-01T00:00:00');
                INSERT INTO records (id, mode, title, description, tags, metadata, images, created_at)
                VALUES ('legacy', 'food', '旧记录', '完整保留', '["老店"]',
                        '{"source":"legacy"}', '["/uploads/old.jpg"]', '2020-02-03T04:05:06');
            """)
        conn.commit()
    finally:
        conn.close()

    store = PostgresRecordStore(postgres_db)
    assert store.get_user_by_id('u-first')['is_admin'] == 1
    assert store.get_user_by_id('u-second')['is_admin'] == 0
    # 旧库没有 token_version 列：迁移补列并为存量用户补 0
    assert store.get_user_by_id('u-first')['token_version'] == 0
    assert store.bump_token_version('u-second') == 1
    assert store.bump_token_version('u-second') == 2
    assert store.get_user_by_id('u-first')['token_version'] == 0
    # 旧库记录没有 owner_id：认领之前对其他用户不可见，认领后归属最早的管理员
    assert store.get('legacy', 'u-second') is None
    assert store.claim_orphan_data('u-first') >= 1
    record = store.get('legacy', 'u-first')
    assert record['title'] == '旧记录'
    assert record['tags'] == ['老店']
    assert record['metadata'] == {'source': 'legacy'}
    assert record['images'] == ['/uploads/old.jpg']
    assert record['revision'] == 1
    assert record['createdAt'].startswith('2020-02-03T04:05:06')

    # 已存在 is_admin 后再次初始化不得重跑最早用户回填。
    with store._connection() as cursor:
        cursor.execute("UPDATE users SET is_admin = 0 WHERE id = 'u-first'")
        cursor.execute("UPDATE users SET is_admin = 1 WHERE id = 'u-second'")
    PostgresRecordStore(postgres_db)
    assert store.get_user_by_id('u-first')['is_admin'] == 0
    assert store.get_user_by_id('u-second')['is_admin'] == 1


def test_payload_migration_preserves_business_fields(postgres_db):
    _, _, Json = _import_psycopg2()
    payload = {
        'mode': 'travel', 'title': '旧巴黎', 'description': 'JSON 迁移',
        'location': 'Paris', 'latitude': 48.8566, 'longitude': 2.3522,
        'date': '2019-05-06', 'rating': 5, 'price': 88.5,
        'tags': ['欧洲'], 'metadata': {'is_couple': True},
        'images': ['/uploads/paris.jpg'], 'owner_id': 'legacy-owner',
        'revision': 7, 'createdAt': '2019-05-06T08:09:10',
        'updatedAt': '2019-05-07T08:09:10',
    }
    conn = _raw_connection(postgres_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute('CREATE TABLE records (id TEXT PRIMARY KEY, payload JSONB NOT NULL)')
            cursor.execute('INSERT INTO records (id, payload) VALUES (%s, %s)', ('payload-1', Json(payload)))
        conn.commit()
    finally:
        conn.close()

    store = PostgresRecordStore(postgres_db)
    record = store.get('payload-1', 'legacy-owner')
    assert record['title'] == '旧巴黎'
    assert record['is_couple'] is True
    assert record['tags'] == ['欧洲']
    assert record['images'] == ['/uploads/paris.jpg']
    assert record['revision'] == 7
    assert record['createdAt'].startswith('2019-05-06T08:09:10')
    assert record['updatedAt'].startswith('2019-05-07T08:09:10')
    with store._connection() as cursor:
        assert not store._column_exists(cursor, 'records', 'payload')
    PostgresRecordStore(postgres_db)
    assert store.get('payload-1', 'legacy-owner')['revision'] == 7


def test_payload_migration_failure_rolls_back_schema(postgres_db):
    _, _, Json = _import_psycopg2()
    conn = _raw_connection(postgres_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute('CREATE TABLE records (id TEXT PRIMARY KEY, payload JSONB NOT NULL)')
            cursor.execute('INSERT INTO records (id, payload) VALUES (%s, %s)', ('bad-payload', Json([])))
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(ValueError, match='payload'):
        PostgresRecordStore(postgres_db)

    conn = _raw_connection(postgres_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'records'
            """)
            assert {row[0] for row in cursor.fetchall()} == {'id', 'payload'}
    finally:
        conn.close()


def test_record_crud_owner_isolation_and_atomic_occ(store):
    original = {
        'id': 'shared-client-id', 'mode': 'food', 'title': '原始餐厅',
        'description': 'owner A', 'date': '2024-01-02', 'rating': 5,
        'tags': ['川菜'], 'metadata': {'nested': {'ok': True}},
        'images': ['/uploads/a.jpg'],
    }
    created = store.create(dict(original), 'owner-a')
    assert created['revision'] == 1
    assert store.get(original['id'], 'owner-b') is None
    assert store.list(mode='food', owner_id='owner-a')[0]['metadata'] == {'nested': {'ok': True}}

    attack = store.create({'id': original['id'], 'mode': 'food', 'title': '越权覆盖'}, 'owner-b')
    assert attack['_conflict'] is True
    assert attack['_owner_conflict'] is True
    assert store.get(original['id'], 'owner-a')['title'] == '原始餐厅'

    second = dict(original, title='第二次修改', revision=1)
    assert store.update(original['id'], second, 'owner-a')['revision'] == 2
    assert second['revision'] == 2
    stale = store.update(original['id'], dict(original, title='旧设备', revision=1), 'owner-a')
    assert stale['_conflict'] is True
    assert stale['_current_revision'] == 2
    current = store.get(original['id'], 'owner-a')
    assert current['title'] == '第二次修改'
    assert current['createdAt'] and 'T' in current['createdAt']
    assert current['updatedAt'] and 'T' in current['updatedAt']

    assert store.delete(original['id'], 'owner-b') is None
    assert store.delete(original['id'], 'owner-a')['id'] == original['id']
    assert store.get(original['id'], 'owner-a') is None


def test_replace_records_retains_expense_link_and_returns_diff(store):
    store.create({'id': 'pg-retained-record', 'mode': 'travel', 'title': '旧标题'}, 'owner-a')
    store.create({'id': 'pg-removed-record', 'mode': 'food', 'title': '将删除'}, 'owner-a')
    store.create({'id': 'pg-other-record', 'mode': 'food', 'title': '他人记录'}, 'owner-b')
    store.create_expense({
        'id': 'pg-retained-expense', 'record_id': 'pg-retained-record',
        'amount': 88.5, 'category': '餐饮',
    }, 'owner-a')

    saved, removed = store.replace_records([
        {'id': 'pg-retained-record', 'mode': 'travel', 'title': '新标题', 'revision': 1},
        {'id': 'pg-new-record', 'mode': 'food', 'title': '新记录'},
    ], 'owner-a')

    assert {record['id']: record['revision'] for record in saved} == {
        'pg-retained-record': 2, 'pg-new-record': 1,
    }
    assert [record['id'] for record in removed] == ['pg-removed-record']
    assert store.get('pg-retained-record', 'owner-a')['title'] == '新标题'
    assert store.get('pg-removed-record', 'owner-a') is None
    assert store.get('pg-other-record', 'owner-b')['title'] == '他人记录'
    expenses = store.list_expenses(record_id='pg-retained-record', owner_id='owner-a')
    assert len(expenses) == 1
    assert expenses[0]['record_id'] == 'pg-retained-record'


def test_replace_records_rolls_back_when_second_actual_write_fails(store):
    psycopg2, _, _ = _import_psycopg2()
    store.create({'id': 'pg-existing-record', 'mode': 'travel', 'title': '保持不变'}, 'owner-a')

    with pytest.raises(psycopg2.DataError):
        store.replace_records([
            {'id': 'pg-first-new-record', 'mode': 'travel', 'title': '第一笔已写入', 'date': '2024-01-01'},
            {'id': 'pg-second-new-record', 'mode': 'food', 'title': '第二笔写入失败', 'date': 'not-a-date'},
        ], 'owner-a')

    assert store.get('pg-existing-record', 'owner-a')['title'] == '保持不变'
    assert store.get('pg-first-new-record', 'owner-a') is None
    assert store.get('pg-second-new-record', 'owner-a') is None


def test_replace_records_owner_conflict_rolls_back_earlier_writes(store):
    from backend.database import RecordConflictError

    store.create({'id': 'pg-shared-replace-id', 'mode': 'food', 'title': 'A 的记录'}, 'owner-a')
    store.create({'id': 'pg-owner-b-old', 'mode': 'travel', 'title': 'B 的旧记录'}, 'owner-b')

    with pytest.raises(RecordConflictError) as exc_info:
        store.replace_records([
            {'id': 'pg-written-before-conflict', 'mode': 'travel', 'title': '不应提交'},
            {'id': 'pg-shared-replace-id', 'mode': 'food', 'title': '越权覆盖'},
        ], 'owner-b')

    assert exc_info.value.record['_conflict'] is True
    assert exc_info.value.record['_owner_conflict'] is True
    assert store.get('pg-owner-b-old', 'owner-b')['title'] == 'B 的旧记录'
    assert store.get('pg-written-before-conflict', 'owner-b') is None
    assert store.get('pg-shared-replace-id', 'owner-a')['title'] == 'A 的记录'


def test_expenses_features_and_record_delete_fk(store):
    store.create({'id': 'expense-record', 'mode': 'travel', 'title': '费用关联'}, 'owner-a')
    store.create_expense({'id': 'ea', 'record_id': 'expense-record', 'category': '住宿', 'mode': 'travel', 'amount': 100, 'date': '2024-01-01'}, 'owner-a')
    store.create_expense({'id': 'eb', 'record_id': 'expense-record', 'category': '餐饮', 'mode': 'travel', 'amount': 50, 'date': '2024-01-02'}, 'owner-a')
    store.create_expense({'id': 'ec', 'category': '餐饮', 'mode': 'food', 'amount': 999}, 'owner-b')

    assert {item['id'] for item in store.list_expenses(owner_id='owner-a')} == {'ea', 'eb'}
    stats = store.get_expense_stats('owner-a')
    assert stats['total_count'] == 2
    assert stats['total_amount'] == 150.0
    assert stats['by_category'][0] == {'category': '住宿', 'count': 1, 'amount': 100.0}
    updated = store.update_expense('ea', {'record_id': 'expense-record', 'category': '酒店', 'amount': 120}, 'owner-a')
    assert updated['category'] == '酒店'
    assert updated['created_at'] and 'T' in updated['created_at']
    assert store.update_expense('ea', {'amount': 1}, 'owner-b') is None
    assert store.delete_expense('ea', 'owner-b') is None

    store.save_user_feature('owner-a', 'plans', [{'title': '计划', 'done': False}])
    assert store.get_user_features('owner-a')['plans'][0]['title'] == '计划'
    assert store.get_user_features('owner-b') == {}
    store.save_user_feature('owner-a', 'plans', ['替换'])
    assert store.get_user_features('owner-a')['plans'] == ['替换']
    store.delete_user_feature('owner-a', 'plans')
    assert store.get_user_features('owner-a') == {}

    store.delete('expense-record', 'owner-a')
    remaining = {item['id']: item for item in store.list_expenses(owner_id='owner-a')}
    assert remaining['ea']['record_id'] is None
    assert remaining['eb']['record_id'] is None


def test_media_asset_and_share_store_contracts(store):
    user_a = _create_user(store, 'a')
    user_b = _create_user(store, 'b')
    assert user_a['is_admin'] == 1
    assert user_b['is_admin'] == 0
    # 情侣空间功能已下线：存储层不再提供配对接口
    assert not hasattr(store, 'get_couple_status')
    assert not hasattr(store, 'bind_couple_space')

    store.register_media_asset('media.jpg', user_a['id'])
    assert store.check_media_access('media.jpg', user_a['id']) is True
    assert store.check_media_access('media.jpg', user_b['id']) is False

    # 无主数据：认领后只归管理员，未认领的旧行不再对其他用户可见
    store.create({'id': 'pg_orphan_0001', 'mode': 'travel', 'title': 'orphan'}, '')
    assert store.claim_orphan_data(user_a['id']) >= 1
    assert store.get('pg_orphan_0001', user_a['id']) is not None
    assert store.get('pg_orphan_0001', user_b['id']) is None
    assert store.list_users()[0]['id'] == user_a['id']

    share = store.create_share_link(
        user_a['id'], 'share-token', mode_filter='food', high_score_only=True,
        password_hash='hash', expires_at='2030-01-01T00:00:00',
    )
    assert share['high_score_only'] is True
    loaded = store.get_share_link('share-token')
    assert loaded['password_hash'] == 'hash'
    assert loaded['expires_at'] == '2030-01-01T00:00:00'
    assert len(store.list_share_links(user_a['id'])) == 1
    assert store.revoke_share_link('share-token', user_b['id']) is False
    assert store.revoke_share_link('share-token', user_a['id']) is True
    assert store.get_share_link('share-token')['revoked'] == 1
    assert store.list_share_links(user_a['id']) == []


def test_postgres_media_is_referenced_matches_images_rules_and_local_metadata(store):
    """任意属主的记录引用（images 精确元素 / 旧版 ?query 后缀 / 本地 metadata 条目）都算数。"""
    _create_user(store, 'a')
    _create_user(store, 'b')
    _pg_record(store, 'exact', images=['/uploads/shared.png'])
    _pg_record(store, 'legacy', images=['/uploads/legacy.png?token=abc&size=2'])
    _pg_record(store, 'prefix-only', images=['/uploads/notexact.png?token=abc', '/uploads/exact.png.backup'])
    _pg_record(store, 'meta-local', images=[], metadata={'images': [
        {'filename': 'meta-local.png', 'storage_provider': 'local'},
        {'storage_key': 'meta-key.jpg'},
        {'filename': 'meta-cloud.png', 'storage_provider': 'aliyun'},
        {'filename': 'meta-null.png', 'storage_provider': None},
    ]})
    # 退化数据：非字符串元素、非对象 / 非数组的 metadata.images 都不能让引用查询出错。
    _pg_record(store, 'degenerate', images=[5, None, {'x': 1}],
               metadata={'images': ['plain-string', 7, None, ['x'], {'filename': 'loose.png'}]})
    _pg_record(store, 'dict-shaped', metadata={'images': {'nested': {'filename': 'dict-shaped.png'}}})
    _pg_record(store, 'other-owner', owner_id='owner-b', images=['/uploads/other-owner.png'])

    for referenced in ('shared.png', 'legacy.png', 'notexact.png', 'exact.png.backup', 'other-owner.png',
                       'meta-local.png', 'meta-key.jpg', 'meta-null.png', 'loose.png'):
        assert store.media_is_referenced(referenced) is True, referenced
    for unreferenced in ('meta-cloud.png', 'exact.png', 'dict-shaped.png', 'missing.png'):
        assert store.media_is_referenced(unreferenced) is False, unreferenced
    # 不是合法文件名的输入永远视为“无引用”。
    for invalid in ('shared.png?token=abc', 'shared.png/', '..', '', None, 7):
        assert store.media_is_referenced(invalid) is False, invalid

    # 引用判定不依赖 media_assets 登记（迁移来的行没有登记）。
    assert store.count_media_assets('owner-a') == 0
    _pg_record(store, 'unregistered', images=['/uploads/unregistered.png'])
    assert store.media_is_referenced('unregistered.png') is True
    assert store.count_media_assets('owner-a') == 0

    # 共享引用：删掉一条仍然被引用，删掉最后一条才不再被引用。
    _pg_record(store, 'second-referrer', owner_id='owner-c', images=['/uploads/shared.png'])
    assert store.delete('exact', 'owner-a')['id'] == 'exact'
    assert store.media_is_referenced('shared.png') is True
    assert store.delete('second-referrer', 'owner-c')['id'] == 'second-referrer'
    assert store.media_is_referenced('shared.png') is False


def test_postgres_media_is_referenced_fast_path_uses_gin_index(store):
    _pg_record(store, 'indexed', images=['/uploads/indexed.png'])

    with store._connection() as cursor:
        cursor.execute('SET LOCAL enable_seqscan = off')
        cursor.execute("""
            EXPLAIN (COSTS OFF)
            SELECT EXISTS (SELECT 1 FROM records WHERE images @> '["/uploads/indexed.png"]'::jsonb)
        """)
        plan = '\n'.join(row['QUERY PLAN'] for row in cursor.fetchall()).lower()
    assert 'idx_records_images_gin' in plan


def test_postgres_unregister_media_asset_only_frees_slot_of_matching_owner(store):
    user_a = _create_user(store, 'a')
    user_b = _create_user(store, 'b')
    store.register_media_asset('quota.png', user_a['id'])
    store.register_media_asset('shared-slot.png', user_b['id'])

    # 属主不匹配 / 缺失时不删除登记，配额名额保持占用。
    store.unregister_media_asset('quota.png', user_b['id'])
    store.unregister_media_asset('quota.png', None)
    store.unregister_media_asset('quota.png', '')
    assert store.count_media_assets(user_a['id']) == 1
    assert store.check_media_access('quota.png', user_a['id']) is True

    # 属主匹配时注销；重复调用与从未登记的文件名都是安全的空操作。
    store.unregister_media_asset('quota.png', user_a['id'])
    store.unregister_media_asset('quota.png', user_a['id'])
    store.unregister_media_asset('never-registered.png', user_a['id'])
    store.unregister_media_asset(None, user_a['id'])
    assert store.count_media_assets(user_a['id']) == 0
    # 其他属主的登记不受影响。
    assert store.count_media_assets(user_b['id']) == 1
    assert store.check_media_access('shared-slot.png', user_b['id']) is True


def test_postgres_record_delete_releases_only_unreferenced_media_and_quota(postgres_client, tmp_path):
    """通过 API 走完整链路：PostgreSQL 行不含 owner_id，路由仍需把属主传到配额注销。"""
    from backend import helpers as helpers_module

    _, headers = _register(postgres_client, 'pg_media_owner')
    uploads = tmp_path / 'uploads'
    shared = uploads / 'pg-shared.png'
    owned = uploads / 'pg-owned.png'
    thumbnail = uploads / '.thumbnails' / 'pg-owned.png.webp'
    for path in (shared, owned):
        path.write_bytes(b'asset')
    thumbnail.parent.mkdir(parents=True, exist_ok=True)
    thumbnail.write_bytes(b'cached webp')
    upload = postgres_client.post('/api/upload', headers=headers, data={
        'file': (io.BytesIO(PNG_1PX), 'registered.png'),
    }, content_type='multipart/form-data')
    assert upload.status_code == 200, upload.get_data(as_text=True)
    registered_url = upload.get_json()['url']
    registered = uploads / upload.get_json()['filename']

    for record_id, images in (
        ('pg-shared-a', ['/uploads/pg-shared.png']),
        ('pg-shared-b', ['/uploads/pg-shared.png']),
        ('pg-owned', ['/uploads/pg-owned.png', registered_url]),
    ):
        created = postgres_client.post('/api/records', headers=headers, json={
            'id': record_id, 'mode': 'food', 'title': record_id, 'images': images,
        })
        assert created.status_code == 201, created.get_data(as_text=True)

    store = helpers_module.get_record_store()
    owner_id = store.list_users()[0]['id']
    assert store.count_media_assets(owner_id) == 1

    # 删除第一条共享引用：文件保留且仍可读取
    assert postgres_client.delete('/api/records/pg-shared-a', headers=headers).status_code == 200
    assert shared.is_file()
    assert postgres_client.get('/uploads/pg-shared.png', headers=headers).status_code == 200

    # 删除最后一条共享引用：文件释放
    assert postgres_client.delete('/api/records/pg-shared-b', headers=headers).status_code == 200
    assert not shared.exists()

    # 删除最后一条独占引用：原图、缩略图缓存与配额登记一起释放
    assert postgres_client.delete('/api/records/pg-owned', headers=headers).status_code == 200
    assert not owned.exists() and not thumbnail.exists()
    assert not registered.exists()
    assert store.count_media_assets(owner_id) == 0
    assert helpers_module.UPLOAD_FOLDER == str(uploads)


def test_postgres_api_records_share_and_owner_conflict(postgres_client):
    first, headers_a = _register(postgres_client, 'api_first_admin')
    second, headers_b = _register(postgres_client, 'api_second_user')
    assert first['user']['is_admin'] is True
    assert second['user']['is_admin'] is False
    assert postgres_client.get('/api/admin/overview', headers=headers_a).status_code == 200
    assert postgres_client.get('/api/admin/overview', headers=headers_b).status_code == 403

    record = {
        'id': 'api-stable-id', 'mode': 'food', 'title': '高分餐厅',
        'location': '上海', 'date': '2024-01-01', 'rating': 5,
        'images': [], 'tags': ['本帮菜'], 'metadata': {'source': 'pg-api'},
    }
    created = postgres_client.post('/api/records', headers=headers_a, json=record)
    assert created.status_code == 201, created.get_data(as_text=True)
    assert created.get_json()['revision'] == 1
    conflict = postgres_client.post('/api/records', headers=headers_b, json=dict(record, title='越权'))
    assert conflict.status_code == 409
    assert postgres_client.get('/api/records/api-stable-id', headers=headers_a).get_json()['title'] == '高分餐厅'

    updated = postgres_client.put('/api/records/api-stable-id', headers=headers_a, json={'title': '更新餐厅', 'revision': 1})
    assert updated.status_code == 200
    assert updated.get_json()['revision'] == 2
    stale = postgres_client.put('/api/records/api-stable-id', headers=headers_a, json={'title': '旧版本', 'revision': 1})
    assert stale.status_code == 409
    assert stale.get_json()['current_revision'] == 2

    postgres_client.post('/api/records', headers=headers_a, json={
        'id': 'api-travel-id', 'mode': 'travel', 'title': '普通旅行', 'rating': 2,
    })
    share = postgres_client.post('/api/share-links', headers=headers_a, json={
        'modeFilter': 'food', 'highScoreOnly': True, 'expiresInDays': 7,
    })
    assert share.status_code == 201, share.get_data(as_text=True)
    token = share.get_json()['token']
    public = postgres_client.post(f'/api/share/{token}', json={})
    assert public.status_code == 200
    body = public.get_json()
    assert len(body['records']) == 1
    assert body['records'][0]['title'] == '更新餐厅'
    assert postgres_client.delete(f'/api/share-links/{token}', headers=headers_a).status_code == 200
    assert postgres_client.post(f'/api/share/{token}', json={}).status_code == 404


def test_postgres_api_change_password_logout_all_and_expense_idempotency(postgres_client, postgres_db):
    first, headers_a = _register(postgres_client, 'pg_account_user')
    old_token = first['token']
    second_device = postgres_client.post('/api/auth/login', json={
        'username': 'pg_account_user', 'password': 'testpass123',
    })
    assert second_device.status_code == 200
    headers_b = {'Authorization': f"Bearer {second_device.get_json()['token']}"}

    # 改密：当前密码错误 401；成功后返回当前会话的新 Token
    wrong = postgres_client.post('/api/auth/change-password', headers=headers_a,
                                 json={'currentPassword': 'wrong', 'newPassword': 'newpass12345'})
    assert wrong.status_code == 401
    changed = postgres_client.post('/api/auth/change-password', headers=headers_a,
                                   json={'currentPassword': 'testpass123', 'newPassword': 'newpass12345'})
    assert changed.status_code == 200, changed.get_data(as_text=True)
    headers_new = {'Authorization': f"Bearer {changed.get_json()['token']}"}

    assert postgres_client.get('/api/records', headers=headers_new).status_code == 200
    assert postgres_client.get('/api/records', headers=headers_b).status_code == 401
    assert postgres_client.get('/api/records', headers={'Authorization': f'Bearer {old_token}'}).status_code == 401
    assert postgres_client.post('/api/auth/login', json={
        'username': 'pg_account_user', 'password': 'testpass123',
    }).status_code == 401
    relogin = postgres_client.post('/api/auth/login', json={
        'username': 'pg_account_user', 'password': 'newpass12345',
    })
    assert relogin.status_code == 200
    assert postgres_client.post('/api/records', headers=headers_new, json={
        'id': 'pg-expense-record', 'mode': 'travel', 'title': '费用关联',
    }).status_code == 201

    # 退出全部设备：版本再递增一次，仅当前会话换到新 Token
    logout_all = postgres_client.post('/api/auth/logout-all', headers=headers_new)
    assert logout_all.status_code == 200
    fresh = {'Authorization': f"Bearer {logout_all.get_json()['token']}"}
    assert postgres_client.get('/api/records', headers=headers_new).status_code == 401
    assert postgres_client.get('/api/records', headers={'Authorization': f"Bearer {relogin.get_json()['token']}"}).status_code == 401
    assert postgres_client.get('/api/records', headers=fresh).status_code == 200

    # 费用：客户端 ID 幂等入库、跨用户 record_id 拒绝、删除
    payload = {'id': 'pg_exp_offline_0001', 'amount': 88.5, 'category': '餐饮', 'record_id': 'pg-expense-record'}
    created = postgres_client.post('/api/expenses', headers=fresh, json=payload)
    assert created.status_code == 201, created.get_data(as_text=True)
    assert created.get_json()['id'] == 'pg_exp_offline_0001'
    assert postgres_client.post('/api/expenses', headers=fresh, json=payload).status_code == 200
    listed = postgres_client.get('/api/expenses', headers=fresh).get_json()
    assert [e['id'] for e in listed] == ['pg_exp_offline_0001']

    _, headers_other = _register(postgres_client, 'pg_account_other')
    assert postgres_client.post('/api/expenses', headers=headers_other, json={
        'amount': 1, 'record_id': 'pg-expense-record',
    }).status_code == 400
    assert postgres_client.delete('/api/expenses/pg_exp_offline_0001', headers=headers_other).status_code == 404
    assert postgres_client.delete('/api/expenses/pg_exp_missing_0001', headers=fresh).status_code == 404
    assert postgres_client.delete('/api/expenses/pg_exp_offline_0001', headers=fresh).status_code == 200
    assert postgres_client.get('/api/expenses', headers=fresh).get_json() == []

    # 版本号持久化在 users.token_version（改密一次 + 退出全部设备一次）
    store = PostgresRecordStore(postgres_db)
    assert store.get_user_by_id(first['user']['id'])['token_version'] == 2


def test_postgres_password_share_signs_media_urls(postgres_client):
    """带密码的分享在 PostgreSQL 上同样只下发签名媒体地址，明文密码不再能取图。"""
    _, headers = _register(postgres_client, 'pg_share_owner')
    upload = postgres_client.post('/api/upload', headers=headers, data={
        'file': (io.BytesIO(PNG_1PX), 'pg-share.png'),
    }, content_type='multipart/form-data')
    assert upload.status_code == 200, upload.get_data(as_text=True)
    image_bytes = PNG_1PX
    created = postgres_client.post('/api/records', headers=headers, json={
        'id': 'pg-share-record', 'mode': 'food', 'title': '带图分享', 'images': [upload.get_json()['url']],
    })
    assert created.status_code == 201, created.get_data(as_text=True)

    share = postgres_client.post('/api/share-links', headers=headers, json={'modeFilter': 'food', 'password': 'pgshare9527'})
    assert share.status_code == 201, share.get_data(as_text=True)
    token = share.get_json()['token']
    media = f"/api/share/{token}/media/{upload.get_json()['filename']}"
    assert postgres_client.get(media).status_code == 401
    assert postgres_client.get(f'{media}?pw=pgshare9527').status_code == 401  # 旧的明文密码方式已废弃

    assert postgres_client.post(f'/api/share/{token}', json={'password': '0000'}).status_code == 401
    unlocked = postgres_client.post(f'/api/share/{token}', json={'password': 'pgshare9527'})
    assert unlocked.status_code == 200, unlocked.get_data(as_text=True)
    body = unlocked.get_json()
    assert body['media_expires_at']
    image = body['records'][0]['images'][0]
    assert image.startswith(media + '?mt=') and 'pgshare9527' not in image
    served = postgres_client.get(image)
    assert served.status_code == 200 and served.data == image_bytes


def test_postgres_api_media_acl_and_removed_couple_endpoints(postgres_client):
    from backend.auth import generate_media_token

    user_a, headers_a = _register(postgres_client, 'media_alice')
    user_b, headers_b = _register(postgres_client, 'media_bob')
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ'
        'AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
    )
    upload = postgres_client.post(
        '/api/upload', headers=headers_a,
        data={'file': (io.BytesIO(png), 'couple.png')},
        content_type='multipart/form-data',
    )
    assert upload.status_code == 200, upload.get_data(as_text=True)
    filename = upload.get_json()['filename']
    token_a = generate_media_token(user_a['user']['id'], 'media_alice')
    token_b = generate_media_token(user_b['user']['id'], 'media_bob')
    assert postgres_client.get(f'/uploads/{filename}?token={token_a}').status_code == 200
    # 媒体只对所有者开放；情侣空间已下线，不再有跨账号共享
    assert postgres_client.get(f'/uploads/{filename}?token={token_b}').status_code == 403
    assert postgres_client.get('/api/couple/status', headers=headers_a).status_code == 404
    assert postgres_client.post('/api/couple/invite', headers=headers_a).status_code in (404, 405)
    assert postgres_client.post('/api/couple/bind', headers=headers_b, json={'code': 'X'}).status_code in (404, 405)


def _browser_snapshot_for_postgres(title='浏览器餐厅'):
    data_url = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
    record = {
        'id': 'pg-local-record', 'mode': 'food', 'title': title,
        'description': '来自 IndexedDB', 'date': '2024-05-06', 'rating': 5,
        'tags': ['迁移'], 'metadata': {'nested': {'保留': True}},
        'images': [data_url], 'revision': 9,
        'createdAt': '2024-05-06T01:02:03', 'updatedAt': '2024-05-07T01:02:03',
    }
    return {
        'format': 'foodtime-machine-browser-snapshot', 'version': 1,
        'exportedAt': '2026-11-27T08:00:00Z', 'sourceOrigin': 'http://localhost:5000',
        'localStorage': {
            'footprint_data': [record],
            'footprint_expenses': [{'id': 'pg-local-expense', 'record_id': 'pg-local-record', 'amount': 66.5, 'category': '餐饮', 'date': '2024-05-06'}],
            'footprint_custom_foods': [{'name': '红烧肉'}],
            'footprint_packing_list': [{'name': '证件'}],
            'footprint_config': {'coupleMode': False},
        },
        'indexedDB': {'records': [record], 'outbox': [], 'meta': [{'key': 'source', 'value': 'test'}]},
        'audit': {}, 'stats': {},
    }


def test_browser_snapshot_postgres_apply_repeat_and_nonempty_refusal(store, postgres_db, tmp_path):
    from scripts.migrate_browser_to_postgres import MigrationError, migrate_snapshot

    owner = store.create_user('migration-owner', 'migration_owner', 'hash')
    uploads = tmp_path / 'migration-uploads'
    snapshot = _browser_snapshot_for_postgres()

    dry = migrate_snapshot(snapshot, postgres_db, 'migration_owner', uploads, apply=False)
    assert dry['status'] == 'ready'
    assert dry['records'] == 1
    assert dry['newMediaFiles'] == 1
    assert not uploads.exists()
    assert store.list(owner_id=owner['id']) == []

    migrated = migrate_snapshot(snapshot, postgres_db, 'migration_owner', uploads, apply=True)
    assert migrated['status'] == 'migrated'
    record = store.get('pg-local-record', owner['id'])
    assert record['title'] == '浏览器餐厅'
    assert record['revision'] == 9
    assert record['metadata'] == {'nested': {'保留': True}}
    expenses = store.list_expenses(owner_id=owner['id'])
    assert len(expenses) == 1
    assert expenses[0]['id'] == 'pg-local-expense'
    features = store.get_user_features(owner['id'])
    assert features['custom_foods'] == [{'name': '红烧肉'}]
    assert features['packing_list'] == [{'name': '证件'}]
    assert features['browser_migration_audit']['snapshotHash'] == migrated['snapshotHash']

    filename = record['images'][0].rsplit('/', 1)[-1]
    assert (uploads / filename).is_file()
    assert store.check_media_access(filename, owner['id']) is True

    repeated = migrate_snapshot(snapshot, postgres_db, 'migration_owner', uploads, apply=True)
    assert repeated['status'] == 'already_migrated'
    assert len(store.list(owner_id=owner['id'])) == 1
    assert len(list(uploads.iterdir())) == 1

    changed = _browser_snapshot_for_postgres(title='另一个快照')
    with pytest.raises(MigrationError, match='已有业务数据'):
        migrate_snapshot(changed, postgres_db, 'migration_owner', uploads, apply=True)
    assert store.get('pg-local-record', owner['id'])['title'] == '浏览器餐厅'


def test_browser_snapshot_postgres_late_failure_rolls_back_and_retries(store, postgres_db, tmp_path, monkeypatch):
    import scripts.migrate_browser_to_postgres as migration

    owner = store.create_user('rollback-owner', 'rollback_owner', 'hash')
    uploads = tmp_path / 'rollback-uploads'
    snapshot = _browser_snapshot_for_postgres('回滚测试')
    original_insert = migration._insert_rows

    def fail_after_inserts(*args):
        original_insert(*args)
        raise RuntimeError('模拟最后一个特性写入后的失败')

    monkeypatch.setattr(migration, '_insert_rows', fail_after_inserts)
    with pytest.raises(RuntimeError, match='模拟'):
        migration.migrate_snapshot(snapshot, postgres_db, 'rollback_owner', uploads, apply=True)
    assert store.list(owner_id=owner['id']) == []
    assert store.get_user_features(owner['id']) == {}
    assert not list(uploads.iterdir())

    monkeypatch.setattr(migration, '_insert_rows', original_insert)
    result = migration.migrate_snapshot(snapshot, postgres_db, 'rollback_owner', uploads, apply=True)
    assert result['status'] == 'migrated'
    assert len(store.list(owner_id=owner['id'])) == 1
    assert len(list(uploads.iterdir())) == 1


def test_postgres_connection_is_reused_within_a_thread(store):
    """同一线程内的连续查询复用同一条连接，避免每次查询新建连接。"""
    with store._connection() as cursor:
        cursor.execute('SELECT 1')
        cursor.fetchone()
        first = id(cursor.connection)
    with store._connection() as cursor:
        cursor.execute('SELECT 1')
        cursor.fetchone()
        second = id(cursor.connection)
    assert first == second
    store.close()
    with store._connection() as cursor:
        cursor.execute('SELECT 1')
        cursor.fetchone()
        assert id(cursor.connection) != first


def test_postgres_connection_returns_after_database_and_application_errors(store, monkeypatch):
    psycopg2, _, _ = _import_psycopg2()
    pool = store._get_pool()
    returned = []
    original_putconn = pool.putconn

    def tracked_putconn(conn, close=False):
        returned.append((conn, close))
        return original_putconn(conn, close=close)

    monkeypatch.setattr(pool, 'putconn', tracked_putconn)

    with pytest.raises(psycopg2.Error):
        with store._connection() as cursor:
            failed_connection = cursor.connection
            cursor.execute('SELECT 1 / 0')
    assert returned[-1] == (failed_connection, False)
    assert store.health() is True

    with pytest.raises(RuntimeError, match='application failure'):
        with store._connection() as cursor:
            failed_connection = cursor.connection
            cursor.execute('SELECT 1')
            raise RuntimeError('application failure')
    assert returned[-1] == (failed_connection, False)
    assert store.health() is True


def test_postgres_public_create_update_retry_contract(store):
    original = {
        'id': 'pg-retry-contract', 'mode': 'food', 'title': 'original',
        'date': '2026-01-02', 'createdAt': '2026-01-02T03:04:05',
    }
    assert store.create(dict(original), 'owner-a')['revision'] == 1

    retry = store.create(dict(original, title='must not overwrite', revision=99), 'owner-a')
    assert retry['_already_exists'] is True
    assert retry['_current_record']['title'] == 'original'
    assert retry['_current_record']['revision'] == 1
    assert store.get(original['id'], 'owner-a')['title'] == 'original'

    legacy = store.update(original['id'], dict(original, title='legacy two'), 'owner-a')
    assert legacy['revision'] == 2
    for supplied_revision in (1, 3):
        conflict = store.update(
            original['id'],
            dict(original, title=f'wrong {supplied_revision}', revision=supplied_revision),
            'owner-a',
        )
        assert conflict['_conflict'] is True
        assert conflict['_current_revision'] == 2
        assert conflict['_current_record']['title'] == 'legacy two'
        assert conflict['_current_record']['revision'] == 2

    exact = store.update(
        original['id'], dict(original, title='version three', revision=2), 'owner-a',
    )
    assert exact['id'] == original['id']
    assert exact['revision'] == 3
    assert exact['createdAt'].startswith('2026-01-02T03:04:05')
    assert store.delete(original['id'], 'owner-a') is not None
    assert store.update(original['id'], dict(original, title='resurrection'), 'owner-a') is None
    assert store.get(original['id'], 'owner-a') is None


def _run_concurrent_postgres_api_calls(client, calls):
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(index):
        try:
            with client.application.test_client() as thread_client:
                barrier.wait(timeout=10)
                response = calls[index](thread_client)
                results[index] = (response.status_code, response.get_json())
        except BaseException as exc:
            results[index] = exc

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert all(not thread.is_alive() for thread in threads), 'PostgreSQL API race timed out'
    assert not any(isinstance(result, BaseException) for result in results), results
    return results


def test_postgres_concurrent_identical_post_returns_200_and_201(postgres_client):
    _, headers = _register(postgres_client, 'pg_concurrent_post')
    payload = {
        'id': 'pg-concurrent-post', 'mode': 'food', 'title': 'same payload',
        'date': '2026-01-02', 'createdAt': '2026-01-02T03:04:05',
    }

    results = _run_concurrent_postgres_api_calls(postgres_client, [
        lambda thread_client: thread_client.post('/api/records', json=payload, headers=headers),
        lambda thread_client: thread_client.post('/api/records', json=payload, headers=headers),
    ])

    assert sorted(status for status, body in results) == [200, 201]
    rows = postgres_client.get('/api/records', headers=headers).get_json()
    assert len(rows) == 1
    assert rows[0]['id'] == payload['id']
    assert rows[0]['revision'] == 1


def test_postgres_concurrent_revision_one_updates_return_200_and_409(postgres_client):
    _, headers = _register(postgres_client, 'pg_concurrent_put')
    created = postgres_client.post('/api/records', headers=headers, json={
        'id': 'pg-concurrent-put', 'mode': 'travel', 'title': 'original',
        'date': '2026-01-02',
    })
    assert created.status_code == 201

    results = _run_concurrent_postgres_api_calls(postgres_client, [
        lambda thread_client: thread_client.put(
            '/api/records/pg-concurrent-put',
            json={'title': 'writer A', 'revision': 1}, headers=headers,
        ),
        lambda thread_client: thread_client.put(
            '/api/records/pg-concurrent-put',
            json={'title': 'writer B', 'revision': 1}, headers=headers,
        ),
    ])

    assert sorted(status for status, body in results) == [200, 409]
    success = next(body for status, body in results if status == 200)
    conflict = next(body for status, body in results if status == 409)
    assert success['revision'] == 2
    assert conflict['current_revision'] == 2
    assert conflict['current_record']['title'] == success['title']
    stored = postgres_client.get('/api/records/pg-concurrent-put', headers=headers).get_json()
    assert stored['revision'] == 2
    assert stored['title'] == success['title']


def test_postgres_delete_update_race_never_resurrects_record(postgres_client):
    _, headers = _register(postgres_client, 'pg_delete_update_race')

    for attempt in range(6):
        record_id = f'pg-delete-race-{attempt}'
        created = postgres_client.post('/api/records', headers=headers, json={
            'id': record_id, 'mode': 'travel', 'title': 'before race',
            'date': '2026-01-02',
        })
        assert created.status_code == 201

        results = _run_concurrent_postgres_api_calls(postgres_client, [
            lambda thread_client, current_id=record_id: thread_client.put(
                f'/api/records/{current_id}',
                json={'title': 'racing update', 'revision': 1}, headers=headers,
            ),
            lambda thread_client, current_id=record_id: thread_client.delete(
                f'/api/records/{current_id}', headers=headers,
            ),
        ])

        assert results[0][0] in (200, 404)
        assert results[1][0] == 200
        assert postgres_client.get(
            f'/api/records/{record_id}', headers=headers,
        ).status_code == 404

def test_postgres_login_lockout_and_recovery(postgres_client, monkeypatch):
    """连续失败锁定按账号计数，跨请求生效；窗口过后正确密码恢复并清零。"""
    from datetime import datetime, timedelta
    from backend.routes import auth as auth_routes

    _register(postgres_client, 'pg_lock_user')
    for _ in range(5):
        resp = postgres_client.post('/api/auth/login', json={
            'username': 'pg_lock_user', 'password': 'wrongpass123',
        })
        assert resp.status_code == 401
    blocked = postgres_client.post('/api/auth/login', json={
        'username': 'pg_lock_user', 'password': 'testpass123',
    })
    assert blocked.status_code == 401

    future = datetime.now() + timedelta(minutes=16)
    monkeypatch.setattr(auth_routes, '_now', lambda: future)
    recovered = postgres_client.post('/api/auth/login', json={
        'username': 'pg_lock_user', 'password': 'testpass123',
    })
    assert recovered.status_code == 200, recovered.get_data(as_text=True)


def test_postgres_share_password_lockout_keeps_signed_media(postgres_client, monkeypatch):
    """分享密码连续错误锁定；锁定不影响已签发的媒体令牌，窗口过后可重新解锁。"""
    from datetime import datetime, timedelta
    from backend.routes import share as share_routes

    _, headers = _register(postgres_client, 'pg_share_lock')
    created = postgres_client.post('/api/records', headers=headers, json={
        'id': 'pg-share-lock-record', 'mode': 'food', 'title': '锁定分享',
    })
    assert created.status_code == 201
    share = postgres_client.post('/api/share-links', headers=headers, json={
        'modeFilter': 'all', 'password': 'pgshare9527',
    })
    assert share.status_code == 201, share.get_data(as_text=True)
    token = share.get_json()['token']

    unlocked = postgres_client.post(f'/api/share/{token}', json={'password': 'pgshare9527'})
    assert unlocked.status_code == 200
    media_url = unlocked.get_json()['records'][0]['images'][0] if unlocked.get_json()['records'][0]['images'] else None

    for _ in range(5):
        assert postgres_client.post(f'/api/share/{token}', json={'password': 'wrong-pass'}).status_code == 401
    blocked = postgres_client.post(f'/api/share/{token}', json={'password': 'pgshare9527'})
    assert blocked.status_code == 401
    assert blocked.get_json() == {'error': '密码错误', 'need_password': True}
    if media_url:
        assert postgres_client.get(media_url).status_code == 200

    future = datetime.now() + timedelta(minutes=16)
    monkeypatch.setattr(share_routes, '_now', lambda: future)
    recovered = postgres_client.post(f'/api/share/{token}', json={'password': 'pgshare9527'})
    assert recovered.status_code == 200, recovered.get_data(as_text=True)


def test_postgres_media_access_requires_exact_references(store):
    """未登记文件的回退判断只认精确引用，metadata 中的普通字符串不能越权。"""
    owner_a = store.create_user('pg-acl-a', 'pg_acl_a', 'hash')
    owner_b = store.create_user('pg-acl-b', 'pg_acl_b', 'hash')
    store.create({
        'id': 'pg-acl-record-a', 'mode': 'travel', 'title': 'A 的图',
        'images': ['/uploads/pg-acl-photo.jpg'],
    }, owner_a['id'])
    store.create({
        'id': 'pg-acl-record-b', 'mode': 'travel', 'title': 'B 的记录',
        'images': [], 'metadata': {'note': 'pg-acl-photo.jpg'},
    }, owner_b['id'])

    assert store.check_media_access('pg-acl-photo.jpg', owner_a['id']) is True
    assert store.check_media_access('pg-acl-photo.jpg', owner_b['id']) is False

    current = store.get('pg-acl-record-b', owner_b['id'])
    current['metadata'] = {'images': [{'filename': 'pg-acl-photo.jpg', 'storage_provider': 's3'}]}
    store.update('pg-acl-record-b', current, owner_b['id'])
    assert store.check_media_access('pg-acl-photo.jpg', owner_b['id']) is False
