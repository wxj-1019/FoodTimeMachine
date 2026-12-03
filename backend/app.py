"""
足迹 - 记录你的美好生活
后端API服务（精简入口，路由已拆分为蓝图）
"""

import io
import logging
import os
import re
import uuid

# 在所有依赖环境变量的子模块加载前加载 .env
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from flask import Flask, request, jsonify, send_file, send_from_directory, g
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.exceptions import HTTPException

try:
    from limits.storage import storage_from_string
except Exception:  # pragma: no cover - limits 随 flask-limiter 安装
    storage_from_string = None

from backend.auth import get_current_user
from backend.helpers import (
    FRONTEND_DIR, UPLOAD_FOLDER, METADATA_FILE,
    get_record_store, get_map_provider, map_key_configured, get_storage_provider,
    prune_couple_config
)
from backend.database import create_record_store
from backend.routes import register_blueprints


logger = logging.getLogger(__name__)

REQUEST_ID_PATTERN = re.compile(r'^[A-Za-z0-9._-]{8,64}$')


def _resolve_rate_limit_storage(uri: str) -> str:
    """校验限流存储：不可用时回退到 memory://，避免错误配置导致应用无法启动。"""
    configured = (uri or '').strip() or 'memory://'
    if configured == 'memory://':
        return configured
    try:
        if storage_from_string is None:
            raise RuntimeError('limits 未安装存储后端')
        storage = storage_from_string(configured)
        if storage.check():
            return configured
        logger.warning('限流存储 %s 检查未通过，已回退到 memory://', configured)
    except Exception as exc:
        logger.warning('限流存储 %s 不可用（%s），已回退到 memory://', configured, exc)
    return 'memory://'


def _registration_enabled() -> bool:
    return os.environ.get('ALLOW_REGISTRATION', 'true').lower() in ('true', '1', 'yes')



def _cors_origins():
    """CORS 允许来源：默认仅本地开发地址；生产环境用 CORS_ORIGINS 环境变量（逗号分隔）显式指定。"""
    configured = os.environ.get('CORS_ORIGINS', '').strip()
    if configured:
        return [origin.strip() for origin in configured.split(',') if origin.strip()]
    return [
        'http://localhost:5000',
        'http://127.0.0.1:5000',
        'http://localhost:3000',
        'http://127.0.0.1:3000',
    ]


