#!/usr/bin/env python3
"""将食光机浏览器完整快照安全迁移到 PostgreSQL。

默认 dry-run；只有 --apply 才写照片和数据库。目标除用户账号外必须为空。
快照是数据文件，请始终通过 --snapshot 传路径，不要把快照放进脚本目录。
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import math
import os
import re
import sys
import urllib.parse
import uuid
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.database import PostgresRecordStore  # noqa: E402

FORMAT = 'foodtime-machine-browser-snapshot'
BUSINESS_TABLES = (
    'records', 'expenses', 'user_features', 'couple_invites',
    'couple_spaces', 'media_assets', 'share_links',
)
FEATURE_KEYS = (
    'travel_plans', 'wishes', 'ingredients', 'anniversaries', 'love_notes',
    'date_plans', 'couple_tasks', 'packing_list', 'love_capsules', 'custom_foods',
)
PREFERENCE_KEYS = {
    'footprint_config', 'footprint_theme', 'footprint_lang', 'footprint_demo',
    'footprint_guide_seen', 'footprint_user_cleared', 'theme', 'lang',
    'couple_mode', 'together_date', 'partner_name',
}
MIME_EXTENSIONS = {
    'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/png': 'png',
    'image/gif': 'gif', 'image/webp': 'webp', 'image/bmp': 'bmp',
}


class MigrationError(RuntimeError):
    """可预期且应向用户清楚报告的迁移错误。"""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _jsonish(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {'unparseableRaw'}:
        return value['unparseableRaw']
    return value


def _timestamp(value: Any, default: str | None = None) -> str:
    value = value or default
    if not value:
        raise MigrationError('缺少时间戳')
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError as exc:
        raise MigrationError(f'无效 ISO 时间戳: {value}') from exc
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.isoformat()


def _date(value: Any) -> str | None:
    if value in (None, ''):
        return None
    text = str(value)
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00')).date().isoformat() if 'T' in text else datetime.strptime(text, '%Y-%m-%d').date().isoformat()
    except ValueError as exc:
        raise MigrationError(f'无效 ISO 日期: {value}') from exc


def _number(value: Any, field: str, integer: bool = False) -> float | int | None:
    if value in (None, ''):
        return None
    try:
        result = int(value) if integer else float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise MigrationError(f'{field} 不是有效数字: {value}') from exc
    if not math.isfinite(result):
        raise MigrationError(f'{field} 不能是 NaN/Infinity')
    if integer and not (-2_147_483_648 <= result <= 2_147_483_647):
        raise MigrationError(f'{field} 超出 PostgreSQL INTEGER 范围')
    return result


def _record_time(record: dict) -> float:
    value = record.get('updatedAt') or record.get('updated_at') or record.get('createdAt') or record.get('created_at')
    if not value:
        return 0
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return 0


def _merge_records(snapshot: dict, exclude_demo: bool) -> tuple[dict[str, dict], list[dict], set[str]]:
    local = _jsonish(snapshot.get('localStorage', {}).get('footprint_data')) or []
    indexed = snapshot.get('indexedDB', {}).get('records') or []
    if not isinstance(local, list) or not isinstance(indexed, list):
        raise MigrationError('footprint_data 与 IndexedDB records 必须是数组')

    records: dict[str, dict] = {}
    conflicts: list[dict] = []
    conflict_ids: set[str] = set()
    for source, rows in (('localStorage', local), ('indexedDB', indexed)):
        for row in rows:
            if not isinstance(row, dict) or not row.get('id'):
                raise MigrationError(f'{source} 存在缺少 id 的记录')
            record_id = str(row['id'])
            incoming = copy.deepcopy(row)
            if record_id not in records:
                records[record_id] = incoming
                continue
            existing = records[record_id]
            if _canonical(existing) == _canonical(incoming):
                continue
            old_rev = _number(existing.get('revision') or 1, 'revision', integer=True)
            new_rev = _number(incoming.get('revision') or 1, 'revision', integer=True)
            old_time = _record_time(existing)
            new_time = _record_time(incoming)
            if new_rev > old_rev or (new_rev == old_rev and new_time > old_time):
                records[record_id] = incoming
            elif old_rev == new_rev and old_time == new_time:
                conflicts.append({'id': record_id, 'sources': ['localStorage/indexedDB'], 'reason': '同 ID 内容不同且无法判断新旧'})
                conflict_ids.add(record_id)

    # 后应用的 outbox 是当前本地状态的一部分，可解决旧副本冲突。
    outbox = []
    local_outbox = _jsonish(snapshot.get('localStorage', {}).get('footprint_outbox')) or []
    indexed_outbox = snapshot.get('indexedDB', {}).get('outbox') or []
    if not isinstance(local_outbox, list) or not isinstance(indexed_outbox, list):
        raise MigrationError('outbox 必须是数组')
    outbox.extend(local_outbox)
    outbox.extend(indexed_outbox)
    outbox.sort(key=lambda item: str(item.get('createdAt') or ''))
    resolved = set()
    for item in outbox:
        if not isinstance(item, dict):
            continue
        action = item.get('action')
        record_id = item.get('recordId') or (item.get('payload') or {}).get('id')
        if action == 'delete' and record_id:
            records.pop(str(record_id), None)
            resolved.add(str(record_id))
        elif action in ('create', 'update') and isinstance(item.get('payload'), dict):
            payload = copy.deepcopy(item['payload'])
            record_id = str(record_id or payload.get('id') or '')
            if not record_id:
                raise MigrationError('outbox  create/update 缺少 recordId')
            payload['id'] = record_id
            records[record_id] = payload
            resolved.add(record_id)

    conflicts = [item for item in conflicts if item['id'] not in resolved]
    conflict_ids = {item['id'] for item in conflicts}
    if exclude_demo:
        records = {
            record_id: record for record_id, record in records.items()
            if not (
                record_id.startswith('demo_')
                or record.get('demo') is True
                or (record.get('metadata') or {}).get('is_demo') is True
            )
        }
    return records, conflicts, conflict_ids


def _prepare_features(local: dict) -> tuple[dict, dict]:
    features = {}
    container = _jsonish(local.get('footprint_features')) or {}
    if not isinstance(container, dict):
        raise MigrationError('footprint_features 必须是对象')
    features.update(copy.deepcopy(container))
    sources = {'footprint_features': copy.deepcopy(container)}
    for key in FEATURE_KEYS:
        for alias in (key, f'footprint_{key}'):
            if alias in local:
                features[key] = copy.deepcopy(_jsonish(local[alias]))
                sources[alias] = copy.deepcopy(_jsonish(local[alias]))
    return features, sources


def _validate_image(data: bytes) -> None:
    Image.MAX_IMAGE_PIXELS = 80_000_000
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if width * height > 80_000_000:
                raise MigrationError(f'图片超过 80MP: {width}x{height}')
            image.verify()
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(f'图片内容无效: {exc}') from exc


def _decode_data_url(url: str) -> tuple[bytes, str]:
    try:
        header, payload = url.split(',', 1)
        mime = header[5:].split(';', 1)[0].lower()
        extension = MIME_EXTENSIONS.get(mime)
        if not extension:
            raise MigrationError(f'不支持的图片 MIME: {mime}')
        if ';base64' in header.lower():
            data = base64.b64decode(re.sub(r'\s+', '', payload), validate=True)
        else:
            data = urllib.parse.unquote_to_bytes(payload)
    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(f'图片 data URL 解码失败: {exc}') from exc
    _validate_image(data)
    return data, extension


def _prepare_media(records: dict[str, dict], uploads_dir: Path, source_uploads: Path | None) -> tuple[dict[str, bytes], set[str], list[str]]:
    media: dict[str, bytes] = {}
    existing_media: set[str] = set()
    unresolved: list[str] = []

    def add_bytes(data: bytes, extension: str) -> str:
        digest = hashlib.sha256(data).hexdigest()
        filename = f'{digest}.{extension}'
        previous = media.get(filename)
        if previous is not None and previous != data:
            raise MigrationError('SHA-256 文件名碰撞')
        media[filename] = data
        return filename

    for record_id, record in records.items():
        original_images = record.get('images') or []
        if not isinstance(original_images, list):
            raise MigrationError(f'记录 {record_id} 的 images 不是数组')
        rewritten = []
        mapping = {}
        for original in original_images:
            if not isinstance(original, str) or not original:
                unresolved.append(f'{record_id}: 空图片地址')
                continue
            new_url = original
            if original.startswith('data:image/'):
                try:
                    data, extension = _decode_data_url(original)
                    new_url = f'/uploads/{add_bytes(data, extension)}'
                except MigrationError as exc:
                    unresolved.append(f'{record_id}: {exc}')
                    continue
            elif original.startswith('/uploads/'):
                filename = os.path.basename(urllib.parse.unquote(original.split('?', 1)[0]))
                if not filename:
                    unresolved.append(f'{record_id}: 无效 uploads 地址')
                    continue
                target = uploads_dir / filename
                source = source_uploads / filename if source_uploads else None
                if target.is_file():
                    existing_media.add(filename)
                    new_url = f'/uploads/{filename}'
                elif source and source.is_file():
                    try:
                        data = source.read_bytes()
                        _validate_image(data)
                        extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'jpg'
                        new_url = f'/uploads/{add_bytes(data, extension)}'
                    except (OSError, MigrationError) as exc:
                        unresolved.append(f'{record_id}: 无法读取图片 {filename}: {exc}')
                        continue
                else:
                    unresolved.append(f'{record_id}: 找不到图片文件 {filename}')
                    continue
            elif original.startswith('blob:'):
                unresolved.append(f'{record_id}: 失效的 blob URL')
                continue
            elif not re.match(r'^https?://', original, re.I):
                unresolved.append(f'{record_id}: 不支持的图片地址 {original[:100]}')
                continue
            rewritten.append(new_url)
            mapping[original] = new_url
        record['images'] = rewritten

        metadata = record.get('metadata')
        if isinstance(metadata, dict) and isinstance(metadata.get('images'), list):
            for index, descriptor in enumerate(metadata['images']):
                if not isinstance(descriptor, dict):
                    continue
                matched = False
                for field in ('url', 'src', 'dataUrl'):
                    if descriptor.get(field) in mapping:
                        descriptor[field] = mapping[descriptor[field]]
                        matched = True
                if not matched and index < len(rewritten):
                    descriptor['url'] = rewritten[index]
    return media, existing_media, unresolved


def prepare_snapshot(snapshot: dict, uploads_dir: Path, source_uploads: Path | None = None,
                     exclude_demo: bool = False) -> dict:
    if snapshot.get('format') != FORMAT or snapshot.get('version') != 1:
        raise MigrationError('不是受支持的食光机浏览器快照（version 1）')
    exported_at = _timestamp(snapshot.get('exportedAt'))
    local = snapshot.get('localStorage') or {}
    records, conflicts, _ = _merge_records(snapshot, exclude_demo)
    media, existing_media, unresolved = _prepare_media(records, uploads_dir, source_uploads)

    normalized_records = []
    for record in records.values():
        metadata = record.get('metadata') or {}
        tags = record.get('tags') or []
        if not isinstance(metadata, dict) or not isinstance(tags, list):
            raise MigrationError(f"记录 {record['id']} 的 metadata/tags 类型无效")
        normalized_records.append({
            'id': str(record['id']),
            'mode': record.get('mode') or 'travel',
            'title': record.get('title') or '',
            'description': record.get('description') or '',
            'location': record.get('location'),
            'latitude': _number(record.get('latitude'), 'latitude'),
            'longitude': _number(record.get('longitude'), 'longitude'),
            'date': _date(record.get('date')),
            'rating': _number(record.get('rating'), 'rating', integer=True),
            'price': _number(record.get('price'), 'price'),
            'tags': tags,
            'metadata': metadata,
            'images': record.get('images') or [],
            'revision': _number(record.get('revision') or 1, 'revision', integer=True),
            'created_at': _timestamp(record.get('createdAt') or record.get('created_at'), exported_at),
            'updated_at': _timestamp(record.get('updatedAt') or record.get('updated_at'), exported_at)
                if (record.get('updatedAt') or record.get('updated_at')) else None,
        })
    if any(not record['title'] for record in normalized_records):
        raise MigrationError('存在缺少 title 的记录')
    if len({record['id'] for record in normalized_records}) != len(normalized_records):
        raise MigrationError('记录 ID 重复')

    raw_expenses = _jsonish(local.get('footprint_expenses')) or []
    if not isinstance(raw_expenses, list):
        raise MigrationError('footprint_expenses 必须是数组')
    expenses = []
    warnings = []
    record_ids = {record['id'] for record in normalized_records}
    for index, raw in enumerate(raw_expenses):
        if not isinstance(raw, dict):
            raise MigrationError('费用项必须是对象')
        item = copy.deepcopy(raw)
        generated = f"exp_mig_{hashlib.sha256((_canonical(item) + str(index)).encode()).hexdigest()[:24]}"
        item['id'] = str(item.get('id') or generated)
        item['record_id'] = item.get('record_id') or item.get('recordId')
        if item['record_id'] and item['record_id'] not in record_ids:
            warnings.append(f"费用 {item['id']} 的原记录不存在，record_id 已置空（原始内容保留在审计特性）")
            item['record_id'] = None
        item['amount'] = _number(item.get('amount'), 'expense.amount')
        if item['amount'] is None:
            raise MigrationError(f"费用 {item['id']} 缺少 amount")
        item['mode'] = item.get('mode') or 'travel'
        item['category'] = item.get('category') or '其他'
        item['currency'] = item.get('currency') or 'CNY'
        item['description'] = item.get('description') or item.get('desc') or ''
        item['date'] = _date(item.get('date'))
        item['created_at'] = _timestamp(item.get('created_at') or item.get('createdAt'), exported_at)
        expenses.append(item)
    if len({item['id'] for item in expenses}) != len(expenses):
        raise MigrationError('费用 ID 重复')

    features, feature_sources = _prepare_features(local)
    preferences = {key: copy.deepcopy(_jsonish(value)) for key, value in local.items() if key in PREFERENCE_KEYS}
    snapshot_hash = hashlib.sha256(_canonical(snapshot).encode('utf-8')).hexdigest()
    features['browser_preferences'] = preferences
    features['browser_migration_audit'] = {
        'snapshotHash': snapshot_hash,
        'exportedAt': snapshot.get('exportedAt'),
        'sourceOrigin': snapshot.get('sourceOrigin'),
        'sourceStats': snapshot.get('stats') or {},
        'sourceAudit': snapshot.get('audit') or {},
        'featureSources': feature_sources,
        'rawExpenses': raw_expenses,
        'localOutbox': _jsonish(local.get('footprint_outbox')) or [],
        'indexedOutbox': snapshot.get('indexedDB', {}).get('outbox') or [],
        'indexedMeta': snapshot.get('indexedDB', {}).get('meta') or [],
    }
    return {
        'snapshotHash': snapshot_hash,
        'exportedAt': exported_at,
        'records': normalized_records,
        'expenses': expenses,
        'features': features,
        'media': media,
        'existingMedia': existing_media,
        'conflicts': conflicts,
        'unresolved': unresolved,
        'warnings': warnings,
    }


def _summary(prepared: dict) -> dict:
    return {
        'snapshotHash': prepared['snapshotHash'],
        'records': len(prepared['records']),
        'expenses': len(prepared['expenses']),
        'features': len(prepared['features']),
        'newMediaFiles': len(prepared['media']),
        'existingMediaFiles': len(prepared['existingMedia']),
        'conflicts': prepared['conflicts'],
        'unresolved': prepared['unresolved'],
        'warnings': prepared['warnings'],
    }


def _connect(config: dict):
    import psycopg2
    from psycopg2.extras import RealDictCursor
    return psycopg2.connect(
        host=config['host'], port=config['port'], database=config['name'],
        user=config['user'], password=config.get('password') or '',
        connect_timeout=int(config.get('connect_timeout', 10)),
        sslmode=config.get('sslmode') or 'prefer', cursor_factory=RealDictCursor,
    )


def _target_state(cursor, prepared: dict, owner: str) -> dict:
    cursor.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = current_schema()
    """)
    tables = {row['table_name'] for row in cursor.fetchall()}
    missing = ({'users'} | set(BUSINESS_TABLES)) - tables
    if missing:
        raise MigrationError(f"目标数据库尚未完整初始化，缺少表: {', '.join(sorted(missing))}")
    cursor.execute('SELECT id, username, is_admin FROM users WHERE username = %s', (owner,))
    user = cursor.fetchone()
    if not user:
        raise MigrationError(f'目标账号不存在: {owner}。请先在目标 PostgreSQL 应用中注册该账号。')
    counts = {}
    for table in BUSINESS_TABLES:
        cursor.execute(f'SELECT COUNT(*) AS count FROM {table}')
        counts[table] = cursor.fetchone()['count']
    state = {'ownerId': user['id'], 'targetCounts': counts}
    if not any(counts.values()):
        state['status'] = 'ready'
        return state

    cursor.execute(
        "SELECT data_json FROM user_features WHERE owner_id = %s AND feature_key = 'browser_migration_audit'",
        (user['id'],),
    )
    row = cursor.fetchone()
    stored_hash = (row['data_json'] or {}).get('snapshotHash') if row else None
    expected = {
        'records': len(prepared['records']),
        'expenses': len(prepared['expenses']),
        'user_features': len(prepared['features']),
        'media_assets': len(prepared['media']) + len(prepared['existingMedia']),
        'couple_invites': 0,
        'couple_spaces': 0,
        'share_links': 0,
    }
    if stored_hash == prepared['snapshotHash'] and counts == expected:
        state['status'] = 'already_migrated'
        return state
    state['status'] = 'blocked'
    state['reason'] = '目标 PostgreSQL 已有业务数据，且不是同一快照的完整迁移结果'
    return state


