"""
足迹 - 共享辅助函数与常量
从 backend/app.py 提取，供各路由蓝图共用。
"""

import atexit
import logging
import os
import re
import tempfile
import threading
import uuid
import ipaddress
import urllib.parse
from collections import OrderedDict
from datetime import datetime
import shutil

from flask import g, has_request_context
from PIL import Image, ImageOps
from werkzeug.utils import secure_filename

from backend.exif_extractor import extract_gps_from_image, get_image_info, extract_datetime_from_image
from backend.database import (create_storage, create_record_store, get_storage_config, load_runtime_config,
                               save_runtime_config, remove_runtime_config_keys)

logger = logging.getLogger(__name__)

# HEIC / HEIF 动态解码支持（如运行环境中已安装 pillow-heif 则自动注册）
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

# ────────────────── 常量 ──────────────────

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
FRONTEND_DIR = os.path.join(PROJECT_ROOT, 'frontend')
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'uploads')
THUMBNAIL_DIRNAME = '.thumbnails'
THUMBNAIL_MAX_EDGE = 640
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp', 'heic', 'heif'}
METADATA_FILE = os.path.join(BASE_DIR, 'records.json')
STORAGE_PROVIDER = os.environ.get('STORAGE_PROVIDER', 'local')
DB_TYPE = os.environ.get('DB_TYPE', 'sqlite')

AMAP_KEY = os.environ.get('AMAP_KEY', '')
MAP_ENV_KEYS = {
    'amap': ('AMAP_KEY', 'amapKey', ''),
    'baidu': ('BAIDU_MAP_KEY', 'baiduKey', ''),
    'tencent': ('TENCENT_MAP_KEY', 'tencentKey', ''),
    'bing': ('BING_MAP_KEY', 'bingKey', ''),
}

# 普通登录用户允许写入的配置键（情侣模式偏好）；其余键仅管理员可写
USER_CONFIG_KEYS = {'apiBase'}

CONFIG_KEYS = {
    'apiBase',
    'mapProvider', 'amapKey', 'baiduKey', 'tencentKey', 'bingKey',
    'storageProvider',
    'aliyunAccessKey', 'aliyunSecretKey', 'aliyunBucket', 'aliyunEndpoint', 'aliyunDomain',
    'tencentSecretId', 'tencentSecretKey', 'tencentBucket', 'tencentRegion', 'tencentDomain',
    'qiniuAccessKey', 'qiniuSecretKey', 'qiniuBucket', 'qiniuDomain',
    'awsAccessKey', 'awsSecretKey', 'awsBucket', 'awsRegion', 'awsDomain', 'awsEndpoint',
    'gcpProjectId', 'gcpBucket', 'gcpCredentials',
    'azureAccountName', 'azureAccountKey', 'azureContainer',
    'aiApiKey', 'aiApiBase', 'aiModel',
    'layoutConfig',
    'wechatAppId', 'wechatAppSecret',
    'dbUrl', 'databaseType',
}

SECRET_KEYS = {
    'aliyunAccessKey', 'aliyunSecretKey',
    'tencentSecretId', 'tencentSecretKey',
    'qiniuAccessKey', 'qiniuSecretKey',
    'awsAccessKey', 'awsSecretKey',
    'gcpCredentials',
    'azureAccountKey',
    'aiApiKey',
    'wechatAppSecret',
    'dbUrl',
}

os.makedirs(UPLOAD_FOLDER, exist_ok=True)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


# 解码前的像素上限：Image.open 只读文件头，尺寸超限时在解码/旋转前直接拒绝。
IMAGE_MAX_PIXELS = _env_int('IMAGE_MAX_PIXELS', 80_000_000)
Image.MAX_IMAGE_PIXELS = IMAGE_MAX_PIXELS

# 限制同时生成缩略图的数量，避免多张大图并发解码耗尽内存。
THUMBNAIL_MAX_CONCURRENCY = max(1, _env_int('THUMBNAIL_MAX_CONCURRENCY', 2))
_THUMBNAIL_SEMAPHORE = threading.BoundedSemaphore(THUMBNAIL_MAX_CONCURRENCY)
THUMBNAIL_CACHE_MAX_FILES = _env_int('THUMBNAIL_CACHE_MAX_FILES', 2000)
_THUMBNAIL_CACHE_LOCK = threading.Lock()