def create_app():
    """应用工厂函数"""
    app = Flask(__name__)
    CORS(app, resources={r"/api/*": {"origins": _cors_origins()}})

    # 上传大小限制（默认 50MB，可用 MEDIA_MAX_MB 环境变量调整）
    max_mb = int(os.environ.get('MEDIA_MAX_MB', '50'))
    app.config['MAX_CONTENT_LENGTH'] = max_mb * 1024 * 1024

    @app.errorhandler(413)
    def too_large(error):
        return jsonify({'error': f'文件过大，单次上传不能超过 {max_mb}MB'}), 413

    # 反向代理适配（当运行在 Nginx 等可信反向代理后时由环境变量 BEHIND_PROXY 启用）
    if os.environ.get('BEHIND_PROXY', 'false').lower() in ('true', '1', 'yes'):
        try:
            from werkzeug.middleware.proxy_fix import ProxyFix
            app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
        except Exception:
            pass

    # 速率限制（默认内存存储，支持通过 RATELIMIT_STORAGE_URI 扩展为 Redis）
    configured_storage = os.environ.get('RATELIMIT_STORAGE_URI', 'memory://')
    storage_uri = _resolve_rate_limit_storage(configured_storage)
    limiter = Limiter(
        app=app,
        key_func=get_remote_address,
        default_limits=["200 per minute"],
        storage_uri=storage_uri,
    )

    if os.environ.get('FLASK_ENV', '').lower() == 'production' and _registration_enabled():
        app.logger.warning(
            '生产环境仍开放公开注册：建号完成后建议设置 ALLOW_REGISTRATION=false 防止陌生人注册'
        )

    # 请求 ID：接受网关传入的合法值（8-64 位），否则生成新的；响应原样回显。
    @app.before_request
    def attach_request_id():
        incoming = request.headers.get('X-Request-ID', '').strip()
        g.request_id = incoming if REQUEST_ID_PATTERN.fullmatch(incoming) else uuid.uuid4().hex
        return None

    @app.after_request
    def echo_request_id(response):
        request_id = getattr(g, 'request_id', None)
        if request_id:
            response.headers['X-Request-ID'] = request_id
        return response

    @app.errorhandler(Exception)
    def handle_unexpected_error(error):
        """未处理异常：HTTPException 保持原样；其余记录 request_id 并返回 500。"""
        if isinstance(error, HTTPException):
            return error
        request_id = getattr(g, 'request_id', None) or uuid.uuid4().hex
        app.logger.exception('未处理异常 request_id=%s: %s', request_id, error)
        if app.config.get('TESTING'):
            raise error
        if request.path.startswith('/api/'):
            return jsonify({'error': '服务器内部错误', 'code': 500, 'request_id': request_id}), 500
        return '服务器内部错误', 500


    # 现代基础安全响应头
    @app.after_request
    def add_security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        return response

    # 数据库连接清理：只关闭本请求实际创建的 store，不在 teardown 新建连接。
    @app.teardown_appcontext
    def close_db_connection(exception):
        store = g.pop('_record_store', None)
        if store is not None and hasattr(store, 'close'):
            store.close()

    # 已下线的情侣空间功能：清理遗留配置（一次性）
    try:
        prune_couple_config()
    except Exception:
        pass

    # 首个请求执行一次维护：把旧版本遗留的无主数据归属给最早的管理员
    _ownerless_claimed = False

    @app.before_request
    def claim_ownerless_on_startup():
        nonlocal _ownerless_claimed
        if _ownerless_claimed:
            return None
        _ownerless_claimed = True
        try:
            store = get_record_store()
            users = store.list_users() if hasattr(store, 'list_users') else []
            admins = [user for user in users if user.get('is_admin')]
            if admins and hasattr(store, 'claim_orphan_data'):
                claimed = store.claim_orphan_data(admins[0]['id'])
                if claimed:
                    app.logger.info('已将 %s 条无主数据归属给管理员 %s', claimed, admins[0].get('username'))
        except Exception as exc:
            app.logger.warning('无主数据归属检查失败: %s', exc)
        return None

    # 注册路由蓝图
    register_blueprints(app)

    # 速率限制装饰器（蓝图注册后应用）
    _apply_rate_limits(app, limiter)

    # 页面路由（不在蓝图中，直接在 app 上）
    @app.route('/')
    @limiter.exempt
    def index():
        return send_from_directory(FRONTEND_DIR, 'index.html')

    @app.route('/<path:filename>')
    @limiter.exempt
    def serve_static(filename):
        return send_from_directory(FRONTEND_DIR, filename)

    @app.route('/uploads/<path:filename>')
    def serve_upload(filename):
        """提供上传的图片。需携带有效 JWT（Authorization Header 或 ?token= 查询参数，
        后者仅允许受限短期的 media scope Token）。"""
        user = get_current_user(allow_query_token=True)
        if not user:
            return jsonify({'error': '未认证，请先登录', 'code': 401}), 401

        # Owner 级授权检查：确保访问者对该媒体文件具有直接所属或情侣空间权限
        clean_name = os.path.basename(filename)
        store = get_record_store()
        user_id = user.get('user_id')
        if hasattr(store, 'check_media_access') and user_id:
            if not store.check_media_access(clean_name, user_id):
                return jsonify({'error': '无权访问该媒体资源', 'code': 403}), 403

        import backend.helpers as helpers
        variant = request.args.get('variant')
        if variant not in (None, 'full', 'thumb'):
            return jsonify({'error': '无效的图片变体'}), 400
        if variant == 'thumb':
            try:
                thumbnail = helpers.get_or_create_thumbnail(filename)
            except (OSError, ValueError):
                return jsonify({'error': '无法生成图片缩略图'}), 422
            if not thumbnail:
                return jsonify({'error': '图片不存在'}), 404
            try:
                # 小体积派生图先读入内存，避免 Windows 上旧响应占句柄而阻塞原子刷新。
                with open(thumbnail, 'rb') as cached:
                    thumbnail_data = cached.read()
            except OSError:
                return jsonify({'error': '图片不存在'}), 404
            return send_file(io.BytesIO(thumbnail_data), mimetype='image/webp')
        return send_from_directory(helpers.UPLOAD_FOLDER, filename)

    return app


def _apply_rate_limits(app, limiter):
    """为关键端点应用速率限制"""
    limits = {
        'auth.register': "5 per minute",
        'auth.login': "10 per minute",
        'auth.change_password': "5 per minute",
        'auth.logout_all_devices': "3 per minute",
        'upload.upload_image': "20 per minute",
        'upload.upload_batch': "20 per minute",
        'upload.validate_image_url': "30 per minute",
        'misc.upload_batch_photos': "20 per minute",
        'geocode.nearby_restaurants': "30 per minute",
        'share.create_share_link': "10 per minute",
        'share.get_share_data': "60 per minute",
        'share.share_media': "120 per minute",
    }
    for endpoint, limit in limits.items():
        if endpoint in app.view_functions:
            app.view_functions[endpoint] = limiter.limit(limit)(app.view_functions[endpoint])


# 创建应用实例（供外部导入和测试）
app = create_app()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    # 仅当显式设置 FLASK_ENV=development 时开启调试模式（默认安全）
    debug = os.environ.get('FLASK_ENV') == 'development'
    DB_TYPE = os.environ.get('DB_TYPE', 'sqlite')
    print("=" * 50)
    print("Footprint - 记录你的美好生活")
    print("=" * 50)
    print(f"访问 http://localhost:{port} 打开应用")
    print(f"地图服务: {get_map_provider()} ({'已配置' if map_key_configured() else '未配置'})")
    print(f"存储服务: {get_storage_provider()}")
    print(f"数据库: {DB_TYPE}")
    print(f"调试模式: {'开' if debug else '关'}")
    print("=" * 50)
    host = os.environ.get('HOST', '127.0.0.1')
    app.run(host=host, debug=debug, port=port, use_reloader=False)
