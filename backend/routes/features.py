"""
足迹 - 用户扩展功能数据 API 蓝图
支持行程规划、愿望清单、食材库、纪念日、爱情笔记、约会计划、情侣任务等多端云同步。
"""
import json
import os

from flask import Blueprint, request, jsonify, g
from backend.auth import login_required
from backend.helpers import get_record_store

features_bp = Blueprint('features', __name__)

DEFAULT_MAX_FEATURE_BYTES = 1024 * 1024


def _max_feature_bytes() -> int:
    """单次特性数据的序列化字节上限；非法/非正数回退到默认 1MB。"""
    try:
        value = int(os.environ.get('MAX_FEATURE_BYTES', str(DEFAULT_MAX_FEATURE_BYTES)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_FEATURE_BYTES
    return value if value > 0 else DEFAULT_MAX_FEATURE_BYTES

ALLOWED_FEATURES = {
    'travel_plans',
    'wishes',
    'ingredients',
    'anniversaries',
    'love_notes',
    'date_plans',
    'couple_tasks',
    'packing_list',
    'love_capsules',
    'custom_foods',
}


@features_bp.route('/api/features', methods=['GET'])
@login_required
def get_all_features():
    """获取当前用户的所有扩展特性数据"""
    store = get_record_store()
    owner_id = g.current_user['user_id']
    return jsonify({
        'features': store.get_user_features(owner_id),
        'owner_id': owner_id
    })


@features_bp.route('/api/features/<feature_key>', methods=['GET'])
@login_required
def get_single_feature(feature_key: str):
    """获取单个扩展特性的数据"""
    if feature_key not in ALLOWED_FEATURES:
        return jsonify({'error': f'不支持的特性类型: {feature_key}'}), 400

    store = get_record_store()
    user_id = g.current_user['user_id']
    features = store.get_user_features(user_id)
    data = features.get(feature_key, [])
    return jsonify({
        'feature_key': feature_key,
        'data': data,
    })


@features_bp.route('/api/features/<feature_key>', methods=['PUT', 'POST'])
@login_required
def save_feature(feature_key: str):
    """保存/同步单个扩展特性的数据"""
    if feature_key not in ALLOWED_FEATURES:
        return jsonify({'error': f'不支持的特性类型: {feature_key}'}), 400

    body = request.get_json(silent=True)
    if body is None:
        return jsonify({'error': '无效的 JSON 请求体'}), 400

    # 兼容直接传数组或传 {'data': [...]}
    data = body.get('data', body) if isinstance(body, dict) and 'data' in body else body

    max_bytes = _max_feature_bytes()
    serialized_bytes = len(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    if serialized_bytes > max_bytes:
        return jsonify({'error': f'数据过大，单次不能超过 {max_bytes} 字节'}), 413

    store = get_record_store()
    user_id = g.current_user['user_id']
    store.save_user_feature(user_id, feature_key, data)

    return jsonify({
        'success': True,
        'feature_key': feature_key,
        'count': len(data) if isinstance(data, (list, dict)) else 1,
    })


@features_bp.route('/api/features/<feature_key>', methods=['DELETE'])
@login_required
def delete_feature(feature_key: str):
    """删除/清空指定特性的数据"""
    if feature_key not in ALLOWED_FEATURES:
        return jsonify({'error': f'不支持的特性类型: {feature_key}'}), 400

    store = get_record_store()
    user_id = g.current_user['user_id']
    store.delete_user_feature(user_id, feature_key)

    return jsonify({
        'success': True,
        'deleted': feature_key,
    })