def check_upload_allowed(owner_id, incoming: int = 1):
    """上传前的配额守卫：单批文件数、磁盘剩余空间、用户媒体数量。返回错误文案或 None。"""
    max_files = _env_int('MAX_BATCH_UPLOAD_FILES', 50)
    quota_files = _env_int('MEDIA_QUOTA_FILES', 5000)
    min_free_mb = _env_int('MIN_FREE_DISK_MB', 200)

    if incoming > max_files:
        return f'单次最多上传 {max_files} 个文件'
    try:
        free_bytes = shutil.disk_usage(UPLOAD_FOLDER).free
        if free_bytes < min_free_mb * 1024 * 1024:
            return '服务器磁盘空间不足，暂时无法上传'
    except OSError:
        pass
    if owner_id and create_record_store:
        try:
            store = get_record_store()
            if hasattr(store, 'count_media_assets'):
                used = store.count_media_assets(owner_id)
                if used + incoming > quota_files:
                    return f'媒体文件数量已达上限（{quota_files} 个），请先清理旧照片'
        except Exception:
            pass
    return None


# ────────────────── 存储 & 配置 ──────────────────

_STORE_CACHE = OrderedDict()
_STORE_CACHE_MAX = 8
_STORE_CACHE_LOCK = threading.Lock()


def _store_cache_key():
    """按实际连接目标生成缓存键：测试会在每个用例里切换临时库，必须区分。"""
    db_type = os.environ.get('DB_TYPE', 'sqlite').lower()
    if db_type in ('postgres', 'postgresql'):
        target = (db_type, os.environ.get('DB_HOST', ''), os.environ.get('DB_PORT', ''),
                  os.environ.get('DB_NAME', ''), os.environ.get('DB_USER', ''))
    elif db_type == 'json':
        target = (db_type, METADATA_FILE)
    else:
        target = (db_type, os.environ.get('DB_NAME', ''), METADATA_FILE)
    return target


def _close_store(store):
    try:
        store.close()
    except Exception:
        pass


@atexit.register
def _close_cached_stores():
    with _STORE_CACHE_LOCK:
        while _STORE_CACHE:
            _close_store(_STORE_CACHE.popitem(last=False)[1])


def get_record_store():
    """获取记录存储实例：进程内按连接目标缓存，避免每个请求重跑建表 DDL 与反复建连。

    SQLite store 持有线程本地连接、Postgres store 每次操作独立建连，实例本身可安全共享。
    """
    if not create_record_store:
        raise RuntimeError('数据库模块不可用')
    key = _store_cache_key()
    with _STORE_CACHE_LOCK:
        store = _STORE_CACHE.get(key)
        if store is not None:
            _STORE_CACHE.move_to_end(key)
            return store
    store = create_record_store(METADATA_FILE)
    with _STORE_CACHE_LOCK:
        existing = _STORE_CACHE.get(key)
        if existing is not None:
            _close_store(store)
            return existing
        _STORE_CACHE[key] = store
        _STORE_CACHE.move_to_end(key)
        while len(_STORE_CACHE) > _STORE_CACHE_MAX:
            _close_store(_STORE_CACHE.popitem(last=False)[1])
    return store


COUPLE_CONFIG_KEYS = {'coupleMode', 'togetherDate', 'partnerName'}


def prune_couple_config():
    """移除已下线的情侣空间配置键（一次性清理）。"""
    if not remove_runtime_config_keys:
        return []
    return remove_runtime_config_keys(COUPLE_CONFIG_KEYS)


def get_runtime_config():
    if not load_runtime_config:
        return {}
    return load_runtime_config()


def get_storage_provider():
    if get_storage_config:
        return get_storage_config().get('provider', STORAGE_PROVIDER)
    return STORAGE_PROVIDER


def get_map_provider():
    runtime = get_runtime_config()
    provider = runtime.get('mapProvider') or os.environ.get('MAP_PROVIDER') or 'amap'
    return provider if provider in MAP_ENV_KEYS else 'amap'


