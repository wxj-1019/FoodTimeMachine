"""
足迹 - 记录 API 蓝图
"""
import copy
import os
import re
import uuid
import json
from datetime import datetime
from flask import Blueprint, request, jsonify, g

from backend.auth import login_required
from backend.database import RecordConflictError
from backend.helpers import (
    get_record_store, load_records, normalize_record_payload,
    delete_record_assets, parse_float, parse_int
)

records_bp = Blueprint('records', __name__)

DEFAULT_MAX_IMPORT_RECORDS = 1000


def _max_import_records() -> int:
    """单次导入条数上限；非数字或非正数回退到默认 1000。"""
    try:
        value = int(os.environ.get('MAX_IMPORT_RECORDS', str(DEFAULT_MAX_IMPORT_RECORDS)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_IMPORT_RECORDS
    return value if value > 0 else DEFAULT_MAX_IMPORT_RECORDS


def _record_conflict_response(result):
    """将存储层的 owner/OCC 冲突转换为稳定的 409 响应。"""
    if result.get('_owner_conflict'):
        return jsonify({'error': '记录 ID 已被占用，请更换 ID 后重试', 'code': 409}), 409
    body = {
        'error': '记录版本冲突：该记录已被其他设备修改',
        'code': 409,
        'current_revision': result.get('_current_revision')
    }
    if '_current_record' in result:
        body['current_record'] = result['_current_record']
    return jsonify(body), 409


def _business_payload(record):
    """Retry comparison excludes server versions/timestamps and storage-only fields."""
    excluded = {
        'revision', 'createdAt', 'updatedAt', 'created_at', 'updated_at',
        'owner_id', 'ownerId',
    }
    return {
        key: value for key, value in record.items()
        if key not in excluded and not key.startswith('_')
    }


def _release_record_assets(record, owner_id):
    """记录写入已经提交之后，释放该旧版本记录不再引用的媒体文件。

    SQLite / PostgreSQL 返回的行不含 owner_id，这里补上当前属主，供注销媒体配额登记使用。
    """
    if not isinstance(record, dict):
        return
    snapshot = dict(record)
    snapshot.setdefault('owner_id', owner_id)
    delete_record_assets(snapshot)


def _import_conflict(record_id, result):
    """批量导入中的单条冲突；跨属主 ID 冲突按存储层约定不携带任何已存储数据。"""
    conflict = {'id': record_id, 'current_revision': result.get('_current_revision')}
    if '_current_record' in result:
        conflict['current_record'] = result['_current_record']
    return conflict


@records_bp.route('/api/records', methods=['GET'])
@login_required
def get_records():
    """获取记录列表（支持分页和按模式过滤）"""
    mode = request.args.get('mode')
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    keyword = request.args.get('keyword', '').strip()
    year = request.args.get('year', type=int)

    store = get_record_store()
    owner_id = g.current_user['user_id']
    if 'page' in request.args or 'per_page' in request.args:
        return jsonify(store.list_paginated(
            owner_id=owner_id, mode=mode, keyword=keyword, year=year,
            page=page, per_page=per_page,
        ))

    records = store.list(owner_id=owner_id)

    if mode:
        records = [r for r in records if r.get('mode') == mode]
    if keyword:
        records = [r for r in records if keyword.lower() in (r.get('title', '') + r.get('description', '') + r.get('location', '')).lower()]
    if year:
        records = [r for r in records if r.get('date', '').startswith(str(year))]

    # 向后兼容：不传分页参数时返回全部记录列表
    return jsonify(records)


@records_bp.route('/api/records/<record_id>', methods=['GET'])
@login_required
def get_record(record_id):
    """获取单条记录"""
    record = get_record_store().get(record_id, g.current_user['user_id'])
    
    if not record:
        return jsonify({'error': '记录不存在'}), 404
    
    return jsonify(record)


@records_bp.route('/api/records', methods=['POST'])
@login_required
def create_record():
    """创建记录（支持客户端分配稳定 ID 并提供幂等重试保护）"""
    data = request.get_json()

    if not isinstance(data, dict) or not data:
        return jsonify({'error': '无效的数据'}), 400
    
    required_fields = ['mode', 'title']
    for field in required_fields:
        if field not in data:
            return jsonify({'error': f'缺少字段: {field}'}), 400

    client_id = data.get('id')
    if client_id and isinstance(client_id, str) and 8 <= len(client_id) <= 64 and re.match(r'^[a-zA-Z0-9_-]+$', client_id):
        record_id = client_id
    else:
        record_id = uuid.uuid4().hex

    record = normalize_record_payload(data, record_id)
    store = get_record_store()
    owner_id = g.current_user['user_id']
    
    # POST 始终直接创建；存储层原子地区分新插入、同属主重试和跨属主 ID 冲突。
    result = store.create(record, owner_id)
    if result and result.get('_already_exists'):
        current = result['_current_record']
        if _business_payload(record) == _business_payload(current):
            return jsonify(current), 200
        return _record_conflict_response({
            '_current_revision': current.get('revision') or 1,
            '_current_record': current,
        })
    if result and result.get('_conflict'):
        return _record_conflict_response(result)
    return jsonify(result), 201


@records_bp.route('/api/records/import', methods=['POST'])
@login_required
def import_records():
    """批量导入记录，可选择替换现有数据。"""
    data = request.get_json()
    if isinstance(data, list):
        incoming = data
        replace = False
    elif isinstance(data, dict):
        incoming = data.get('records')
        replace = bool(data.get('replace', False))
    else:
        incoming = None
        replace = False
    if not isinstance(incoming, list):
        return jsonify({'error': '导入数据必须是记录数组'}), 400

    max_import = _max_import_records()
    if len(incoming) > max_import:
        return jsonify({'error': f'单次导入最多 {max_import} 条记录，请分批导入'}), 400

    store = get_record_store()
    owner_id = g.current_user['user_id']

    # 先完成全部校验与规范化，再动旧数据：避免“删完旧数据才发现某条记录无效”
    normalized = []
    for item in incoming:
        if not isinstance(item, dict):
            return jsonify({'error': '导入数据包含无效记录（必须是对象）'}), 400
        title = item.get('title')
        if not isinstance(title, str) or not title.strip():
            return jsonify({'error': '导入数据包含无效记录（title 必须是非空字符串）'}), 400
        normalized.append(normalize_record_payload(item))

    if replace:
        normalized_ids = [record['id'] for record in normalized]
        if len(normalized_ids) != len(set(normalized_ids)):
            return jsonify({'error': '导入数据包含重复的记录 ID'}), 400
        # 事务提交前记下全部旧记录：提交后才能安全释放它们（含保留记录）丢弃的图片。
        old_records = store.list(owner_id=owner_id)
        old_ids = {record.get('id') for record in old_records}
        try:
            imported, _removed = store.replace_records(normalized, owner_id)
        except RecordConflictError as exc:
            return _record_conflict_response(exc.record)
        # 存储事务已经提交；仍被新数据引用的文件由引用检查保留，冲突时不会走到这里。
        for existing in old_records:
            _release_record_assets(existing, owner_id)
        created = [row for row in imported if row.get('id') not in old_ids]
        updated = [row for row in imported if row.get('id') in old_ids]
        skipped, conflicts = [], []
    else:
        # 合并导入逐条独立提交：冲突只如实上报，不中断也不回滚整批。
        created, updated, imported, skipped, conflicts, superseded = [], [], [], [], [], []
        for record in normalized:
            existing = store.get(record['id'], owner_id)
            result = store.update(record['id'], record, owner_id) if existing else None
            updated_in_place = result is not None
            if result is None:
                # 记录不存在，或在读取与更新之间被并发删除：按新记录创建。
                result = store.create(record, owner_id)

            if result.get('_conflict'):
                conflicts.append(_import_conflict(record['id'], result))
                continue
            if result.get('_already_exists'):
                # 并发请求抢先写入了同一 ID：跳过且不覆盖，回显当前实际存储的行。
                skipped.append({'id': record['id'], 'reason': 'already_exists'})
                imported.append(result['_current_record'])
                continue

            if updated_in_place:
                updated.append(result)
                superseded.append(existing)
            else:
                created.append(result)
            imported.append(result)
        # 整批写入完成后才清理旧版本图片：同批靠后的新记录可能接管这些文件。
        for existing in superseded:
            _release_record_assets(existing, owner_id)

    return jsonify({
        'message': '导入成功',
        'count': len(created) + len(updated),
        'records': imported,
        'created': len(created),
        'updated': len(updated),
        'skipped': skipped,
        'conflicts': conflicts
    })


@records_bp.route('/api/records', methods=['DELETE'])
@login_required
def delete_records():
    """清空当前用户的全部记录。"""
    store = get_record_store()
    owner_id = g.current_user['user_id']
    # 单个原子事务删除全部记录；提交后再释放这些记录独占的媒体文件。
    _, removed = store.replace_records([], owner_id)
    for record in removed:
        _release_record_assets(record, owner_id)
    return jsonify({'message': '清空成功', 'count': len(removed)})


@records_bp.route('/api/records/<record_id>', methods=['PUT'])
@login_required
def update_record(record_id):
    """更新已有记录；带版本时要求精确匹配，无版本时保留旧客户端的 LWW 语义。"""
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify({'error': '无效的数据'}), 400
    if 'revision' in data:
        revision = data['revision']
        if type(revision) is not int or revision < 1:
            return jsonify({'error': 'revision 必须是正整数', 'code': 400}), 400

    store = get_record_store()
    owner_id = g.current_user['user_id']
    record = store.get(record_id, owner_id)

    if not record:
        return jsonify({'error': '记录不存在'}), 404

    # 合并前留存旧版本：更新提交后用它释放不再被引用的图片。
    previous_record = copy.deepcopy(record)

    # 更新字段；路径 ID 永远覆盖请求体中的 ID。
    record['id'] = record_id
    for key in ['mode', 'title', 'description', 'location', 'latitude', 'longitude', 'date', 'images', 'rating', 'price', 'tags', 'metadata']:
        if key in data:
            if key in ('latitude', 'longitude', 'price'):
                record[key] = parse_float(data.get(key))
            elif key == 'rating':
                record[key] = parse_int(data.get(key))
            else:
                record[key] = data[key]

    if 'revision' in data:
        record['revision'] = data['revision']
    else:
        record.pop('revision', None)

    record['updatedAt'] = datetime.now().isoformat()
    result = store.update(record_id, record, owner_id)
    if result is None:
        return jsonify({'error': '记录不存在'}), 404
    if result.get('_conflict'):
        return _record_conflict_response(result)

    _release_record_assets(previous_record, owner_id)

    return jsonify(result)


@records_bp.route('/api/records/<record_id>', methods=['DELETE'])
@login_required
def delete_record(record_id):
    """删除记录"""
    store = get_record_store()
    owner_id = g.current_user['user_id']

    # 先提交记录删除；删除失败时文件原样保留，成功后才释放独占的媒体文件。
    deleted_record = store.delete(record_id, owner_id)
    if deleted_record is None:
        return jsonify({'error': '记录不存在'}), 404

    _release_record_assets(deleted_record, owner_id)

    return jsonify({'message': '删除成功'})
