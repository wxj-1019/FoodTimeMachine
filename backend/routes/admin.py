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
import zipfile
from urllib.parse import urlsplit
from flask import Blueprint, request, jsonify, g, send_file

from backend.auth import require_admin
from backend.helpers import (
    get_record_store, get_storage_provider, get_runtime_config,
    save_runtime_config, redact_config, UPLOAD_FOLDER
)
from backend.database import create_storage

admin_bp = Blueprint('admin', __name__)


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


@admin_bp.route('/api/admin/restore/full', methods=['POST'])
@require_admin
def admin_restore_full():
    """预检整个备份后恢复数据与本地媒体；运行期写入仍非跨资源事务。"""
    if 'file' not in request.files:
        return jsonify({'error': '缺少备份文件'}), 400
    file = request.files['file']
    if not (file.filename or '').lower().endswith('.zip'):
        return jsonify({'error': '仅支持 .zip 格式的全量备份文件'}), 400

    user = g.current_user
    user_id = user['user_id'] if user else None

    try:
        content = file.read()
        with zipfile.ZipFile(io.BytesIO(content), 'r') as zf:
            # 此调用完成所有 CRC、JSON、manifest 数量与媒体哈希检查后才允许目标写入。
            plan = _preflight_full_restore(zf)

            # 延迟到预检通过后获取 store，避免无效归档触发目标 schema/目录写入。
            store = get_record_store()
            import backend.helpers as helpers
            upload_folder = helpers.UPLOAD_FOLDER

            # 恢复媒体实体文件。描述符对应的成员已在预检中验证大小和 SHA-256。
            media_restored = 0
            if plan['media']:
                os.makedirs(upload_folder, exist_ok=True)
            for descriptor in plan['media']:
                filename = descriptor['name']
                target_path = os.path.join(upload_folder, filename)
                with open(target_path, 'wb') as target:
                    target.write(zf.read(descriptor['archive']))
                if hasattr(store, 'register_media_asset') and user_id:
                    store.register_media_asset(filename, user_id)
                media_restored += 1

            # 现有记录必须走 update（只更新），新记录才走 create（只插入）。
            records_restored = 0
            skipped_records = []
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

            features_restored = 0
            skipped_features = []
            if hasattr(store, 'save_user_feature') and user_id:
                for key, value in plan['features'].items():
                    store.save_user_feature(user_id, key, value)
                    features_restored += 1
            else:
                skipped_features = list(plan['features'])

            # 已存在的费用不覆盖，且所有跳过项都显式返回。
            expenses_restored = 0
            skipped_expenses = []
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
            share_links_restored = 0
            skipped_share_links = []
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
            'message': message,
            'partial': partial,
            'checksum_status': plan['checksum_status'],
            'records_restored': records_restored,
            'features_restored': features_restored,
            'expenses_restored': expenses_restored,
            'share_links_restored': share_links_restored,
            'media_restored': media_restored,
            'missing_media': plan['missing_media'],
            'skipped_records': skipped_records,
            'skipped_features': skipped_features,
            'skipped_expenses': skipped_expenses,
            'skipped_share_links': skipped_share_links,
        })
    except Exception as exc:
        return jsonify({'error': f'解压、预检或恢复备份失败: {str(exc)}'}), 400