def get_map_key(provider=None):
    provider = provider or get_map_provider()
    env_key, runtime_key, default_value = MAP_ENV_KEYS.get(provider, MAP_ENV_KEYS['amap'])
    runtime = get_runtime_config()
    return os.environ.get(env_key) or runtime.get(runtime_key) or default_value


def map_key_configured(provider=None):
    provider = provider or get_map_provider()
    key = get_map_key(provider)
    return bool(key and key != MAP_ENV_KEYS.get(provider, ('', '', ''))[2])


# ────────────────── 分页 ──────────────────

def paginate_list(items: list, page: int = 1, per_page: int = 20) -> dict:
    """对列表进行分页，返回分页结果字典。"""
    total = len(items)
    per_page = min(per_page, 100)  # 最大100条
    per_page = max(per_page, 1)
    page = max(page, 1)
    total_pages = (total + per_page - 1) // per_page if total > 0 else 1
    start = (page - 1) * per_page
    end = start + per_page
    return {
        'items': items[start:end],
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total': total,
            'total_pages': total_pages,
            'has_next': page < total_pages,
            'has_prev': page > 1,
        }
    }


# ────────────────── 记录操作 ──────────────────

def load_records(mode=None, owner_id=None):
    """加载记录数据（可按用户过滤）"""
    return get_record_store().list(mode, owner_id)


def allowed_file(filename):
    """检查文件类型是否允许"""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def parse_float(value):
    """安全转换浮点数"""
    if value in (None, ''):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_int(value):
    """安全转换整数"""
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def save_upload_file(file):
    """保存上传文件，提取图片信息，并按配置写入本地或云存储。"""
    raw_name = file.filename or ''
    # 扩展名必须取自原始文件名：secure_filename('照片.jpg') == 'jpg'，会把扩展名抹掉
    if '.' not in raw_name:
        return None, {'error': '文件名缺少扩展名'}
    ext = raw_name.rsplit('.', 1)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return None, {'error': f'不支持的文件类型: .{ext}'}
    original_name = secure_filename(raw_name) or f'upload.{ext}'
    filename = f"{uuid.uuid4().hex}.{ext}"
    filepath = os.path.join(UPLOAD_FOLDER, filename)
    file.save(filepath)

    # 严格校验真实图片内容并防范解压炸弹 (Decompression Bomb)
    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = 80_000_000
        with Image.open(filepath) as img:
            w, h = img.size
            if w and h and (w * h > 80_000_000):
                raise ValueError(f'图片分辨率超过安全上限 80MP ({w}x{h}={w*h} 像素)')
            img.verify()
    except Exception as e:
        if os.path.exists(filepath):
            try:
                os.remove(filepath)
            except OSError:
                pass
        return None, {'error': f'上传文件不是有效的图片或超过像素安全上限: {e}'}

    gps = extract_gps_from_image(filepath) or {}
    image_info = get_image_info(filepath) or {}
    date_taken = extract_datetime_from_image(filepath)
    url = f'/uploads/{filename}'
    storage_key = filename
    storage_provider = get_storage_provider()

    if storage_provider != 'local':
        if not create_storage:
            if os.path.exists(filepath):
                os.remove(filepath)
            return None, {'error': '云存储模块不可用'}
        try:
            storage = create_storage()
            url = storage.upload(filepath, filename)
        except Exception as exc:
            if os.path.exists(filepath):
                os.remove(filepath)
            return None, {'error': f'云存储上传失败: {exc}'}
        finally:
            if os.path.exists(filepath):
                os.remove(filepath)

    return {
        'url': url,
        'filename': filename,
        'original_name': original_name,
        'storage_provider': storage_provider,
        'storage_key': storage_key,
        'latitude': gps.get('latitude'),
        'longitude': gps.get('longitude'),
        'date_taken': date_taken,
        'exif': gps,
        'image_info': image_info
    }, None


SAFE_UPLOAD_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$')