def _read_target_state(config: dict, prepared: dict, owner: str) -> dict:
    with closing(_connect(config)) as conn:
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as cursor:
            return _target_state(cursor, prepared, owner)


def _write_media(media: dict[str, bytes], uploads_dir: Path) -> list[Path]:
    created = []
    uploads_dir.mkdir(parents=True, exist_ok=True)
    for filename, data in media.items():
        target = uploads_dir / filename
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != filename.split('.', 1)[0]:
                raise MigrationError(f'目标图片已存在但内容不同: {filename}')
            continue
        temporary = uploads_dir / f'.{filename}.{uuid.uuid4().hex}.tmp'
        try:
            with open(temporary, 'xb') as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            created.append(target)
        finally:
            if temporary.exists():
                temporary.unlink()
    return created


def _insert_rows(cursor, prepared: dict, owner_id: str) -> None:
    from psycopg2.extras import execute_batch, Json

    record_args = [(
        row['id'], row['mode'], row['title'], row['description'], row['location'],
        row['latitude'], row['longitude'], row['date'], row['rating'], row['price'],
        Json(row['tags']), Json(row['metadata']), Json(row['images']), owner_id,
        row['revision'], row['created_at'], row['updated_at'],
    ) for row in prepared['records']]
    execute_batch(cursor, """
        INSERT INTO records (
            id, mode, title, description, location, latitude, longitude, date,
            rating, price, tags, metadata, images, owner_id, revision, created_at, updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, record_args)

    expense_args = [(
        row['id'], row['record_id'], row['mode'], row['category'], row['amount'],
        row['currency'], row['description'], row['date'], owner_id, row['created_at'],
    ) for row in prepared['expenses']]
    execute_batch(cursor, """
        INSERT INTO expenses (
            id, record_id, mode, category, amount, currency, description, date, owner_id, created_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, expense_args)

    feature_args = [(
        f'{owner_id}_{key}', owner_id, key, Json(data), prepared['exportedAt'],
    ) for key, data in prepared['features'].items()]
    execute_batch(cursor, """
        INSERT INTO user_features (id, owner_id, feature_key, data_json, updated_at)
        VALUES (%s,%s,%s,%s,%s)
    """, feature_args)

    filenames = set(prepared['media']) | set(prepared['existingMedia'])
    execute_batch(cursor, """
        INSERT INTO media_assets (filename, owner_id, created_at) VALUES (%s,%s,%s)
    """, [(filename, owner_id, prepared['exportedAt']) for filename in sorted(filenames)])


def _verify_transaction(cursor, prepared: dict, owner_id: str) -> None:
    checks = (
        ('records', 'id', {row['id'] for row in prepared['records']}),
        ('expenses', 'id', {row['id'] for row in prepared['expenses']}),
        ('user_features', 'feature_key', set(prepared['features'])),
        ('media_assets', 'filename', set(prepared['media']) | set(prepared['existingMedia'])),
    )
    for table, column, expected in checks:
        cursor.execute(f'SELECT {column} AS key FROM {table} WHERE owner_id = %s', (owner_id,))
        actual = {row['key'] for row in cursor.fetchall()}
        if actual != expected:
            raise MigrationError(f'{table} 提交前核验失败：缺少={sorted(expected - actual)}，多出={sorted(actual - expected)}')
    for row in prepared['records']:
        cursor.execute('SELECT title, revision, tags, metadata, images FROM records WHERE id = %s AND owner_id = %s', (row['id'], owner_id))
        actual = cursor.fetchone()
        if not actual or actual['title'] != row['title'] or actual['revision'] != row['revision'] \
                or actual['tags'] != row['tags'] or actual['metadata'] != row['metadata'] or actual['images'] != row['images']:
            raise MigrationError(f"记录 {row['id']} 内容核验失败")


def migrate_snapshot(snapshot: dict, config: dict, owner: str, uploads_dir: Path,
                     source_uploads: Path | None = None, exclude_demo: bool = False,
                     apply: bool = False) -> dict:
    prepared = prepare_snapshot(snapshot, uploads_dir, source_uploads, exclude_demo)
    result = _summary(prepared)
    result['mode'] = 'apply' if apply else 'dry-run'
    if prepared['conflicts'] or prepared['unresolved']:
        result['status'] = 'blocked'
        result['reason'] = '快照存在记录冲突或无法解析的图片'
        if apply:
            raise MigrationError(result['reason'])
        return result

    state = _read_target_state(config, prepared, owner)
    result.update(state)
    if not apply or state['status'] in ('already_migrated', 'blocked'):
        if apply and state['status'] == 'blocked':
            raise MigrationError(state['reason'])
        return result

    store = PostgresRecordStore(config)
    created_files = []
    try:
        created_files = _write_media(prepared['media'], uploads_dir)
        with store._connection() as cursor:
            cursor.execute('LOCK TABLE records, expenses, user_features, media_assets IN EXCLUSIVE MODE')
            current = _target_state(cursor, prepared, owner)
            if current['status'] != 'ready':
                raise MigrationError('锁定目标后发现已有业务数据，迁移已停止')
            owner_id = current['ownerId']
            _insert_rows(cursor, prepared, owner_id)
            _verify_transaction(cursor, prepared, owner_id)
    except Exception:
        for path in reversed(created_files):
            try:
                path.unlink()
            except OSError:
                pass
        raise

    final_state = _read_target_state(config, prepared, owner)
    if final_state['status'] != 'already_migrated':
        raise MigrationError('提交后的独立核验失败')
    result.update(final_state)
    result['status'] = 'migrated'
    return result


def _args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', required=True, type=Path, help='浏览器导出的 JSON 快照')
    parser.add_argument('--owner', required=True, help='已注册的 PostgreSQL 目标用户名')
    parser.add_argument('--host', default=os.environ.get('DB_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=int(os.environ.get('DB_PORT', '5432')))
    parser.add_argument('--name', default=os.environ.get('DB_NAME', 'foodtime_machine'))
    parser.add_argument('--user', default=os.environ.get('DB_USER', 'postgres'))
    parser.add_argument('--uploads-dir', type=Path, default=PROJECT_ROOT / 'backend' / 'uploads')
    parser.add_argument('--source-uploads', type=Path, help='旧 /uploads 文件所在目录（如有）')
    parser.add_argument('--exclude-demo', action='store_true', help='显式排除演示记录')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='只预检（默认）')
    mode.add_argument('--apply', action='store_true', help='实际写入照片和 PostgreSQL')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = _args(argv)
    config = {
        'type': 'postgres', 'host': args.host, 'port': args.port, 'name': args.name,
        'user': args.user, 'password': os.environ.get('DB_PASSWORD') or os.environ.get('PGPASSWORD') or '',
        'connect_timeout': int(os.environ.get('DB_CONNECT_TIMEOUT', '10')),
        'sslmode': os.environ.get('DB_SSLMODE', 'prefer'),
    }
    try:
        with open(args.snapshot, 'r', encoding='utf-8') as handle:
            snapshot = json.load(handle)
        result = migrate_snapshot(
            snapshot, config, args.owner, args.uploads_dir.resolve(),
            args.source_uploads.resolve() if args.source_uploads else None,
            args.exclude_demo, apply=args.apply,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get('status') == 'blocked' else 0
    except (MigrationError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({'status': 'error', 'error': str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except Exception as exc:
        print(json.dumps({
            'status': 'error', 'error': f'{type(exc).__name__}: {exc}',
            'hint': '请检查 PostgreSQL 连接、目标账号和依赖；数据库事务已回滚。',
        }, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
