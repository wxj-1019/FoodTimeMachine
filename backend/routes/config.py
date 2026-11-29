"""
足迹 - 运行时配置 API 蓝图
"""
from flask import Blueprint, request, jsonify, g

from backend.helpers import (
    get_runtime_config, save_runtime_config, redact_config,
    CONFIG_KEYS, USER_CONFIG_KEYS, get_record_store,
)
from backend.auth import login_required

config_bp = Blueprint('config', __name__)


@config_bp.route('/api/config', methods=['GET', 'POST'])
@login_required
def runtime_config():
    """读取或保存设置页同步的运行时配置。"""
    if request.method == 'GET':
        return jsonify(redact_config(get_runtime_config()))

    if not save_runtime_config:
        return jsonify({'error': '配置模块不可用'}), 500

    data = request.get_json(silent=True) or {}
    store = get_record_store()
    user = store.get_user_by_id(g.current_user['user_id']) if hasattr(store, 'get_user_by_id') else None
    is_admin = bool(user and user.get('is_admin'))

    # 普通用户只能写情侣模式等个人偏好；存储/地图/微信/AI 凭据与站点布局仅管理员可改
    allowed_keys = CONFIG_KEYS if is_admin else USER_CONFIG_KEYS
    allowed = {key: value for key, value in data.items() if key in allowed_keys}
    ignored = sorted(key for key in data if key not in allowed_keys)
    config = save_runtime_config(allowed) if allowed else get_runtime_config()
    return jsonify({
        'message': '配置已保存' if allowed else '没有可写入的配置项',
        'config': redact_config(config),
        'ignored': ignored,
        'is_admin': is_admin,
    })