def _safe_upload_path(image_url):
    """把记录里的图片地址解析为上传目录内的安全路径；越界或可疑名称返回 None。"""
    if '/uploads/' not in image_url:
        return None
    filename = os.path.basename(image_url.rsplit('/uploads/', 1)[1].split('?')[0].split('#')[0])
    if not filename or not SAFE_UPLOAD_NAME.match(filename):
        return None
    upload_root = os.path.realpath(UPLOAD_FOLDER)
    filepath = os.path.realpath(os.path.join(upload_root, filename))
    if os.path.dirname(filepath) != upload_root:
        return None
    return filepath


def _safe_local_upload_path(filename):
    """仅解析上传根目录中的单个安全文件名，不接受目录或任意输出路径。"""
    if not isinstance(filename, str) or not SAFE_UPLOAD_NAME.fullmatch(filename):
        return None
    if os.path.basename(filename) != filename:
        return None
    return _safe_upload_path(f'/uploads/{filename}')


def _thumbnail_cache_path(filename):
    """返回固定 thumb 变体的缓存路径；不安全的文件名或缓存目录返回 None。"""
    if not isinstance(filename, str) or not SAFE_UPLOAD_NAME.fullmatch(filename):
        return None
    if os.path.basename(filename) != filename:
        return None
    upload_root = os.path.realpath(UPLOAD_FOLDER)
    cache_root = os.path.realpath(os.path.join(upload_root, THUMBNAIL_DIRNAME))
    if os.path.dirname(cache_root) != upload_root:
        return None
    cache_path = os.path.realpath(os.path.join(cache_root, f'{filename}.webp'))
    if os.path.dirname(cache_path) != cache_root:
        return None
    return cache_path


def _prune_thumbnail_cache(cache_dir=None):
    """按修改时间从旧到新裁剪缓存，仅保留最新的 THUMBNAIL_CACHE_MAX_FILES 个。

    缓存目录始终从当前 helpers.UPLOAD_FOLDER 推导，不缓存导入时的路径；
    扫描/删除失败（OSError）一律吞掉，绝不影响刚写入的缩略图。
    """
    if cache_dir is None:
        upload_root = os.path.realpath(UPLOAD_FOLDER)
        cache_dir = os.path.realpath(os.path.join(upload_root, THUMBNAIL_DIRNAME))
    max_files = max(
        0,
        _env_int('THUMBNAIL_CACHE_MAX_FILES', THUMBNAIL_CACHE_MAX_FILES),
    )
    with _THUMBNAIL_CACHE_LOCK:
        try:
            entries = []
            with os.scandir(cache_dir) as iterator:
                for entry in iterator:
                    if not entry.name.endswith('.webp'):
                        continue
                    try:
                        if entry.is_file():
                            entries.append((entry.stat().st_mtime_ns, entry.path))
                    except OSError:
                        continue
            overflow = len(entries) - max_files
            if overflow <= 0:
                return
            entries.sort(key=lambda item: (item[0], item[1]))
            for _, path in entries[:overflow]:
                try:
                    os.remove(path)
                except OSError:
                    pass
        except OSError:
            pass


