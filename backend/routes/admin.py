"""
足迹 - 网页管理后台 API 蓝图
提供系统概览、前台排版配置、内容管理辅助、数据库脚手架与图床存储测试等能力。
"""
import os
import re
import time
import json
import io
import hashlib
import shutil
import tempfile
import zipfile
from datetime import datetime
from urllib.parse import urlsplit
from flask import Blueprint, request, jsonify, g, send_file

from backend.auth import require_admin
from backend.helpers import (
    get_record_store, get_storage_provider, get_runtime_config,
    save_runtime_config, redact_config, UPLOAD_FOLDER
)
from backend.database import create_storage

admin_bp = Blueprint('admin', __name__)


def _is_true_flag(value):
    """解析 dry_run 等布尔开关：兼容 bool、0/1 与常见真值字符串。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value or '').strip().lower() in ('1', 'true', 'yes')


def _parse_iso_datetime(value):
    """解析存储层的 ISO 时间；无法解析时返回 None。"""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _media_asset_age_seconds(created_at, filepath):
    """优先用登记时间计算媒体年龄；登记时间无效时回退到文件 mtime。"""
    now = datetime.now().astimezone()
    parsed = _parse_iso_datetime(created_at)
    if parsed is not None:
        try:
            return (now - parsed.astimezone()).total_seconds()
        except (OverflowError, OSError):
            return None
    if filepath:
        try:
            return time.time() - os.stat(filepath).st_mtime
        except OSError:
            return None
    return None



# 上传文件由服务端生成名称。备份与恢复共用同一套白名单，避免把 URL、
# 路径穿越片段或云对象元数据误当成本地文件。
_SAFE_MEDIA_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$')


def _local_media_filename(value, allow_bare=False):
    """从本地媒体 URL/名称提取安全文件名；外部 URL 与非本地名称返回 None。"""
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
    except (TypeError, ValueError):
        return None
    if parsed.scheme or parsed.netloc:
        return None

    # urlsplit 已去掉 query 与 fragment；不允许 uploads 下再有子目录。
    path = parsed.path
    if path.startswith('/uploads/'):
        candidate = path[len('/uploads/'):]
    elif allow_bare:
        candidate = path
    else:
        return None
    return candidate if _SAFE_MEDIA_NAME.fullmatch(candidate or '') else None


def _record_media_filenames(records):
    """汇总记录真正引用的本地媒体；云存储 metadata 不进入本地灾备包。"""
    filenames = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        images = record.get('images') or []
        if isinstance(images, list):
            for image in images:
                filename = _local_media_filename(image)
                if filename:
                    filenames.add(filename)

        metadata = record.get('metadata')
        if not isinstance(metadata, dict):
            continue
        metadata_images = metadata.get('images') or []
        if not isinstance(metadata_images, list):
            continue
        for image in metadata_images:
            if not isinstance(image, dict):
                continue
            provider = image.get('storage_provider', image.get('provider', 'local'))
            if not isinstance(provider, str) or provider.lower() != 'local':
                continue
            # 有 URL 时以 URL 判定是否本地，避免云对象缺少 provider 时误收 filename。
            if image.get('url') is not None:
                filename = _local_media_filename(image.get('url'))
            else:
                filename = _local_media_filename(
                    image.get('filename') or image.get('storage_key'),
                    allow_bare=True,
                )
            if filename:
                filenames.add(filename)
    return filenames


def _read_backup_json(zf, name, default, expected_type):
    if name not in zf.namelist():
        return default
    try:
        text = zf.read(name).decode('utf-8')
        value = json.loads(
            text,
            parse_constant=lambda constant: (_ for _ in ()).throw(
                ValueError(f'非标准 JSON 数值: {constant}')
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f'{name} 不是有效的 UTF-8 JSON: {exc}') from exc
    if not isinstance(value, expected_type):
        raise ValueError(f'{name} 类型无效，应为 {expected_type.__name__}')
    return value


def _validate_backup_items(items, label, id_field):
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError(f'{label} 中的每一项都必须是 JSON 对象')
        identifier = item.get(id_field)
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(f'{label} 中存在缺少有效 {id_field} 的项目')
        if identifier in seen:
            raise ValueError(f'{label} 中存在重复 ID: {identifier}')
        seen.add(identifier)


def _validate_manifest_count(manifest, field, actual, required):
    if field not in manifest:
        if required:
            raise ValueError(f'manifest.json 缺少 {field}')
        return
    value = manifest[field]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f'manifest.json 的 {field} 必须是非负整数')
    if value != actual:
        raise ValueError(f'manifest.json 的 {field}={value} 与实际数量 {actual} 不符')


def _preflight_full_restore(zf):
    """在任何目标写入前验证整个 ZIP，并返回已验证的恢复计划。"""
    infos = zf.infolist()
    names = [info.filename for info in infos]
    if len(names) != len(set(names)):
        raise ValueError('备份包包含重复 ZIP 条目，无法安全恢复')
    if 'records.json' not in names:
        raise ValueError('无效的备份包：缺少 records.json')

    # testzip 会解压并检查所有成员（包括未识别成员）的 CRC，不能只检查用到的文件。
    bad_member = zf.testzip()
    if bad_member:
        raise ValueError(f'备份包 CRC 校验失败: {bad_member}')

    records = _read_backup_json(zf, 'records.json', None, list)
    features = _read_backup_json(zf, 'features.json', {}, dict)
    expenses = _read_backup_json(zf, 'expenses.json', [], list)
    share_links = _read_backup_json(zf, 'share_links.json', [], list)
    _validate_backup_items(records, 'records.json', 'id')
    _validate_backup_items(expenses, 'expenses.json', 'id')
    _validate_backup_items(share_links, 'share_links.json', 'token')
    for record in records:
        if 'images' in record and not isinstance(record['images'], list):
            raise ValueError(f"记录 {record['id']} 的 images 必须是数组")
        if 'metadata' in record and not isinstance(record['metadata'], dict):
            raise ValueError(f"记录 {record['id']} 的 metadata 必须是对象")
    for expense in expenses:
        amount = expense.get('amount')
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise ValueError(f"费用 {expense['id']} 缺少有效的数值 amount")

    media_members = {}
    for info in infos:
        if info.is_dir() or not info.filename.startswith('media/'):
            continue
        filename = info.filename[len('media/'):]
        if not _SAFE_MEDIA_NAME.fullmatch(filename or ''):
            raise ValueError(f'备份包包含不安全的媒体路径: {info.filename}')
        media_members[filename] = info

    manifest = None
    if 'manifest.json' in names:
        manifest = _read_backup_json(zf, 'manifest.json', None, dict)
        version = manifest.get('version')
        if version is not None and str(version).split('.', 1)[0] != '1':
            raise ValueError(f'不支持的备份 manifest 版本: {version}')

    referenced_media = _record_media_filenames(records)
    modern_fields = {'media', 'expected_media_count', 'missing_media'}
    verified = manifest is not None and bool(modern_fields.intersection(manifest))
    media_plan = []
    missing_media = set()

    if manifest is not None:
        actual_counts = {
            'record_count': len(records),
            'features_count': len(features),
            'expense_count': len(expenses),
            'share_link_count': len(share_links),
        }
        for field, actual in actual_counts.items():
            _validate_manifest_count(manifest, field, actual, verified)

    if not verified:
        # 旧包可能没有 manifest，或 v1 manifest 尚无逐文件 checksum。
        if manifest is not None:
            _validate_manifest_count(manifest, 'media_count', len(media_members), False)
        media_plan = [
            {'name': name, 'archive': f'media/{name}'}
            for name in sorted(media_members)
        ]
        missing_media = referenced_media.difference(media_members)
        checksum_status = 'unavailable'
    else:
        for field in ('media', 'expected_media_count', 'missing_media'):
            if field not in manifest:
                raise ValueError(f'manifest.json 缺少 {field}')
        descriptors = manifest['media']
        declared_missing = manifest['missing_media']
        if not isinstance(descriptors, list):
            raise ValueError('manifest.json 的 media 必须是数组')
        if not isinstance(declared_missing, list):
            raise ValueError('manifest.json 的 missing_media 必须是数组')

        descriptor_names = set()
        for descriptor in descriptors:
            if not isinstance(descriptor, dict):
                raise ValueError('manifest.json 的 media 描述项必须是对象')
            name = descriptor.get('name')
            archive = descriptor.get('archive')
            size = descriptor.get('size')
            sha256 = descriptor.get('sha256')
            if not isinstance(name, str) or not _SAFE_MEDIA_NAME.fullmatch(name):
                raise ValueError('manifest.json 包含不安全的媒体文件名')
            if name in descriptor_names:
                raise ValueError(f'manifest.json 包含重复媒体: {name}')
            if archive != f'media/{name}':
                raise ValueError(f'媒体 {name} 的 archive 路径无效')
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise ValueError(f'媒体 {name} 的 size 必须是非负整数')
            if not isinstance(sha256, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', sha256):
                raise ValueError(f'媒体 {name} 的 sha256 格式无效')
            descriptor_names.add(name)
            media_plan.append(dict(descriptor, sha256=sha256.lower()))

        for name in declared_missing:
            if not isinstance(name, str) or not _SAFE_MEDIA_NAME.fullmatch(name):
                raise ValueError('manifest.json 的 missing_media 包含无效文件名')
        if len(declared_missing) != len(set(declared_missing)):
            raise ValueError('manifest.json 的 missing_media 包含重复文件名')
        missing_media = set(declared_missing)
        if not missing_media.issubset(referenced_media):
            raise ValueError('manifest.json 的 missing_media 含有未被记录引用的文件')
        if descriptor_names.intersection(missing_media):
            raise ValueError('媒体不能同时出现在 media 与 missing_media 中')
        if descriptor_names.union(missing_media) != referenced_media:
            raise ValueError('manifest.json 的媒体清单与 records.json 引用不一致')
        if descriptor_names != set(media_members):
            raise ValueError('manifest.json 的媒体清单与 ZIP 实际媒体文件不一致')

        _validate_manifest_count(manifest, 'media_count', len(descriptors), True)
        _validate_manifest_count(manifest, 'expected_media_count', len(referenced_media), True)

        # 所有必需媒体均先核对 ZIP 大小、实际字节数与 SHA-256。
        for descriptor in media_plan:
            name = descriptor['name']
            info = media_members[name]
            if info.file_size != descriptor['size']:
                raise ValueError(f'媒体 {name} 的大小与 manifest 不符')
            digest = hashlib.sha256()
            actual_size = 0
            with zf.open(info, 'r') as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    actual_size += len(chunk)
                    digest.update(chunk)
            if actual_size != descriptor['size']:
                raise ValueError(f'媒体 {name} 的实际大小校验失败')
            if digest.hexdigest() != descriptor['sha256']:
                raise ValueError(f'媒体 {name} 的 SHA-256 校验失败')
        checksum_status = 'verified'

    return {
        'records': records,
        'features': features,
        'expenses': expenses,
        'share_links': share_links,
        'media': media_plan,
        'missing_media': sorted(missing_media),
        'checksum_status': checksum_status,
    }


@admin_bp.route('/api/admin/overview', methods=['GET'])
@require_admin
def admin_overview():
    """获取管理后台概览统计数据"""
    store = get_record_store()
    user = g.current_user
    user_id = user['user_id'] if user else None

    # 获取所有记录
    records = store.list(owner_id=user_id)
    total_records = len(records)
    travel_count = sum(1 for r in records if r.get('mode') == 'travel')
    food_count = sum(1 for r in records if r.get('mode') == 'food')
    love_count = sum(1 for r in records if r.get('is_couple') or r.get('mode') == 'love')
    total_photos = sum(len(r.get('images', [])) for r in records)

    # 统计扩展特性
    all_features = store.get_user_features(user_id) if user_id and hasattr(store, 'get_user_features') else {}
    features_counts = {
        k: len(v) if isinstance(v, list) else (1 if v else 0)
        for k, v in all_features.items()
    }

    # 磁盘上传文件夹状态
    upload_file_count = 0
    upload_total_bytes = 0
    if os.path.exists(UPLOAD_FOLDER):
        for entry in os.scandir(UPLOAD_FOLDER):
            if entry.is_file():
                upload_file_count += 1
                try:
                    upload_total_bytes += entry.stat().st_size
                except OSError:
                    pass

    # 数据库类型与存储驱动
    db_type = 'sqlite'
    store_name = type(store).__name__
    if 'Postgres' in store_name:
        db_type = 'postgres'
    elif 'Json' in store_name:
        db_type = 'json'

    storage_provider = get_storage_provider()
    config = get_runtime_config()

    return jsonify({
        'success': True,
        'records': {
            'total': total_records,
            'travel': travel_count,
            'food': food_count,
            'love': love_count,
            'photos': total_photos
        },
        'features': features_counts,
        'system': {
            'db_type': db_type,
            'store_class': store_name,
            'storage_provider': storage_provider,
            'map_provider': config.get('mapProvider', 'amap'),
            'upload_files': upload_file_count,
            'upload_size_mb': round(upload_total_bytes / (1024 * 1024), 2)
        },
        'user': user
    })


@admin_bp.route('/api/admin/layout', methods=['GET', 'POST'])
@require_admin
def admin_layout():
    """获取或保存前台页面排版配置"""
    config = get_runtime_config()
    if request.method == 'GET':
        layout = config.get('layoutConfig') or {}
        return jsonify({'success': True, 'layout': layout})

    data = request.get_json() or {}
    layout_data = data.get('layout', data)
    config['layoutConfig'] = layout_data
    save_runtime_config(config)
    return jsonify({
        'success': True,
        'message': '排版配置已保存',
        'layout': layout_data
    })


@admin_bp.route('/api/admin/db/status', methods=['GET'])
@require_admin
def admin_db_status():
    """检测当前数据库引擎运行状态"""
    store = get_record_store()
    user = g.current_user
    user_id = user['user_id'] if user else None

    store_name = type(store).__name__
    db_type = 'sqlite'
    if 'Postgres' in store_name:
        db_type = 'postgres'
    elif 'Json' in store_name:
        db_type = 'json'

    start_t = time.time()
    healthy = True
    error_msg = None
    record_count = 0
    try:
        record_count = store.count_records(user_id)
    except Exception as e:
        healthy = False
        error_msg = str(e)
    latency_ms = round((time.time() - start_t) * 1000, 2)

    db_path = getattr(store, 'db_path', None)
    db_file_size_kb = None
    if db_path and os.path.exists(db_path):
        try:
            db_file_size_kb = round(os.path.getsize(db_path) / 1024, 2)
        except OSError:
            pass

    return jsonify({
        'success': True,
        'type': db_type,
        'driver': store_name,
        'healthy': healthy,
        'error': error_msg,
        'latency_ms': latency_ms,
        'records_count': record_count,
        'file_path': db_path,
        'file_size_kb': db_file_size_kb
    })


@admin_bp.route('/api/admin/db/test', methods=['POST'])
@require_admin
def admin_db_test():
    """测试指定的数据库连接串 (PostgreSQL / Supabase)"""
    data = request.get_json() or {}
    db_url = data.get('dbUrl', '').strip()

    if not db_url:
        return jsonify({'success': False, 'message': '请提供数据库连接串 (dbUrl)'}), 400

    if not db_url.startswith(('postgresql://', 'postgres://')):
        return jsonify({'success': False, 'message': '连接串必须以 postgresql:// 或 postgres:// 开头'}), 400

    try:
        import psycopg2
        start_t = time.time()
        conn = psycopg2.connect(db_url, connect_timeout=5)
        cur = conn.cursor()
        cur.execute('SELECT 1;')
        res = cur.fetchone()
        cur.close()
        conn.close()
        latency_ms = round((time.time() - start_t) * 1000, 2)
        return jsonify({
            'success': True,
            'message': f'连接成功！往返延迟: {latency_ms}ms (PostgreSQL/Supabase 握手正常)',
            'latency_ms': latency_ms
        })
    except ImportError:
        return jsonify({
            'success': False,
            'message': '环境尚未安装 psycopg2-binary，请使用 pip install psycopg2-binary'
        }), 500
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'连接失败: {str(e)}'
        }), 400


@admin_bp.route('/api/admin/storage/status', methods=['GET'])
@require_admin
def admin_storage_status():
    """获取当前对象存储/图床状态"""
    provider = get_storage_provider()
    config = get_runtime_config()

    file_count = 0
    total_bytes = 0
    if os.path.exists(UPLOAD_FOLDER):
        for entry in os.scandir(UPLOAD_FOLDER):
            if entry.is_file():
                file_count += 1
                try:
                    total_bytes += entry.stat().st_size
                except OSError:
                    pass

    return jsonify({
        'success': True,
        'active_provider': provider,
        'local_folder': UPLOAD_FOLDER,
        'file_count': file_count,
        'total_size_mb': round(total_bytes / (1024 * 1024), 2),
        'config': redact_config(config)
    })


@admin_bp.route('/api/admin/storage/test', methods=['POST'])
@require_admin
def admin_storage_test():
    """测试指定图床/对象存储联通性"""
    data = request.get_json() or {}
    provider = data.get('provider', get_storage_provider())

    if provider == 'local':
        # 本地可写测试
        test_file = os.path.join(UPLOAD_FOLDER, '.storage_test_probe')
        try:
            with open(test_file, 'w', encoding='utf-8') as f:
                f.write('probe')
            os.remove(test_file)
            return jsonify({
                'success': True,
                'provider': 'local',
                'message': '本地上传目录 (uploads/) 读写权限正常！'
            })
        except Exception as e:
            return jsonify({
                'success': False,
                'provider': 'local',
                'message': f'本地目录读写失败: {str(e)}'
            }), 500

    # 云存储测试
    try:
        storage = create_storage(provider)
        # 上传测试探针文件
        probe_path = os.path.join(UPLOAD_FOLDER, '.storage_probe.tmp')
        with open(probe_path, 'w', encoding='utf-8') as f:
            f.write('footprint_probe')
        probe_key = f'_probe_test_{int(time.time())}.txt'
        url = storage.upload(probe_path, probe_key)
        
        # 尝试清理探针
        try:
            storage.delete(probe_key)
        except Exception:
            pass
            
        if os.path.exists(probe_path):
            os.remove(probe_path)

        return jsonify({
            'success': True,
            'provider': provider,
            'message': f'云存储 [{provider}] 连通测试成功！已成功上传并验证访问 URL。',
            'sample_url': url
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'provider': provider,
            'message': f'云存储连接测试失败: {str(e)}'
        }), 400


@admin_bp.route('/api/admin/backup', methods=['GET'])
@require_admin
def admin_backup_snapshot():
    """下载用户全量数据快照 (记录 + 特征 + 配置)"""
    store = get_record_store()
    user = g.current_user
    user_id = user['user_id'] if user else None

    records = store.list(owner_id=user_id)
    features = store.get_user_features(user_id) if user_id and hasattr(store, 'get_user_features') else {}
    config = get_runtime_config()

    snapshot = {
        'version': '1.0',
        'export_time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'user': user['username'] if user else 'anonymous',
        'records': records,
        'features': features,
        'layout': config.get('layoutConfig', {})
    }
    return jsonify(snapshot)


@admin_bp.route('/api/admin/backup/full', methods=['GET'])
@require_admin
def admin_backup_full():
    """下载带逐文件校验信息的全量灾备 ZIP（仅包含本地媒体实体）。"""
    store = get_record_store()
    user = g.current_user
    user_id = user['user_id'] if user else None

    records = store.list(owner_id=user_id)
    features = store.get_user_features(user_id) if user_id and hasattr(store, 'get_user_features') else {}
    expenses = store.list_expenses(owner_id=user_id) if user_id and hasattr(store, 'list_expenses') else []
    share_links = store.list_share_links(user_id) if user_id and hasattr(store, 'list_share_links') else []
    media_filenames = _record_media_filenames(records)

    import backend.helpers as helpers
    upload_folder = helpers.UPLOAD_FOLDER

    zip_buffer = io.BytesIO()
    media_descriptors = []
    missing_media = []
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('records.json', json.dumps(records, ensure_ascii=False, indent=2))
        zf.writestr('features.json', json.dumps(features, ensure_ascii=False, indent=2))
        zf.writestr('expenses.json', json.dumps(expenses, ensure_ascii=False, indent=2))
        zf.writestr('share_links.json', json.dumps(share_links, ensure_ascii=False, indent=2))

        for filename in sorted(media_filenames):
            local_path = os.path.join(upload_folder, filename)
            try:
                # 一次读取的字节同时用于摘要和归档，避免导出期间文件变化导致描述失真。
                with open(local_path, 'rb') as source:
                    content = source.read()
            except OSError:
                missing_media.append(filename)
                continue
            descriptor = {
                'name': filename,
                'archive': f'media/{filename}',
                'size': len(content),
                'sha256': hashlib.sha256(content).hexdigest(),
            }
            zf.writestr(descriptor['archive'], content)
            media_descriptors.append(descriptor)

        # 保留 v1 原有字段；media_count 是实际收录数，expected_media_count 包含缺失项。
        manifest = {
            'version': '1.0',
            'type': 'footprint_disaster_recovery_backup',
            'export_time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'user': user['username'] if user else 'anonymous',
            'record_count': len(records),
            'features_count': len(features),
            'expense_count': len(expenses),
            'share_link_count': len(share_links),
            'media_count': len(media_descriptors),
            'expected_media_count': len(media_filenames),
            'media': media_descriptors,
            'missing_media': missing_media,
        }
        zf.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))

    zip_buffer.seek(0)
    timestamp = time.strftime('%Y%m%d_%H%M%S')
    return send_file(
        zip_buffer,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f'footprint_backup_{timestamp}.zip'
    )


def _restore_dry_run_summary(store, plan, user_id, upload_folder):
    """在不写入任何数据/文件的前提下，按现有存储状态生成恢复预览统计。"""
    records_create, records_update, records_skip, conflicts = [], [], [], []
    for record in plan['records']:
        record_id = record['id']
        existing = store.get(record_id, user_id) if hasattr(store, 'get') else None
        if existing is None:
            records_create.append(record_id)
            continue
        expected_rev = record.get('revision')
        current_rev = existing.get('revision') or 1
        if expected_rev is not None and (
            type(expected_rev) is not int or expected_rev != current_rev
        ):
            records_skip.append(record_id)
            conflicts.append({
                'id': record_id,
                'supplied_revision': expected_rev,
                'current_revision': current_rev,
            })
        else:
            records_update.append(record_id)

    existing_features = {}
    if user_id and hasattr(store, 'get_user_features'):
        existing_features = store.get_user_features(user_id) or {}
    features_create = [key for key in plan['features'] if key not in existing_features]
    features_update = [key for key in plan['features'] if key in existing_features]

    existing_expenses = set()
    if user_id and hasattr(store, 'list_expenses'):
        existing_expenses = {
            expense.get('id') for expense in store.list_expenses(owner_id=user_id)
        }
    expenses_create = [
        expense['id'] for expense in plan['expenses'] if expense['id'] not in existing_expenses
    ]
    expenses_skip = [
        expense['id'] for expense in plan['expenses'] if expense['id'] in existing_expenses
    ]

    supports_shares = (
        bool(user_id) and hasattr(store, 'create_share_link')
        and hasattr(store, 'get_share_link')
    )
    shares_create, shares_skip = [], []
    for link in plan['share_links']:
        token = link['token']
        if supports_shares and not store.get_share_link(token):
            shares_create.append(token)
        else:
            shares_skip.append(token)

    # 只有会被实际创建/更新的记录才会触发对同名媒体的覆盖。
    would_restore_ids = set(records_create) | set(records_update)
    referenced = _record_media_filenames([
        record for record in plan['records'] if record['id'] in would_restore_ids
    ])
    media_publish, media_fill_missing, media_skip = [], [], []
    for descriptor in plan['media']:
        filename = descriptor['name']
        if not os.path.exists(os.path.join(upload_folder, filename)):
            media_fill_missing.append(filename)
        elif filename in referenced:
            media_publish.append(filename)
        else:
            media_skip.append(filename)

    return {
        'records': {
            'would_create': len(records_create),
            'would_update': len(records_update),
            'would_skip': len(records_skip),
            'conflicts': conflicts,
        },
        'features': {
            'would_create': len(features_create),
            'would_update': len(features_update),
        },
        'expenses': {
            'would_create': len(expenses_create),
            'would_skip': len(expenses_skip),
        },
        'share_links': {
            'would_create': len(shares_create),
            'would_skip': len(shares_skip),
        },
        'media': {
            'would_publish': len(media_publish),
            'would_fill_missing': len(media_fill_missing),
            'would_skip': len(media_skip),
        },
        'details': {
            'records': {
                'would_create': records_create,
                'would_update': records_update,
                'would_skip': records_skip,
            },
            'features': {'would_create': features_create, 'would_update': features_update},
            'expenses': {'would_create': expenses_create, 'would_skip': expenses_skip},
            'share_links': {'would_create': shares_create, 'would_skip': shares_skip},
            'media': {
                'would_publish': media_publish,
                'would_fill_missing': media_fill_missing,
                'would_skip': media_skip,
            },
        },
    }


@admin_bp.route('/api/admin/restore/full', methods=['POST'])
@require_admin
def admin_restore_full():
    """预检整个备份后恢复数据与本地媒体；支持 dry_run，媒体先写入暂存目录再发布。"""
    if 'file' not in request.files:
        return jsonify({'error': '缺少备份文件'}), 400
    file = request.files['file']
    if not (file.filename or '').lower().endswith('.zip'):
        return jsonify({'error': '仅支持 .zip 格式的全量备份文件'}), 400

    user = g.current_user
    user_id = user['user_id'] if user else None
    dry_run = _is_true_flag(request.args.get('dry_run'))

    # 读取文件与整包预检失败仍属于“未开始恢复”，保持 400 且不产生任何写入。
    try:
        content = file.read()
        archive = zipfile.ZipFile(io.BytesIO(content), 'r')
    except Exception as exc:
        return jsonify({'error': f'解压、预检或恢复备份失败: {str(exc)}'}), 400

    try:
        try:
            plan = _preflight_full_restore(archive)
        except Exception as exc:
            return jsonify({'error': f'解压、预检或恢复备份失败: {str(exc)}'}), 400

        # 预检通过后才允许进入运行期；以下异常统一返回 500 + 已积累的真实进度。
        records_restored = 0
        features_restored = 0
        expenses_restored = 0
        share_links_restored = 0
        media_restored = 0
        media_skipped_existing = 0
        skipped_records = []
        skipped_features = []
        skipped_expenses = []
        skipped_share_links = []
        staged_names = []
        published_names = set()
        intentionally_skipped_names = set()
        restored_records = []
        stage = 'load_store'
        staging_dir = None

        try:
            store = get_record_store()
            import backend.helpers as helpers
            upload_folder = helpers.UPLOAD_FOLDER

            if dry_run:
                stage = 'dry_run'
                summary = _restore_dry_run_summary(store, plan, user_id, upload_folder)
                return jsonify({
                    'success': True,
                    'dry_run': True,
                    'message': '恢复预演完成：未写入任何数据库或媒体文件',
                    'checksum_status': plan['checksum_status'],
                    'missing_media': plan['missing_media'],
                    'records': summary['records'],
                    'features': summary['features'],
                    'expenses': summary['expenses'],
                    'share_links': summary['share_links'],
                    'media': summary['media'],
                    'details': summary['details'],
                })

            # 先把所有媒体流式写入 uploads 内的暂存目录，避免数据库失败时留下半套媒体。
            stage = 'staging_media'
            os.makedirs(upload_folder, exist_ok=True)
            staging_dir = tempfile.mkdtemp(prefix='.restore-', dir=upload_folder)
            for descriptor in plan['media']:
                filename = descriptor['name']
                staged_path = os.path.join(staging_dir, filename)
                with archive.open(descriptor['archive'], 'r') as source:
                    with open(staged_path, 'wb') as target:
                        shutil.copyfileobj(source, target)
                staged_names.append(filename)

            # 现有记录必须走 update（只更新），新记录才走 create（只插入）。
            stage = 'records'
            for record in plan['records']:
                record_id = record['id']
                existing = store.get(record_id, user_id)
                result = (
                    store.update(record_id, record, user_id)
                    if existing else store.create(record, user_id)
                )
                if (
                    not isinstance(result, dict)
                    or result.get('_conflict')
                    or result.get('_already_exists')
                ):
                    skipped_records.append(record_id)
                    continue
                records_restored += 1
                restored_records.append(result)

            stage = 'features'
            if hasattr(store, 'save_user_feature') and user_id:
                for key, value in plan['features'].items():
                    store.save_user_feature(user_id, key, value)
                    features_restored += 1
            else:
                skipped_features = list(plan['features'])

            # 已存在的费用不覆盖，且所有跳过项都显式返回。
            stage = 'expenses'
            if user_id and hasattr(store, 'list_expenses') and hasattr(store, 'create_expense'):
                existing_expenses = {
                    expense.get('id') for expense in store.list_expenses(owner_id=user_id)
                }
                for expense in plan['expenses']:
                    expense_id = expense['id']
                    if expense_id in existing_expenses:
                        skipped_expenses.append(expense_id)
                        continue
                    item = {
                        key: expense.get(key) for key in (
                            'record_id', 'mode', 'category', 'amount',
                            'currency', 'description', 'date',
                        )
                    }
                    item['id'] = expense_id
                    store.create_expense(item, user_id)
                    existing_expenses.add(expense_id)
                    expenses_restored += 1
            else:
                skipped_expenses = [expense['id'] for expense in plan['expenses']]

            # 保留令牌与密码哈希；包括已撤销链接在内的已有令牌不复活、不覆盖。
            stage = 'share_links'
            if (
                user_id and hasattr(store, 'create_share_link')
                and hasattr(store, 'get_share_link')
            ):
                for link in plan['share_links']:
                    token = link['token']
                    if store.get_share_link(token):
                        skipped_share_links.append(token)
                        continue
                    store.create_share_link(
                        user_id, token,
                        mode_filter=link.get('mode_filter') or 'all',
                        high_score_only=bool(link.get('high_score_only')),
                        password_hash=link.get('password_hash'),
                        expires_at=link.get('expires_at'),
                    )
                    share_links_restored += 1
            else:
                skipped_share_links = [link['token'] for link in plan['share_links']]

            # 数据库写入成功后才发布媒体：被恢复记录引用、或目标缺失的文件才替换；
            # 其余同名文件（及其缩略图缓存）保持原样，并计为 media_skipped_existing。
            stage = 'publishing_media'
            restored_media_filenames = _record_media_filenames(restored_records)
            for descriptor in plan['media']:
                filename = descriptor['name']
                staged_path = os.path.join(staging_dir, filename)
                final_path = os.path.join(upload_folder, filename)
                if filename not in restored_media_filenames and os.path.exists(final_path):
                    media_skipped_existing += 1
                    intentionally_skipped_names.add(filename)
                    continue
                stage = 'publishing_media'
                os.replace(staged_path, final_path)
                published_names.add(filename)
                if hasattr(store, 'register_media_asset') and user_id:
                    stage = 'register_media'
                    store.register_media_asset(filename, user_id)
                media_restored += 1

            partial = bool(
                plan['missing_media'] or skipped_records or skipped_features
                or skipped_expenses or skipped_share_links
            )
            if partial:
                message = '恢复已执行，但存在缺失媒体或跳过项，请核对恢复结果'
            elif plan['checksum_status'] == 'verified':
                message = '全量数据与本地媒体恢复完成，媒体校验通过'
            else:
                message = '恢复完成；旧版备份未提供媒体校验和'
            return jsonify({
                'success': True,
                'dry_run': False,
                'message': message,
                'partial': partial,
                'checksum_status': plan['checksum_status'],
                'records_restored': records_restored,
                'features_restored': features_restored,
                'expenses_restored': expenses_restored,
                'share_links_restored': share_links_restored,
                'media_restored': media_restored,
                'media_skipped_existing': media_skipped_existing,
                'missing_media': plan['missing_media'],
                'skipped_records': skipped_records,
                'skipped_features': skipped_features,
                'skipped_expenses': skipped_expenses,
                'skipped_share_links': skipped_share_links,
                'staged_not_published': [],
            })
        except Exception as exc:
            staged_not_published = [
                name for name in staged_names
                if name not in published_names and name not in intentionally_skipped_names
            ]
            return jsonify({
                'success': False,
                'partial': True,
                'error': f'恢复执行失败: {str(exc)}',
                'stage': stage,
                'dry_run': dry_run,
                'checksum_status': plan['checksum_status'],
                'records_restored': records_restored,
                'features_restored': features_restored,
                'expenses_restored': expenses_restored,
                'share_links_restored': share_links_restored,
                'media_restored': media_restored,
                'media_skipped_existing': media_skipped_existing,
                'missing_media': plan['missing_media'],
                'skipped_records': skipped_records,
                'skipped_features': skipped_features,
                'skipped_expenses': skipped_expenses,
                'skipped_share_links': skipped_share_links,
                'staged_not_published': staged_not_published,
            }), 500
        finally:
            if staging_dir:
                shutil.rmtree(staging_dir, ignore_errors=True)
    finally:
        archive.close()


@admin_bp.route('/api/admin/media/reclaim', methods=['POST'])
@require_admin
def admin_media_reclaim():
    """回收不再被任何记录引用、且超过保护期的本地媒体与缩略图缓存。

    默认只做预演；真实删除前会再次检查引用关系，单项失败只记录并继续，绝不抛出。
    """
    import backend.helpers as helpers

    data = request.get_json(silent=True) or {}
    dry_run = _is_true_flag(request.args.get('dry_run', data.get('dry_run')))

    default_age_days = helpers._env_int('MEDIA_ORPHAN_MIN_AGE_DAYS', 7)
    age_raw = request.args.get('min_age_days')
    if age_raw is None:
        age_raw = data.get('min_age_days')
    try:
        min_age_days = int(age_raw) if age_raw not in (None, '') else default_age_days
    except (TypeError, ValueError):
        min_age_days = default_age_days
    min_age_days = max(0, min_age_days)
    min_age_seconds = min_age_days * 86400

    store = get_record_store()
    try:
        assets = store.list_media_assets() if hasattr(store, 'list_media_assets') else []
    except Exception as exc:
        return jsonify({
            'success': False,
            'error': f'读取媒体登记失败: {str(exc)}',
            'dry_run': dry_run,
            'min_age_days': min_age_days,
            'candidates': 0,
            'results': [],
            'would_delete_count': 0,
            'deleted_count': 0,
            'bytes_reclaimable': 0,
            'bytes_reclaimed': 0,
            'errors': 0,
        }), 500

    results = []
    would_delete_count = 0
    deleted_count = 0
    bytes_reclaimable = 0
    bytes_reclaimed = 0
    error_count = 0

    def record(filename, status, reason=None, detail=None):
        results.append({
            'filename': filename,
            'status': status,
            'reason': reason,
            'detail': detail,
        })

    for asset in assets:
        filename = asset.get('filename')
        owner_id = asset.get('owner_id')
        try:
            filepath = helpers._safe_local_upload_path(filename)
            if not filepath:
                record(filename, 'skipped', 'unsafe_name', '登记名不是上传目录内的安全文件名')
                continue

            age_seconds = _media_asset_age_seconds(asset.get('created_at'), filepath)
            if age_seconds is None:
                record(filename, 'skipped', 'unknown_age', '缺少有效的登记时间或文件时间')
                continue
            if age_seconds < min_age_seconds:
                record(filename, 'skipped', 'too_new', f'age_seconds={int(age_seconds)}')
                continue

            # 只有明确返回 False 才允许删除；True 或查询异常都保留文件。
            try:
                referenced = store.media_is_referenced(filename)
            except Exception as exc:
                error_count += 1
                record(filename, 'error', 'reference_check_failed', str(exc))
                continue
            if referenced is not False:
                record(filename, 'skipped', 'referenced', '媒体仍被记录或分享引用')
                continue

            thumb_path = helpers._thumbnail_cache_path(filename)
            original_size = 0
            thumbnail_size = 0
            try:
                if os.path.isfile(filepath):
                    original_size = os.path.getsize(filepath)
                if thumb_path and os.path.isfile(thumb_path):
                    thumbnail_size = os.path.getsize(thumb_path)
            except OSError:
                pass
            asset_bytes = original_size + thumbnail_size

            would_delete_count += 1
            bytes_reclaimable += asset_bytes

            if dry_run:
                record(filename, 'would_delete', None, f'bytes={asset_bytes}')
                continue

            # 列表生成到真正删除之间可能新增引用，删除前立即复查一次。
            try:
                recheck = store.media_is_referenced(filename)
            except Exception as exc:
                error_count += 1
                record(filename, 'error', 'reference_check_failed', str(exc))
                continue
            if recheck is not False:
                record(filename, 'skipped', 'referenced', '删除前复查发现仍被引用')
                continue

            original_missing = not os.path.isfile(filepath)
            if not original_missing:
                try:
                    os.remove(filepath)
                except OSError as exc:
                    error_count += 1
                    record(filename, 'error', 'delete_failed', str(exc))
                    continue
            helpers._delete_cached_thumbnail(filename)
            bytes_reclaimed += asset_bytes

            try:
                if not owner_id:
                    raise ValueError('媒体登记缺少 owner_id')
                store.unregister_media_asset(filename, owner_id)
            except Exception as exc:
                error_count += 1
                record(filename, 'error', 'unregister_failed', str(exc))
                continue

            deleted_count += 1
            record(
                filename, 'deleted',
                'missing_original' if original_missing else None,
                f'bytes={asset_bytes}',
            )
        except Exception as exc:
            error_count += 1
            record(filename, 'error', 'unexpected_error', str(exc))

    return jsonify({
        'success': True,
        'dry_run': dry_run,
        'min_age_days': min_age_days,
        'candidates': len(assets),
        'results': results,
        'would_delete_count': would_delete_count,
        'deleted_count': deleted_count,
        'bytes_reclaimable': bytes_reclaimable,
        'bytes_reclaimed': bytes_reclaimed,
        'errors': error_count,
    })
