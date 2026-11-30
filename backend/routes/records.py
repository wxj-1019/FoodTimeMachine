"""
足迹 - 记录 API 蓝图
"""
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

    import os as _os
    max_import = int(_os.environ.get('MAX_IMPORT_RECORDS', '1000') or 1000)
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
        try:
            imported, removed = store.replace_records(normalized, owner_id)
        except RecordConflictError as exc:
            return _record_conflict_response(exc.record)
        # 存储事务已经提交；仅清理本批次真正移除的旧记录资源。
        for existing in removed:
            delete_record_assets(existing)
    else:
        imported = []
        for record in normalized:
            if store.get(record['id'], owner_id):
                result = store.update(record['id'], record, owner_id)
            else:
                result = store.create(record, owner_id)
            if result and result.get('_conflict'):
                return _record_conflict_response(result)
            imported.append(record)

    return jsonify({
        'message': '导入成功',
        'count': len(imported),
        'records': imported
    })


@records_bp.route('/api/records', methods=['DELETE'])
@login_required
def delete_records():
    """清空当前用户的全部记录。"""
    store = get_record_store()
    owner_id = g.current_user['user_id']
    records = store.list(owner_id=owner_id)
    for record in records:
        delete_record_assets(record)
        store.delete(record.get('id'), owner_id)
    return jsonify({'message': '清空成功', 'count': len(records)})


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

    return jsonify(result)


@records_bp.route('/api/records/<record_id>', methods=['DELETE'])
@login_required
def delete_record(record_id):
    """删除记录"""
    store = get_record_store()
    owner_id = g.current_user['user_id']
    record = store.get(record_id, owner_id)
    
    if not record:
        return jsonify({'error': '记录不存在'}), 404
    
    delete_record_assets(record)
    
    store.delete(record_id, owner_id)
    
    return jsonify({'message': '删除成功'})