def get_or_create_thumbnail(filename):
    """为已有本地原图生成最大边 640px 的 WebP，复用未过期的原子缓存。

    缓存仅以原始完整文件名命名；原图修改时间比缓存新时重新生成。
    不安全或不存在的原图返回 None，解码及写入错误由调用方显式处理。
    像素上限、EXIF 方向、并发生成上限与缓存容量见模块常量。
    """
    source_path = _safe_local_upload_path(filename)
    cache_path = _thumbnail_cache_path(filename)
    if not source_path or not cache_path or not os.path.isfile(source_path):
        return None

    try:
        source_mtime_ns = os.stat(source_path).st_mtime_ns
        if os.path.isfile(cache_path) and os.stat(cache_path).st_mtime_ns >= source_mtime_ns:
            return cache_path
    except OSError:
        # 原图或缓存可能在并发删除/替换；后续打开与原子写入会给出明确结果。
        pass

    # 新鲜缓存快速路径之后才占用并发额度，缓存命中不会互相阻塞。
    if not _THUMBNAIL_SEMAPHORE.acquire(timeout=30):
        raise OSError('thumbnail generation busy')
    try:
        # 等待额度期间其他请求可能已经生成同一缓存。
        try:
            source_mtime_ns = os.stat(source_path).st_mtime_ns
            if os.path.isfile(cache_path) and os.stat(cache_path).st_mtime_ns >= source_mtime_ns:
                return cache_path
        except OSError:
            pass

        cache_dir = os.path.dirname(cache_path)
        os.makedirs(cache_dir, exist_ok=True)
        temp_path = None
        try:
            try:
                original = Image.open(source_path)
            except Image.DecompressionBombError as exc:
                # 路由统一把 OSError/ValueError 映射为 422，而不是泄漏 Pillow 异常。
                raise ValueError(f'图片像素数超过安全上限: {exc}') from exc
            with original:
                width, height = original.size
                if width and height and width * height > IMAGE_MAX_PIXELS:
                    raise ValueError(
                        f'图片分辨率超过安全上限 {IMAGE_MAX_PIXELS} 像素 '
                        f'({width}x{height}={width * height})'
                    )

                # 仅 EXIF 声明了非 1 的方向时才旋转；方向 1/缺失直接使用原图。
                try:
                    orientation = original.getexif().get(274, 1)
                except (AttributeError, OSError, ValueError):
                    orientation = 1
                if orientation in (None, 1):
                    image = original
                else:
                    image = ImageOps.exif_transpose(original)

                if max(image.size) > THUMBNAIL_MAX_EDGE:
                    image.thumbnail((THUMBNAIL_MAX_EDGE, THUMBNAIL_MAX_EDGE), Image.Resampling.LANCZOS)
                if image.mode not in ('RGB', 'RGBA'):
                    has_alpha = 'A' in image.mode or 'transparency' in image.info
                    image = image.convert('RGBA' if has_alpha else 'RGB')

                fd, temp_path = tempfile.mkstemp(prefix='.thumb-', suffix='.tmp', dir=cache_dir)
                with os.fdopen(fd, 'wb') as output:
                    image.save(output, format='WEBP', quality=82, method=4)
            os.replace(temp_path, cache_path)
            temp_path = None
            _prune_thumbnail_cache(cache_dir)
        finally:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
        return cache_path
    finally:
        _THUMBNAIL_SEMAPHORE.release()


def _delete_cached_thumbnail(filename):
    cache_path = _thumbnail_cache_path(filename)
    if cache_path and os.path.isfile(cache_path):
        try:
            os.remove(cache_path)
        except OSError:
            pass


def _record_media_entries(record):
    """拆出记录使用的本地上传文件名（去重）与 metadata.images 条目；越界或可疑名称一律忽略。"""
    local_filenames = []
    images = record.get('images')
    if isinstance(images, list):
        for image_url in images:
            filepath = _safe_upload_path(image_url) if isinstance(image_url, str) else None
            if filepath:
                filename = os.path.basename(filepath)
                if filename not in local_filenames:
                    local_filenames.append(filename)

    metadata = record.get('metadata')
    meta_images = metadata.get('images') if isinstance(metadata, dict) else None
    meta_images = [entry for entry in meta_images if isinstance(entry, dict)] if isinstance(meta_images, list) else []
    for image_meta in meta_images:
        # 未注明 provider 的条目视为本地文件，与存储层的引用判定保持一致。
        if (image_meta.get('storage_provider') or 'local') != 'local':
            continue
        for key in ('filename', 'storage_key'):
            candidate = image_meta.get(key)
            if isinstance(candidate, str) and _safe_local_upload_path(candidate) and candidate not in local_filenames:
                local_filenames.append(candidate)
    return local_filenames, meta_images


def _cleanup_step(action, *args):
    """执行提交后的资源清理步骤：失败只记录日志，绝不让已经提交的请求失败。"""
    name = getattr(action, '__name__', action)
    try:
        return action(*args)
    except OSError as exc:
        logger.warning('媒体资源清理失败（%s）: %s', name, exc)
    except Exception:
        logger.exception('媒体资源清理失败（%s），已跳过', name)


def delete_record_assets(record):
    """释放记录独占的媒体资源；只允许删除上传目录内的文件。

    本地上传文件先经存储层确认不再被任何记录（任意属主）引用才会删除，仍被引用的
    文件连同缩略图缓存原样保留；文件删除后再注销属主匹配的媒体登记。云端对象沿用
    原有删除逻辑。该函数只在记录写入提交之后调用，自身失败不会让请求失败。
    """
    if not isinstance(record, dict):
        return
    owner_id = record.get('owner_id')
    local_filenames, meta_images = _record_media_entries(record)
    store = get_record_store()
    is_referenced = getattr(store, 'media_is_referenced', None)
    unregister = getattr(store, 'unregister_media_asset', None)

    if local_filenames and not callable(is_referenced):
        # 存储层无法确认引用关系：宁可不删，也不盲目删除可能仍被引用的文件。
        logger.warning('当前存储不支持媒体引用检查，保留记录 %s 的本地上传文件', record.get('id'))
        local_filenames = []
    for filename in local_filenames:
        # 仍被任意记录引用的文件不能删除；引用查询失败时同样保留。
        if _cleanup_step(is_referenced, filename) is not False:
            continue
        filepath = _safe_local_upload_path(filename)
        if filepath and os.path.isfile(filepath):
            _cleanup_step(os.remove, filepath)
        _delete_cached_thumbnail(filename)
        if callable(unregister) and owner_id:
            _cleanup_step(unregister, filename, owner_id)

    cloud_is_referenced = getattr(store, 'cloud_object_is_referenced', None)
    for image_meta in meta_images:
        storage_key = image_meta.get('storage_key') or image_meta.get('filename')
        storage_provider = image_meta.get('storage_provider', 'local')
        if not storage_key or storage_provider == 'local':
            continue
        if not callable(cloud_is_referenced):
            # 无法确认云对象是否仍被引用：宁可不删，也不破坏其他记录仍在使用的图片。
            logger.warning('当前存储不支持云对象引用检查，保留记录 %s 的云对象 %s',
                           record.get('id'), storage_key)
            continue
        # 仍被任意记录引用、或引用查询失败时，一律保留。
        if _cleanup_step(cloud_is_referenced, storage_provider, storage_key) is not False:
            continue
        try:
            if create_storage:
                create_storage(storage_provider).delete(storage_key)
        except Exception:
            # 删除失败时保留登记，方便下次重试；不影响已经提交的记录操作。
            logger.warning('云对象删除失败（保留登记）: %s', storage_key)
            continue
        if callable(unregister) and owner_id:
            _cleanup_step(unregister, storage_key, owner_id)


SAFE_RECORD_ID = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
_UNSAFE_IMAGE_CHARS = frozenset(chr(code) for code in (34, 39, 60, 62, 92))
_CONTROL_CHARS = {chr(code) for code in range(32)}


def clean_image_list(images):
    """过滤记录图片地址：只保留字符串、拒绝可破坏 HTML 属性的字符与路径穿越。"""
    cleaned = []
    if not isinstance(images, list):
        return cleaned
    for value in images[:100]:
        if not isinstance(value, str):
            continue
        item = value.strip()
        if not item or len(item) > 2000:
            continue
        if any(ch in _UNSAFE_IMAGE_CHARS or ch in _CONTROL_CHARS or ch.isspace() for ch in item):
            continue
        if '..' in item:
            continue
        if not item.startswith(('/uploads/', '/assets/', '/api/', 'data:image/', 'http://', 'https://')):
            continue
        cleaned.append(item)
    return cleaned


def normalize_record_payload(data, record_id=None):
    """把前端/导入数据规范化为记录存储结构。"""
    now = datetime.now().isoformat()
    metadata = data.get('metadata', {}) or {}
    is_couple = bool(data.get('is_couple', False) or metadata.get('is_couple', False) or data.get('mode') == 'love')
    if is_couple:
        metadata['is_couple'] = True

    raw_id = record_id or data.get('id')
    safe_id = raw_id if isinstance(raw_id, str) and SAFE_RECORD_ID.match(raw_id) else uuid.uuid4().hex

    def text(value, default='', limit=2000):
        return value.strip()[:limit] if isinstance(value, str) else default

    if not isinstance(metadata, dict):
        metadata = {}
    tags = data.get('tags', [])
    tags = [tag.strip()[:40] for tag in tags if isinstance(tag, str) and tag.strip()][:20] if isinstance(tags, list) else []

    record = {
        'id': safe_id,
        'mode': text(data.get('mode'), 'travel', 20) or 'travel',
        'is_couple': is_couple,
        'title': text(data.get('title'), '未命名记录', 200) or '未命名记录',
        'description': text(data.get('description'), '', 5000),
        'location': text(data.get('location'), '') or None,
        'latitude': parse_float(data.get('latitude')),
        'longitude': parse_float(data.get('longitude')),
        'date': text(data.get('date'), '', 40) or now[:10],
        'images': clean_image_list(data.get('images', [])),
        'rating': parse_int(data.get('rating')),
        'price': parse_float(data.get('price')),
        'tags': tags,
        'metadata': metadata,
        'createdAt': text(data.get('createdAt'), '', 40) or now,
        'updatedAt': text(data.get('updatedAt'), '', 40) or None
    }
    # 只有合法的版本号才下传给存储层做乐观锁校验；缺失或非法时保持旧客户端的 LWW 语义。
    revision = data.get('revision')
    if type(revision) is int and revision >= 1:
        record['revision'] = revision
    return record


# ────────────────── 配置脱敏 ──────────────────

def redact_config(config):
    """返回不泄漏密钥值的配置摘要。"""
    redacted = {}
    for key, value in config.items():
        if key in SECRET_KEYS and value:
            redacted[key] = '***'
        else:
            redacted[key] = value
    return redacted


# ────────────────── 安全 ──────────────────

def _is_safe_url(url: str) -> bool:
    """检查 URL 是否安全（非内网地址）。

    同时检查主机名与解析出的 IP（防 DNS 反查绕过）：
    - 拒绝私有、回环、链路本地、保留、组播地址；
    - 拒绝指向上述地址的域名解析结果。
    """
    import socket
    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            return False
        hostname = parsed.hostname
        if not hostname:
            return False
        # 禁止常见内网主机名
        blocked_hosts = {'localhost', '127.0.0.1', '0.0.0.0', '[::1]', 'metadata.google.internal'}
        if hostname.lower() in blocked_hosts:
            return False

        def _ip_unsafe(ip_str: str) -> bool:
            try:
                ip = ipaddress.ip_address(ip_str.split('%')[0])
                return (ip.is_private or ip.is_loopback or ip.is_link_local
                        or ip.is_reserved or ip.is_multicast or ip.is_unspecified)
            except ValueError:
                return False

        # 主机名本身就是 IP：直接检查
        try:
            ip = ipaddress.ip_address(hostname)
            return not _ip_unsafe(hostname)
        except ValueError:
            pass

        # 域名：解析全部 A/AAAA 记录，任一命中内网地址即拒绝
        try:
            infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
        except OSError:
            return False
        if not infos:
            return False
        for info in infos:
            if _ip_unsafe(info[4][0]):
                return False
        return True
    except Exception:
        return False


def fetch_image_url_safe(url: str, timeout: int = 8, max_redirects: int = 5):
    """按安全规则请求图片 URL，手动跟随重定向并逐跳复查目标。

    返回 (status_code, content_type, final_url, error)；error 非空表示拒绝/失败。
    相比 requests 自动跟随，这里会在每一跳后重新执行 _is_safe_url 检查，
    防止重定向链被用于 SSRF。
    """
    import requests as http_requests
    current_url = url
    session = http_requests.Session()
    session.max_redirects = 0
    for _ in range(max_redirects + 1):
        if not _is_safe_url(current_url):
            return None, None, None, '不允许访问内网地址'
        try:
            resp = session.get(
                current_url,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
                headers={'User-Agent': 'Mozilla/5.0 (Footprint)'}
            )
        except http_requests.Timeout:
            return None, None, None, '请求超时'
        except http_requests.ConnectionError:
            return None, None, None, '无法连接到目标地址'
        except Exception:
            return None, None, None, '验证失败'
        if resp.is_redirect:
            location = resp.headers.get('Location')
            if not location:
                return None, None, None, '无效的重定向响应'
            current_url = urllib.parse.urljoin(current_url, location)
            resp.close()
            continue
        content_type = resp.headers.get('Content-Type', '')
        return resp.status_code, content_type, current_url, None
    return None, None, None, '重定向次数过多'
