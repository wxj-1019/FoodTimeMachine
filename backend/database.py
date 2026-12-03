"""
足迹 - 数据库模型和接口
支持多种数据库：SQLite（本地）、PostgreSQL、MySQL
支持多种云存储：阿里云OSS、腾讯云COS、七牛云、AWS S3、Google Cloud、Azure Blob
"""

import os
import json
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Optional, List, Dict, Any

RUNTIME_CONFIG_FILE = os.environ.get(
    'FOOTPRINT_CONFIG_FILE',
    os.path.join(os.path.dirname(__file__), 'runtime_config.json')
)
RUNTIME_SECRETS_FILE = os.environ.get(
    'FOOTPRINT_SECRETS_FILE',
    os.path.join(os.path.dirname(RUNTIME_CONFIG_FILE), 'runtime_secrets.json')
)

# ========== 数据库配置 ==========
DB_CONFIG = {
    'type': os.environ.get('DB_TYPE', 'sqlite'),  # sqlite, postgres, json
    'host': os.environ.get('DB_HOST', 'localhost'),
    'port': int(os.environ.get('DB_PORT', 5432)),
    'name': os.environ.get('DB_NAME', os.path.join(os.path.dirname(__file__), 'footprint.db')),
    'user': os.environ.get('DB_USER', ''),
    'password': os.environ.get('DB_PASSWORD', ''),
    'connect_timeout': int(os.environ.get('DB_CONNECT_TIMEOUT', '10')),
    'sslmode': os.environ.get('DB_SSLMODE', 'prefer'),
}


# ========== 记录存储 ==========
class RecordConflictError(Exception):
    """批量写入中的记录冲突；携带与单条写入一致的冲突结果。"""

    def __init__(self, record: Dict[str, Any]):
        super().__init__('记录写入冲突')
        self.record = record


def _owner_conflict_result() -> Dict[str, Any]:
    """A cross-owner ID conflict deliberately contains no stored record data."""
    return {'_conflict': True, '_owner_conflict': True}


def _already_exists_result(current: Dict[str, Any]) -> Dict[str, Any]:
    return {
        '_already_exists': True,
        '_current_revision': current.get('revision') or 1,
        '_current_record': current,
    }


def _revision_conflict_result(record: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    conflict = dict(record)
    conflict.update({
        '_conflict': True,
        '_current_revision': current.get('revision') or 1,
        '_current_record': current,
    })
    return conflict


def _pagination_bounds(page, per_page) -> tuple:
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(per_page)
    except (TypeError, ValueError):
        per_page = 20
    return max(page, 1), max(1, min(per_page, 100))


def _pagination_result(items: list, total: int, page: int, per_page: int) -> dict:
    total_pages = (total + per_page - 1) // per_page if total > 0 else 1
    return {
        'items': items,
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total': total,
            'total_pages': total_pages,
            'has_next': page < total_pages,
            'has_prev': page > 1,
        },
    }


def _escaped_like_pattern(keyword: str) -> str:
    """Case-insensitive literal substring pattern; user wildcards stay literal."""
    escaped = keyword.lower().replace('!', '!!').replace('%', '!%').replace('_', '!_')
    return f'%{escaped}%'


def _safe_share_filename(filename) -> Optional[str]:
    if not isinstance(filename, str) or not filename:
        return None
    if filename != os.path.basename(filename) or filename in ('.', '..'):
        return None
    if '?' in filename or '#' in filename or '\x00' in filename:
        return None
    return filename


def _image_matches_filename(image, filename: str) -> bool:
    """Match a complete local image element, ignoring only a legacy query string."""
    if not isinstance(image, str):
        return False
    return image.split('?', 1)[0] == f'/uploads/{filename}'


def _metadata_uses_cloud_object(metadata, provider: str, key: str) -> bool:
    """精确判断某条记录的 metadata.images 是否仍引用指定云对象。"""
    if not provider or not key or not isinstance(metadata, dict):
        return False
    images = metadata.get('images')
    if not isinstance(images, list):
        return False
    for entry in images:
        if not isinstance(entry, dict):
            continue
        if (entry.get('storage_provider') or 'local') != provider:
            continue
        if key in (entry.get('storage_key'), entry.get('filename')):
            return True
    return False


def _metadata_references_local_filename(metadata, filename: str) -> bool:
    """metadata.images 中是否有一条本地存储条目精确引用该文件名。"""
    if not isinstance(metadata, dict):
        return False
    meta_images = metadata.get('images')
    if not isinstance(meta_images, list):
        return False
    for image_meta in meta_images:
        if not isinstance(image_meta, dict):
            continue
        # 未注明 provider 的条目视为本地文件，与资源清理的判定保持一致。
        if (image_meta.get('storage_provider') or 'local') != 'local':
            continue
        if image_meta.get('filename') == filename or image_meta.get('storage_key') == filename:
            return True
    return False


def _record_references_local_media(record, filename: str) -> bool:
    """记录是否引用了某个本地上传文件。

    与 share_contains_media 使用同一套 images 匹配规则（精确的 /uploads/<name> 元素，
    外加旧版 ?query 后缀），另外认 metadata.images[] 中本地存储条目的 filename / storage_key。
    """
    images = record.get('images')
    if isinstance(images, list):
        if any(_image_matches_filename(image, filename) for image in images):
            return True

    return _metadata_references_local_filename(record.get('metadata'), filename)


class RecordStore:
    """记录存储接口，供 Flask API 使用。"""

    def list(self, mode: str = None, owner_id: str = None) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def list_paginated(self, owner_id: str, mode: str = None, keyword: str = None,
                       year: int = None, page: int = 1, per_page: int = 20) -> dict:
        raise NotImplementedError

    def count_records(self, owner_id: str) -> int:
        raise NotImplementedError

    def share_contains_media(self, owner_id: str, filename: str, mode: str = None,
                             high_score_only: bool = False) -> bool:
        raise NotImplementedError

    def media_is_referenced(self, filename: str) -> bool:
        """任意属主的任意记录是否仍引用该本地上传文件（不依赖 media_assets 登记）。"""
        raise NotImplementedError

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        raise NotImplementedError

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def delete(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def replace_records(self, records: List[Dict[str, Any]], owner_id: str = None) -> tuple:
        """原子替换一个属主的记录，返回（保存后的记录，被删除的旧记录）。"""
        raise NotImplementedError

    # ---- Expenses ----
    def list_expenses(self, record_id: str = None, owner_id: str = None) -> list:
        raise NotImplementedError

    def create_expense(self, expense: dict, owner_id: str = None) -> dict:
        raise NotImplementedError

    def update_expense(self, expense_id: str, expense: dict, owner_id: str = None) -> Optional[dict]:
        raise NotImplementedError

    def delete_expense(self, expense_id: str, owner_id: str = None) -> Optional[dict]:
        raise NotImplementedError

    def get_expense_stats(self, owner_id: str = None) -> dict:
        raise NotImplementedError

    def health(self) -> bool:
        """廉价的存储连通性检查，供 /api/health 探针使用。"""
        return True

    # ---- Users ----
    def create_user(self, user_id: str, username: str, password_hash: str, expires_at: str = None) -> dict:
        raise NotImplementedError

    def get_user_by_username(self, username: str) -> Optional[dict]:
        raise NotImplementedError

    def get_user_by_id(self, user_id: str) -> Optional[dict]:
        raise NotImplementedError

    def update_user_password(self, user_id: str, password_hash: str) -> None:
        """更新用户密码哈希（修改密码）。"""
        raise NotImplementedError

    def bump_token_version(self, user_id: str) -> int:
        """递增用户 Token 版本，使旧 Token 失效；返回新版本号。"""
        raise NotImplementedError

    def record_login_failure(self, user_id: str, threshold: int, locked_until: str) -> dict:
        """记录一次登录失败；达到阈值时写入锁定截止时间，返回更新后的用户行。"""
        raise NotImplementedError

    def reset_login_failures(self, user_id: str) -> None:
        """登录成功或锁定过期后清零失败计数与锁定时间。"""
        raise NotImplementedError

    def claim_orphan_data(self, user_id: str) -> int:
        """把无主（旧版本导入）的数据归给指定用户，返回归属的条数。"""
        raise NotImplementedError

    def count_media_assets(self, owner_id: str) -> int:
        """统计某个用户已登记的媒体文件数量（上传配额用）。"""
        raise NotImplementedError

    def list_media_assets(self, owner_id: str = None) -> list:
        """列出媒体登记行（filename/owner_id/created_at），可按属主过滤。"""
        raise NotImplementedError

    def list_users(self) -> list:
        """列出全部用户（按创建时间升序），用于维护任务与管理员判定。"""
        raise NotImplementedError

    # ---- User Features (Plans, Wishes, Notes, Anniversaries, etc.) ----
    def get_user_features(self, owner_id: str) -> Dict[str, Any]:
        """获取用户的所有扩展特性数据"""
        raise NotImplementedError

    def save_user_feature(self, owner_id: str, feature_key: str, data: Any) -> None:
        """保存用户的单个扩展特性数据"""
        raise NotImplementedError

    def delete_user_feature(self, owner_id: str, feature_key: str) -> None:
        """删除用户的单个扩展特性数据"""
        raise NotImplementedError

    # ---- Couple Space Pairing ----
    # ---- Media Assets Ownership ----
    def register_media_asset(self, filename: str, owner_id: str) -> None:
        """登记媒体文件的属主。"""
        raise NotImplementedError

    def cloud_object_is_referenced(self, provider: str, key: str) -> bool:
        """云存储对象是否仍被任意记录引用（不限属主）。"""
        raise NotImplementedError

    def check_media_access(self, filename: str, user_id: str) -> bool:
        """检查用户对媒体文件的访问授权。"""
        raise NotImplementedError

    def unregister_media_asset(self, filename: str, owner_id: str) -> None:
        """仅当登记属主一致时注销媒体文件登记（释放上传配额）。"""
        raise NotImplementedError

    # ---- Share Links (只读分享) ----
    def create_share_link(self, owner_id: str, token: str, mode_filter: str = 'all',
                          high_score_only: bool = False, password_hash: str = None,
                          expires_at: str = None) -> dict:
        raise NotImplementedError

    def get_share_link(self, token: str) -> Optional[dict]:
        raise NotImplementedError

    def list_share_links(self, owner_id: str) -> list:
        raise NotImplementedError

    def revoke_share_link(self, token: str, owner_id: str) -> bool:
        raise NotImplementedError

    def record_share_password_failure(self, token: str, threshold: int, locked_until: str) -> dict:
        """记录一次分享密码错误；达到阈值时写入锁定截止时间，返回更新后的链接。"""
        raise NotImplementedError

    def reset_share_password_failures(self, token: str) -> None:
        """分享密码校验成功或锁定过期后清零失败计数。"""
        raise NotImplementedError


def _env_admin_usernames() -> set:
    """环境变量 ADMIN_USERNAMES 指定的管理员用户名集合（逗号分隔）。"""
    raw = os.environ.get('ADMIN_USERNAMES', '')
    return {n.strip() for n in raw.split(',') if n.strip()}


def _atomic_json_write(filepath: str, data: Any):
    """安全原子化写入 JSON 文件（写入临时文件 -> fsync 刷盘 -> 平台级原子重命名），避免进程意外退出导致文件损坏。"""
    dirname = os.path.dirname(filepath)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    temp_file = f"{filepath}.tmp.{uuid.uuid4().hex}"
    try:
        with open(temp_file, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_file, filepath)
    finally:
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except OSError:
                pass


_JSON_FILE_LOCKS = {}
_JSON_FILE_LOCKS_GUARD = threading.Lock()


class JsonRecordStore(RecordStore):
    """向后兼容的 JSON 文件存储。"""

    def __init__(self, metadata_file: str):
        self.metadata_file = metadata_file
        base_dir = os.path.dirname(metadata_file)
        os.makedirs(base_dir, exist_ok=True)
        self.users_file = os.path.join(base_dir, 'users.json')
        self.expenses_file = os.path.join(base_dir, 'expenses.json')
        self.features_file = os.path.join(base_dir, 'features.json')
        self.record_lock_file = f'{metadata_file}.lock'
        lock_key = os.path.normcase(os.path.abspath(self.record_lock_file))
        with _JSON_FILE_LOCKS_GUARD:
            self._record_thread_lock = _JSON_FILE_LOCKS.setdefault(lock_key, threading.RLock())

    @contextmanager
    def _record_write_lock(self):
        """Serialize JSON read/modify/write sequences across threads and processes."""
        with self._record_thread_lock:
            with open(self.record_lock_file, 'a+b') as lock_file:
                lock_file.seek(0, os.SEEK_END)
                if lock_file.tell() == 0:
                    lock_file.write(b'\0')
                    lock_file.flush()
                lock_file.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    while True:
                        try:
                            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                            break
                        except OSError:
                            time.sleep(0.05)
                else:
                    import fcntl
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _load(self) -> List[Dict[str, Any]]:
        if os.path.exists(self.metadata_file):
            with open(self.metadata_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        return []

    def _save(self, records: List[Dict[str, Any]]):
        _atomic_json_write(self.metadata_file, records)

    def _load_users(self) -> list:
        if os.path.exists(self.users_file):
            with open(self.users_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        return []

    def _save_users(self, users: list):
        _atomic_json_write(self.users_file, users)

    def _load_expenses(self) -> list:
        if os.path.exists(self.expenses_file):
            with open(self.expenses_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        return []

    def _save_expenses(self, expenses: list):
        _atomic_json_write(self.expenses_file, expenses)

    def list(self, mode: str = None, owner_id: str = None) -> List[Dict[str, Any]]:
        records = self._load()
        if owner_id:
            records = [r for r in records if r.get('owner_id') == owner_id]
        if mode:
            records = [r for r in records if r.get('mode') == mode]
        return records

    def list_paginated(self, owner_id: str, mode: str = None, keyword: str = None,
                       year: int = None, page: int = 1, per_page: int = 20) -> dict:
        page, per_page = _pagination_bounds(page, per_page)
        owner = owner_id or ''
        records = [r for r in self._load() if (r.get('owner_id') or '') == owner]
        if mode:
            records = [r for r in records if r.get('mode') == mode]
        if keyword:
            needle = keyword.lower()
            records = [
                r for r in records
                if needle in ''.join(str(r.get(field) or '') for field in (
                    'title', 'description', 'location',
                )).lower()
            ]
        if year:
            records = [r for r in records if str(r.get('date') or '').startswith(str(year))]

        # Python 的稳定排序从最后的排序键开始执行，空值始终排在非空值之后。
        records.sort(key=lambda r: str(r.get('id') or ''), reverse=True)
        records.sort(key=lambda r: (
            (r.get('createdAt') if r.get('createdAt') is not None else r.get('created_at')) is not None,
            str(r.get('createdAt') if r.get('createdAt') is not None else r.get('created_at') or ''),
        ), reverse=True)
        records.sort(key=lambda r: (r.get('date') is not None, str(r.get('date') or '')), reverse=True)

        total = len(records)
        start = (page - 1) * per_page
        return _pagination_result(records[start:start + per_page], total, page, per_page)

    def count_records(self, owner_id: str) -> int:
        owner = owner_id or ''
        return sum(1 for r in self._load() if (r.get('owner_id') or '') == owner)

    def share_contains_media(self, owner_id: str, filename: str, mode: str = None,
                             high_score_only: bool = False) -> bool:
        filename = _safe_share_filename(filename)
        if not owner_id or not filename:
            return False
        records = self.list(mode=None if mode == 'all' else mode, owner_id=owner_id)
        for record in records:
            if high_score_only and (record.get('rating') or 0) < 4:
                continue
            if any(_image_matches_filename(image, filename) for image in (record.get('images') or [])):
                return True
        return False

    def media_is_referenced(self, filename: str) -> bool:
        filename = _safe_share_filename(filename)
        if not filename:
            return False
        return any(_record_references_local_media(record, filename) for record in self._load())

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        records = self._load()
        if owner_id:
            records = [r for r in records if r.get('owner_id') == owner_id]
        return next((r for r in records if r.get('id') == record_id), None)

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        with self._record_write_lock():
            records = self._load()
            owner = owner_id or record.get('owner_id') or ''
            existing = next((item for item in records if item.get('id') == record.get('id')), None)
            if existing is not None:
                if (existing.get('owner_id') or '') != owner:
                    return _owner_conflict_result()
                return _already_exists_result(existing)

            created = dict(record)
            if owner_id:
                created['owner_id'] = owner_id
            created['revision'] = 1
            records.insert(0, created)
            self._save(records)
            return created

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._record_write_lock():
            records = self._load()
            for i, existing in enumerate(records):
                if existing.get('id') == record_id and (not owner_id or existing.get('owner_id') == owner_id):
                    current_rev = existing.get('revision') or 1
                    expected_rev = record.get('revision')
                    if expected_rev is not None and (
                        type(expected_rev) is not int or expected_rev != current_rev
                    ):
                        return _revision_conflict_result(record, existing)
                    updated = dict(record)
                    updated['id'] = record_id
                    if owner_id:
                        updated['owner_id'] = owner_id
                    updated['revision'] = current_rev + 1
                    records[i] = updated
                    self._save(records)
                    return updated
            return None

    def delete(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._record_write_lock():
            records = self._load()
            record = next(
                (r for r in records if r.get('id') == record_id and (not owner_id or r.get('owner_id') == owner_id)),
                None
            )
            if not record:
                return None
            self._save([r for r in records if r.get('id') != record_id])
            return record

    def replace_records(self, records: List[Dict[str, Any]], owner_id: str = None) -> tuple:
        """一次计算差异并保存，其他属主的记录原样保留。"""
        with self._record_write_lock():
            return self._replace_records(records, owner_id)

    def _replace_records(self, records: List[Dict[str, Any]], owner_id: str = None) -> tuple:
        owner = owner_id or ''
        existing_records = self._load()
        incoming_ids = {record.get('id') for record in records}
        removed = [
            record for record in existing_records
            if (record.get('owner_id') or '') == owner and record.get('id') not in incoming_ids
        ]
        replaced = [
            record for record in existing_records
            if (record.get('owner_id') or '') != owner or record.get('id') in incoming_ids
        ]
        saved = []

        for incoming in records:
            record = dict(incoming)
            if owner_id:
                record['owner_id'] = owner_id
            existing_index = next(
                (i for i, item in enumerate(replaced) if item.get('id') == record.get('id')),
                None,
            )
            if existing_index is None:
                # 与 SQL 存储一致：新导入的记录从版本 1 开始
                record['revision'] = 1
                replaced.insert(0, record)
                saved.append(record)
                continue

            existing = replaced[existing_index]
            stored_owner = existing.get('owner_id') or ''
            current_rev = existing.get('revision', 1)
            if stored_owner and stored_owner != owner:
                conflict = dict(record)
                conflict['_conflict'] = True
                conflict['_current_revision'] = current_rev
                conflict['_owner_conflict'] = True
                raise RecordConflictError(conflict)

            expected_rev = record.get('revision')
            if expected_rev is not None and (type(expected_rev) is not int or expected_rev != current_rev):
                conflict = dict(record)
                conflict['_conflict'] = True
                conflict['_current_revision'] = current_rev
                raise RecordConflictError(conflict)

            record['revision'] = current_rev + 1
            replaced[existing_index] = record
            saved.append(record)

        self._save(replaced)
        return saved, removed

    # ---- Expenses ----
    def list_expenses(self, record_id: str = None, owner_id: str = None) -> list:
        expenses = self._load_expenses()
        if owner_id:
            expenses = [e for e in expenses if e.get('owner_id') == owner_id]
        if record_id:
            expenses = [e for e in expenses if e.get('record_id') == record_id]
        return expenses

    def create_expense(self, expense: dict, owner_id: str = None) -> dict:
        expense = dict(expense)
        if owner_id:
            expense['owner_id'] = owner_id
        with self._record_write_lock():
            expenses = self._load_expenses()
            expenses.insert(0, expense)
            self._save_expenses(expenses)
        return expense

    def update_expense(self, expense_id: str, expense: dict, owner_id: str = None) -> Optional[dict]:
        with self._record_write_lock():
            expenses = self._load_expenses()
            for i, existing in enumerate(expenses):
                if existing.get('id') == expense_id and (not owner_id or existing.get('owner_id') == owner_id):
                    expense = dict(expense)
                    if owner_id:
                        expense['owner_id'] = owner_id
                    expenses[i] = expense
                    self._save_expenses(expenses)
                    return expense
        return None

    def delete_expense(self, expense_id: str, owner_id: str = None) -> Optional[dict]:
        with self._record_write_lock():
            expenses = self._load_expenses()
            expense = next(
                (e for e in expenses if e.get('id') == expense_id and (not owner_id or e.get('owner_id') == owner_id)),
                None
            )
            if not expense:
                return None
            self._save_expenses([e for e in expenses if e.get('id') != expense_id])
            return expense

    def get_expense_stats(self, owner_id: str = None) -> dict:
        expenses = self._load_expenses()
        if owner_id:
            expenses = [e for e in expenses if e.get('owner_id') == owner_id]
        by_category = {}
        by_mode = {}
        total_amount = 0.0
        for e in expenses:
            amount = float(e.get('amount') or 0)
            total_amount += amount
            cat = e.get('category', '其他')
            if cat not in by_category:
                by_category[cat] = {'count': 0, 'amount': 0.0}
            by_category[cat]['count'] += 1
            by_category[cat]['amount'] += amount

            mode = e.get('mode', 'travel')
            if mode not in by_mode:
                by_mode[mode] = {'count': 0, 'amount': 0.0}
            by_mode[mode]['count'] += 1
            by_mode[mode]['amount'] += amount

        return {
            'total_count': len(expenses),
            'total_amount': total_amount,
            'by_category': [{'category': k, 'count': v['count'], 'amount': v['amount']} for k, v in by_category.items()],
            'by_mode': [{'mode': k, 'count': v['count'], 'amount': v['amount']} for k, v in by_mode.items()],
        }

    # ---- Users ----
    def create_user(self, user_id: str, username: str, password_hash: str, expires_at: str = None) -> dict:
        created_at = datetime.now().isoformat()
        users = self._load_users()
        # 首个注册用户或 ADMIN_USERNAMES 指定用户名为管理员
        is_admin = 1 if (not users or username in _env_admin_usernames()) else 0
        user = {
            'id': user_id,
            'username': username,
            'password_hash': password_hash,
            'created_at': created_at,
            'expires_at': expires_at,
            'is_admin': is_admin,
            'token_version': 0,
            'failed_login_attempts': 0,
            'locked_until': None,
        }
        if not users:
            self.claim_orphan_data(user_id)
        users.append(user)
        self._save_users(users)
        return user

    @staticmethod
    def _normalize_user(user):
        if user is not None:
            user.setdefault('token_version', 0)
            user.setdefault('failed_login_attempts', 0)
            user.setdefault('locked_until', None)
        return user

    def get_user_by_username(self, username: str) -> Optional[dict]:
        return self._normalize_user(next((u for u in self._load_users() if u.get('username') == username), None))

    def get_user_by_id(self, user_id: str) -> Optional[dict]:
        return self._normalize_user(next((u for u in self._load_users() if u.get('id') == user_id), None))

    def update_user_password(self, user_id: str, password_hash: str) -> None:
        with self._record_write_lock():
            users = self._load_users()
            for user in users:
                if user.get('id') == user_id:
                    user['password_hash'] = password_hash
            self._save_users(users)

    def bump_token_version(self, user_id: str) -> int:
        with self._record_write_lock():
            users = self._load_users()
            for user in users:
                if user.get('id') == user_id:
                    user['token_version'] = int(user.get('token_version') or 0) + 1
                    self._save_users(users)
                    return user['token_version']
            self._save_users(users)
            return 0

    def record_login_failure(self, user_id: str, threshold: int, locked_until: str) -> dict:
        with self._record_write_lock():
            users = self._load_users()
            for user in users:
                if user.get('id') == user_id:
                    attempts = int(user.get('failed_login_attempts') or 0) + 1
                    user['failed_login_attempts'] = attempts
                    if attempts >= int(threshold):
                        user['locked_until'] = locked_until
                    self._save_users(users)
                    return dict(user)
        return {}

    def reset_login_failures(self, user_id: str) -> None:
        with self._record_write_lock():
            users = self._load_users()
            changed = False
            for user in users:
                if user.get('id') == user_id:
                    user['failed_login_attempts'] = 0
                    user['locked_until'] = None
                    changed = True
            if changed:
                self._save_users(users)

    def claim_orphan_data(self, user_id: str) -> int:
        """把无主（旧版本导入）的记录与费用归给指定用户，返回归属条数。"""
        claimed = 0
        with self._record_write_lock():
            records = self._load()
            changed = False
            for r in records:
                if not r.get('owner_id'):
                    r['owner_id'] = user_id
                    changed = True
                    claimed += 1
            if changed:
                self._save(records)
            expenses = self._load_expenses()
            changed = False
            for e in expenses:
                if not e.get('owner_id'):
                    e['owner_id'] = user_id
                    changed = True
                    claimed += 1
            if changed:
                self._save_expenses(expenses)
        return claimed

    def list_users(self) -> list:
        return list(self._load_users())

    def _load_features(self) -> dict:
        if os.path.exists(self.features_file):
            try:
                with open(self.features_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except (OSError, json.JSONDecodeError):
                return {}
        return {}

    def _save_features(self, features: dict):
        _atomic_json_write(self.features_file, features)

    def health(self) -> bool:
        try:
            return os.access(os.path.dirname(self.metadata_file) or '.', os.W_OK)
        except OSError:
            return False

    def count_media_assets(self, owner_id: str) -> int:
        assets = self._load_media_assets()
        return sum(1 for meta in assets.values() if meta.get('owner_id') == owner_id)

    def list_media_assets(self, owner_id: str = None) -> list:
        rows = []
        for filename, meta in self._load_media_assets().items():
            row_owner = meta.get('owner_id') if isinstance(meta, dict) else None
            if owner_id is not None and row_owner != owner_id:
                continue
            rows.append({
                'filename': filename,
                'owner_id': row_owner,
                'created_at': meta.get('created_at') if isinstance(meta, dict) else None,
            })
        rows.sort(key=lambda row: (row.get('created_at') or '', row['filename']))
        return rows

    def get_user_features(self, owner_id: str) -> Dict[str, Any]:
        return self._load_features().get(owner_id, {})

    def save_user_feature(self, owner_id: str, feature_key: str, data: Any) -> None:
        with self._record_write_lock():
            features = self._load_features()
            features.setdefault(owner_id, {})[feature_key] = data
            self._save_features(features)

    def delete_user_feature(self, owner_id: str, feature_key: str) -> None:
        with self._record_write_lock():
            features = self._load_features()
            if owner_id in features and feature_key in features[owner_id]:
                del features[owner_id][feature_key]
                self._save_features(features)

    def _load_share_links(self) -> list:
        links_file = os.path.join(os.path.dirname(self.metadata_file), 'share_links.json')
        if os.path.exists(links_file):
            try:
                with open(links_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def _save_share_links(self, links: list):
        links_file = os.path.join(os.path.dirname(self.metadata_file), 'share_links.json')
        _atomic_json_write(links_file, links)

    @staticmethod
    def _normalize_share_link(link):
        if link is not None:
            link.setdefault('failed_attempts', 0)
            link.setdefault('locked_until', None)
        return link

    def create_share_link(self, owner_id: str, token: str, mode_filter: str = 'all',
                          high_score_only: bool = False, password_hash: str = None,
                          expires_at: str = None) -> dict:
        with self._record_write_lock():
            links = [l for l in self._load_share_links() if l.get('token') != token]
            item = {
                'token': token,
                'owner_id': owner_id,
                'mode_filter': mode_filter or 'all',
                'high_score_only': bool(high_score_only),
                'password_hash': password_hash,
                'revoked': False,
                'failed_attempts': 0,
                'locked_until': None,
                'created_at': datetime.now().isoformat(),
                'expires_at': expires_at
            }
            links.append(item)
            self._save_share_links(links)
        return item

    def get_share_link(self, token: str) -> Optional[dict]:
        for l in self._load_share_links():
            if l.get('token') == token:
                return self._normalize_share_link(l)
        return None

    def list_share_links(self, owner_id: str) -> list:
        links = [self._normalize_share_link(l) for l in self._load_share_links()
                 if l.get('owner_id') == owner_id and not l.get('revoked')]
        links.sort(key=lambda l: l.get('created_at', ''), reverse=True)
        return links

    def revoke_share_link(self, token: str, owner_id: str) -> bool:
        with self._record_write_lock():
            links = self._load_share_links()
            found = False
            for l in links:
                if l.get('token') == token and l.get('owner_id') == owner_id:
                    l['revoked'] = True
                    found = True
            if found:
                self._save_share_links(links)
        return found

    def record_share_password_failure(self, token: str, threshold: int, locked_until: str) -> dict:
        with self._record_write_lock():
            links = self._load_share_links()
            for link in links:
                if link.get('token') == token:
                    attempts = int(link.get('failed_attempts') or 0) + 1
                    link['failed_attempts'] = attempts
                    if attempts >= int(threshold):
                        link['locked_until'] = locked_until
                    self._save_share_links(links)
                    return dict(link)
        return {}

    def reset_share_password_failures(self, token: str) -> None:
        with self._record_write_lock():
            links = self._load_share_links()
            changed = False
            for link in links:
                if link.get('token') == token:
                    link['failed_attempts'] = 0
                    link['locked_until'] = None
                    changed = True
            if changed:
                self._save_share_links(links)

    def _get_media_assets_file(self) -> str:
        return os.path.join(os.path.dirname(self.metadata_file), 'media_assets.json')

    def _load_media_assets(self) -> dict:
        path = self._get_media_assets_file()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_media_assets(self, data: dict):
        _atomic_json_write(self._get_media_assets_file(), data)

    def register_media_asset(self, filename: str, owner_id: str) -> None:
        if not filename or not owner_id:
            return
        filename = os.path.basename(filename)
        with self._record_write_lock():
            assets = self._load_media_assets()
            assets[filename] = {
                'owner_id': owner_id,
                'created_at': datetime.now().isoformat()
            }
            self._save_media_assets(assets)

    def cloud_object_is_referenced(self, provider: str, key: str) -> bool:
        if not provider or not key:
            return False
        return any(_metadata_uses_cloud_object(record.get('metadata'), provider, key)
                   for record in self._load())

    def check_media_access(self, filename: str, user_id: str) -> bool:
        if not filename or not user_id:
            return False
        filename = os.path.basename(filename)
        assets = self._load_media_assets()
        if filename in assets:
            return assets[filename].get('owner_id') == user_id

        users = self._load_users()
        if not users:
            return True

        records = self._load()
        for r in records:
            if r.get('owner_id') != user_id:
                continue
            images = r.get('images')
            if isinstance(images, list) and any(
                _image_matches_filename(image, filename) for image in images
            ):
                return True
            if _metadata_references_local_filename(r.get('metadata'), filename):
                return True
        return False

    def unregister_media_asset(self, filename: str, owner_id: str) -> None:
        if not isinstance(filename, str) or not filename or not owner_id:
            return
        filename = os.path.basename(filename)
        with self._record_write_lock():
            assets = self._load_media_assets()
            registered = assets.get(filename)
            if registered is None or registered.get('owner_id') != owner_id:
                return
            del assets[filename]
            self._save_media_assets(assets)


class SQLiteRecordStore(RecordStore):
    """SQLite 记录存储，归一化模式，支持用户和费用管理。"""

    def __init__(self, db_path: str, metadata_file: str = None):
        import sqlite3
        self.sqlite3 = sqlite3
        self.db_path = db_path
        self.metadata_file = metadata_file
        self._local = threading.local()
        db_dir = os.path.dirname(os.path.abspath(db_path))
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self._init_tables()
        self._migrate_json_once()

    def _connect(self):
        """Get or create a connection for the current thread."""
        if not hasattr(self._local, 'conn') or self._local.conn is None:
            conn = self.sqlite3.connect(self.db_path)
            conn.row_factory = self.sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return self._local.conn

    def close(self):
        """Close the current thread's connection."""
        if hasattr(self._local, 'conn') and self._local.conn:
            self._local.conn.close()
            self._local.conn = None

    def health(self) -> bool:
        try:
            with self._connect() as conn:
                conn.execute('SELECT 1').fetchone()
            return True
        except Exception:
            return False

    # ---- Migration from old payload schema ----
    def _migrate_from_payload(self):
        """Migrate from old payload-based schema to normalized schema."""
        if not os.path.exists(self.db_path):
            return
        conn = None
        try:
            conn = self.sqlite3.connect(self.db_path, isolation_level=None)
            conn.row_factory = self.sqlite3.Row
            columns = [row[1] for row in conn.execute("PRAGMA table_info(records)").fetchall()]
            if 'payload' not in columns:
                conn.close()
                return
            rows = conn.execute("SELECT id, payload FROM records").fetchall()
            if not rows:
                conn.execute("DROP TABLE IF EXISTS records")
                conn.close()
                return
            records_data = []
            for row in rows:
                payload = json.loads(row[1])
                records_data.append((
                    row[0],
                    payload.get('mode', 'travel'),
                    payload.get('title', ''),
                    payload.get('description', ''),
                    payload.get('location'),
                    payload.get('latitude'),
                    payload.get('longitude'),
                    payload.get('date'),
                    payload.get('rating'),
                    payload.get('price'),
                    json.dumps(payload.get('tags', []), ensure_ascii=False),
                    json.dumps(payload.get('metadata', {}), ensure_ascii=False),
                    json.dumps(payload.get('images', []), ensure_ascii=False),
                    payload.get('createdAt') or payload.get('created_at') or datetime.now().isoformat(),
                    payload.get('updatedAt') or payload.get('updated_at')
                ))
            conn.execute("BEGIN TRANSACTION")
            conn.execute("DROP TABLE records")
            conn.execute("""
                CREATE TABLE records (
                    id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    location TEXT,
                    latitude REAL,
                    longitude REAL,
                    date TEXT,
                    rating INTEGER,
                    price REAL,
                    tags TEXT DEFAULT '[]',
                    metadata TEXT DEFAULT '{}',
                    images TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT
                )
            """)
            conn.executemany("""
                INSERT INTO records (id, mode, title, description, location, latitude, longitude, date, rating, price, tags, metadata, images, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, records_data)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_records_mode ON records(mode)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_records_date ON records(date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_records_location ON records(latitude, longitude)")
            conn.commit()
        except Exception:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
        finally:
            if conn:
                conn.close()

    # ---- Table initialization ----
    def _ensure_column(self, conn, table: str, column: str, ddl: str):
        """幂等添加列（旧库迁移用）。"""
        cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")

    def _init_tables(self):
        self._migrate_from_payload()
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    location TEXT,
                    latitude REAL,
                    longitude REAL,
                    date TEXT,
                    rating INTEGER,
                    price REAL,
                    tags TEXT DEFAULT '[]',
                    metadata TEXT DEFAULT '{}',
                    images TEXT DEFAULT '[]',
                    owner_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_records_mode ON records(mode);
                CREATE INDEX IF NOT EXISTS idx_records_date ON records(date);
                CREATE INDEX IF NOT EXISTS idx_records_location ON records(latitude, longitude);
            """)
        self._init_users_table()
        self._init_expenses_table()
        self._init_features_table()
        self._init_share_links_table()

    def _init_users_table(self):
        """Create users table for authentication."""
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    expires_at TEXT,
                    token_version INTEGER NOT NULL DEFAULT 0,
                    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until TEXT,
                    created_at TEXT NOT NULL
                )
            """)

    def _init_expenses_table(self):
        """Create expenses table."""
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id TEXT PRIMARY KEY,
                    record_id TEXT,
                    mode TEXT DEFAULT 'travel',
                    category TEXT DEFAULT '其他',
                    amount REAL NOT NULL,
                    currency TEXT DEFAULT 'CNY',
                    description TEXT DEFAULT '',
                    date TEXT,
                    owner_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (record_id) REFERENCES records(id) ON DELETE SET NULL
                )
            """)
            # 旧库迁移：为已存在的表补充新增列
            self._ensure_column(conn, 'records', 'owner_id', "owner_id TEXT DEFAULT ''")
            self._ensure_column(conn, 'users', 'expires_at', "expires_at TEXT")
            self._ensure_column(conn, 'users', 'partner_id', "partner_id TEXT DEFAULT ''")
            self._ensure_column(conn, 'users', 'couple_space_id', "couple_space_id TEXT DEFAULT ''")
            admin_cols = [row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
            self._ensure_column(conn, 'users', 'is_admin', "is_admin INTEGER DEFAULT 0")
            self._ensure_column(conn, 'users', 'token_version', "token_version INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, 'users', 'failed_login_attempts', "failed_login_attempts INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, 'users', 'locked_until', "locked_until TEXT")
            if 'is_admin' not in admin_cols:
                # 旧库首次引入 is_admin 列：回填最早注册用户为管理员，与新建库规则一致
                conn.execute("""
                    UPDATE users SET is_admin = 1
                    WHERE id = (SELECT id FROM users ORDER BY created_at LIMIT 1)
                """)
            self._ensure_column(conn, 'expenses', 'owner_id', "owner_id TEXT DEFAULT ''")

    def _init_features_table(self):
        """Create user features table for plans, wishes, notes, etc."""
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_features (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    feature_key TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(owner_id, feature_key)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_features_owner ON user_features(owner_id)")

    def _init_share_links_table(self):
        """Create share links table and finish record column migrations."""
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS media_assets (
                    filename TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS share_links (
                    token TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    mode_filter TEXT NOT NULL DEFAULT 'all',
                    high_score_only INTEGER NOT NULL DEFAULT 0,
                    password_hash TEXT,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    failed_attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until TEXT,
                    created_at TEXT NOT NULL,
                    expires_at TEXT
                )
            """)
            # 旧库迁移：为已存在的表补充分享密码锁定列
            self._ensure_column(conn, 'share_links', 'failed_attempts', "failed_attempts INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, 'share_links', 'locked_until', "locked_until TEXT")
            # 旧库迁移：为已存在的 records 表补充 revision 列
            self._ensure_column(conn, 'records', 'revision', "revision INTEGER DEFAULT 1")

    def _migrate_json_once(self):
        if not self.metadata_file or not os.path.exists(self.metadata_file):
            return
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            if count:
                return
        try:
            with open(self.metadata_file, 'r', encoding='utf-8') as f:
                records = json.load(f)
        except (OSError, json.JSONDecodeError):
            return
        for record in records:
            if record.get('id'):
                self.create(record)

    # ---- Record helpers ----
    def _row_to_record(self, row) -> Dict[str, Any]:
        meta = json.loads(row['metadata']) if row['metadata'] else {}
        d = dict(row)
        return {
            'id': row['id'],
            'mode': row['mode'],
            'is_couple': meta.get('is_couple', False) or row['mode'] == 'love',
            'title': row['title'],
            'description': row['description'] or '',
            'location': row['location'],
            'latitude': row['latitude'],
            'longitude': row['longitude'],
            'date': row['date'],
            'rating': row['rating'],
            'price': row['price'],
            'tags': json.loads(row['tags']) if row['tags'] else [],
            'metadata': meta,
            'images': json.loads(row['images']) if row['images'] else [],
            'revision': d.get('revision') or 1,
            'createdAt': row['created_at'],
            'updatedAt': row['updated_at'],
        }

    def _upsert(self, record: Dict[str, Any], owner_id: str = None, conn=None) -> Dict[str, Any]:
        if conn is None:
            with self._connect() as owned_conn:
                return self._upsert(record, owner_id, owned_conn)

        tags = record.get('tags', [])
        metadata = record.get('metadata', {})
        images = record.get('images', [])
        created_at = record.get('createdAt') or record.get('created_at') or datetime.now().isoformat()
        updated_at = record.get('updatedAt') or record.get('updated_at') or datetime.now().isoformat()
        owner = owner_id or record.get('owner_id') or ''

        # 乐观锁版本检查
        existing = None
        if record.get('id'):
            existing_row = conn.execute("SELECT * FROM records WHERE id = ?", (record['id'],)).fetchone()
            if existing_row:
                stored_owner = existing_row['owner_id'] or ''
                if stored_owner and stored_owner != owner:
                    # 跨用户 ID 冲突：与 PostgreSQL 行为对齐，返回冲突而不是覆盖他人记录
                    conflict_rec = dict(record)
                    conflict_rec['_conflict'] = True
                    conflict_rec['_current_revision'] = existing_row['revision'] or 1
                    return conflict_rec
                existing = self._row_to_record(existing_row)

        expected_rev = record.get('revision')
        current_rev = existing.get('revision', 1) if existing else 1
        if existing and expected_rev is not None and (
            type(expected_rev) is not int or expected_rev != current_rev
        ):
            conflict_rec = dict(record)
            conflict_rec['_conflict'] = True
            conflict_rec['_current_revision'] = current_rev
            return conflict_rec

        new_rev = (current_rev + 1) if existing else 1
        record['revision'] = new_rev

        conn.execute("""
            INSERT INTO records (id, mode, title, description, location, latitude, longitude, date, rating, price, tags, metadata, images, owner_id, revision, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                mode=excluded.mode,
                title=excluded.title,
                description=excluded.description,
                location=excluded.location,
                latitude=excluded.latitude,
                longitude=excluded.longitude,
                date=excluded.date,
                rating=excluded.rating,
                price=excluded.price,
                tags=excluded.tags,
                metadata=excluded.metadata,
                images=excluded.images,
                revision=excluded.revision,
                updated_at=excluded.updated_at
        """, (
            record['id'],
            record.get('mode', 'travel'),
            record.get('title', ''),
            record.get('description', ''),
            record.get('location'),
            record.get('latitude'),
            record.get('longitude'),
            record.get('date'),
            record.get('rating'),
            record.get('price'),
            json.dumps(tags, ensure_ascii=False),
            json.dumps(metadata, ensure_ascii=False),
            json.dumps(images, ensure_ascii=False),
            owner,
            new_rev,
            created_at,
            updated_at
        ))
        return record

    # ---- CRUD ----
    def list(self, mode: str = None, owner_id: str = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if mode:
                rows = conn.execute("SELECT * FROM records WHERE mode = ? AND owner_id = ? ORDER BY date DESC, created_at DESC", (mode, owner_id or '')).fetchall()
            else:
                rows = conn.execute("SELECT * FROM records WHERE owner_id = ? ORDER BY date DESC, created_at DESC", (owner_id or '',)).fetchall()
        return [self._row_to_record(row) for row in rows]

    def list_paginated(self, owner_id: str, mode: str = None, keyword: str = None,
                       year: int = None, page: int = 1, per_page: int = 20) -> dict:
        page, per_page = _pagination_bounds(page, per_page)
        where = ['owner_id = ?']
        params = [owner_id or '']
        if mode:
            where.append('mode = ?')
            params.append(mode)
        if keyword:
            where.append("""
                LOWER(COALESCE(title, '') || COALESCE(description, '') || COALESCE(location, ''))
                LIKE ? ESCAPE '!'
            """)
            params.append(_escaped_like_pattern(keyword))
        if year:
            where.append('date LIKE ?')
            params.append(f'{year}%')
        where_sql = ' AND '.join(where)

        with self._connect() as conn:
            total = conn.execute(
                f'SELECT COUNT(*) FROM records WHERE {where_sql}', tuple(params),
            ).fetchone()[0]
            rows = conn.execute(f"""
                SELECT * FROM records WHERE {where_sql}
                ORDER BY date DESC NULLS LAST, created_at DESC NULLS LAST, id DESC
                LIMIT ? OFFSET ?
            """, tuple(params + [per_page, (page - 1) * per_page])).fetchall()
        items = [self._row_to_record(row) for row in rows]
        return _pagination_result(items, int(total), page, per_page)

    def count_records(self, owner_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                'SELECT COUNT(*) FROM records WHERE owner_id = ?', (owner_id or '',),
            ).fetchone()
        return int(row[0]) if row else 0

    def share_contains_media(self, owner_id: str, filename: str, mode: str = None,
                             high_score_only: bool = False) -> bool:
        filename = _safe_share_filename(filename)
        if not owner_id or not filename:
            return False
        where = ['owner_id = ?']
        params = [owner_id]
        if mode and mode != 'all':
            where.append('mode = ?')
            params.append(mode)
        if high_score_only:
            where.append('rating >= 4')
        where_sql = ' AND '.join(where)
        image_path = f'/uploads/{filename}'

        with self._connect() as conn:
            common = conn.execute(f"""
                SELECT EXISTS (
                    SELECT 1 FROM records WHERE {where_sql}
                    AND EXISTS (
                        SELECT 1 FROM json_each(records.images) AS image
                        WHERE image.value = ?
                    )
                )
            """, tuple(params + [image_path])).fetchone()
            if common[0]:
                return True

            legacy = conn.execute(f"""
                SELECT EXISTS (
                    SELECT 1 FROM records WHERE {where_sql}
                    AND EXISTS (
                        SELECT 1 FROM json_each(records.images) AS image
                        WHERE instr(image.value, '?') > 0
                          AND substr(image.value, 1, instr(image.value, '?') - 1) = ?
                    )
                )
            """, tuple(params + [image_path])).fetchone()
            return bool(legacy[0])

    def media_is_referenced(self, filename: str) -> bool:
        filename = _safe_share_filename(filename)
        if not filename:
            return False
        image_path = f'/uploads/{filename}'

        with self._connect() as conn:
            row = conn.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM records AS r
                    WHERE EXISTS (
                        SELECT 1 FROM json_each(r.images) AS image
                        WHERE image.value = ?
                           OR (instr(image.value, '?') > 0
                               AND substr(image.value, 1, instr(image.value, '?') - 1) = ?)
                    ) OR EXISTS (
                        SELECT 1 FROM json_each(r.metadata, '$.images') AS meta
                        WHERE json_type(r.metadata, '$.images') = 'array'
                          AND CASE meta.type WHEN 'object' THEN (
                              COALESCE(json_extract(meta.value, '$.storage_provider'), 'local') = 'local'
                              AND (json_extract(meta.value, '$.filename') = ?
                                   OR json_extract(meta.value, '$.storage_key') = ?)
                          ) END
                    )
                )
            """, (image_path, image_path, filename, filename)).fetchone()
        return bool(row and row[0])

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM records WHERE id = ? AND owner_id = ?", (record_id, owner_id or '')).fetchone()
        return self._row_to_record(row) if row else None

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        """Insert a new record; an existing ID is never updated by public create."""
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            existing_row = conn.execute(
                'SELECT * FROM records WHERE id = ?', (record['id'],),
            ).fetchone()
            owner = owner_id or record.get('owner_id') or ''
            if existing_row is not None:
                current = self._row_to_record(existing_row)
                conn.rollback()
                if (existing_row['owner_id'] or '') != owner:
                    return _owner_conflict_result()
                return _already_exists_result(current)

            created = dict(record)
            created['id'] = record['id']
            created['revision'] = 1
            created_at = created.get('createdAt') or created.get('created_at') or datetime.now().isoformat()
            updated_at = created.get('updatedAt') or created.get('updated_at') or datetime.now().isoformat()
            conn.execute("""
                INSERT INTO records (
                    id, mode, title, description, location, latitude, longitude,
                    date, rating, price, tags, metadata, images, owner_id,
                    revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """, (
                created['id'], created.get('mode', 'travel'), created.get('title', ''),
                created.get('description', ''), created.get('location'),
                created.get('latitude'), created.get('longitude'), created.get('date'),
                created.get('rating'), created.get('price'),
                json.dumps(created.get('tags', []), ensure_ascii=False),
                json.dumps(created.get('metadata', {}), ensure_ascii=False),
                json.dumps(created.get('images', []), ensure_ascii=False),
                owner, created_at, updated_at,
            ))
            row = conn.execute('SELECT * FROM records WHERE id = ?', (created['id'],)).fetchone()
            result = self._row_to_record(row)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        """Atomically update only an existing owned row with exact-match OCC."""
        conn = self._connect()
        owner = owner_id or ''
        try:
            conn.execute('BEGIN IMMEDIATE')
            existing_row = conn.execute(
                'SELECT * FROM records WHERE id = ? AND owner_id = ?', (record_id, owner),
            ).fetchone()
            if existing_row is None:
                conn.rollback()
                return None
            current = self._row_to_record(existing_row)
            current_rev = current.get('revision') or 1
            expected_rev = record.get('revision')
            if expected_rev is not None and (
                type(expected_rev) is not int or expected_rev != current_rev
            ):
                conn.rollback()
                return _revision_conflict_result(record, current)

            updated = dict(record)
            updated['id'] = record_id
            new_rev = current_rev + 1
            updated['revision'] = new_rev
            updated_at = updated.get('updatedAt') or updated.get('updated_at') or datetime.now().isoformat()
            cursor = conn.execute("""
                UPDATE records SET
                    mode = ?, title = ?, description = ?, location = ?,
                    latitude = ?, longitude = ?, date = ?, rating = ?, price = ?,
                    tags = ?, metadata = ?, images = ?, revision = ?, updated_at = ?
                WHERE id = ? AND owner_id = ? AND revision = ?
            """, (
                updated.get('mode', 'travel'), updated.get('title', ''),
                updated.get('description', ''), updated.get('location'),
                updated.get('latitude'), updated.get('longitude'), updated.get('date'),
                updated.get('rating'), updated.get('price'),
                json.dumps(updated.get('tags', []), ensure_ascii=False),
                json.dumps(updated.get('metadata', {}), ensure_ascii=False),
                json.dumps(updated.get('images', []), ensure_ascii=False),
                new_rev, updated_at, record_id, owner, current_rev,
            ))
            if cursor.rowcount != 1:
                conn.rollback()
                return None
            row = conn.execute(
                'SELECT * FROM records WHERE id = ? AND owner_id = ?', (record_id, owner),
            ).fetchone()
            result = self._row_to_record(row)
            conn.commit()
            record['revision'] = new_rev
            return result
        except Exception:
            conn.rollback()
            raise

    def replace_records(self, records: List[Dict[str, Any]], owner_id: str = None) -> tuple:
        """在一个 IMMEDIATE 事务内更新、插入并删除当前属主的差异记录。"""
        owner = owner_id or ''
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            rows = conn.execute(
                'SELECT * FROM records WHERE owner_id = ?', (owner,),
            ).fetchall()
            existing = {row['id']: self._row_to_record(row) for row in rows}
            incoming_ids = {record['id'] for record in records}
            removed = [
                record for record_id, record in existing.items()
                if record_id not in incoming_ids
            ]

            saved = []
            for record in records:
                result = self._upsert(record, owner, conn=conn)
                if result.get('_conflict'):
                    raise RecordConflictError(result)
                saved.append(result)

            for record in removed:
                conn.execute(
                    'DELETE FROM records WHERE id = ? AND owner_id = ?',
                    (record['id'], owner),
                )
            conn.commit()
            return saved, removed
        except Exception:
            conn.rollback()
            raise

    def delete(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        record = self.get(record_id, owner_id)
        if not record:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM records WHERE id = ?", (record_id,))
        return record

    # ---- Expenses ----
    def list_expenses(self, record_id: str = None, owner_id: str = None) -> list:
        with self._connect() as conn:
            if record_id:
                rows = conn.execute(
                    "SELECT * FROM expenses WHERE record_id = ? AND owner_id = ? ORDER BY date DESC, created_at DESC",
                    (record_id, owner_id or '')
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM expenses WHERE owner_id = ? ORDER BY date DESC, created_at DESC",
                    (owner_id or '',)
                ).fetchall()
        return [dict(row) for row in rows]

    def create_expense(self, expense: dict, owner_id: str = None) -> dict:
        expense.setdefault('id', str(uuid.uuid4()))
        expense.setdefault('created_at', datetime.now().isoformat())
        owner = owner_id or expense.get('owner_id') or ''
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO expenses (id, record_id, mode, category, amount, currency, description, date, owner_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                expense['id'],
                expense.get('record_id'),
                expense.get('mode', 'travel'),
                expense.get('category', '其他'),
                expense['amount'],
                expense.get('currency', 'CNY'),
                expense.get('description', ''),
                expense.get('date'),
                owner,
                expense['created_at']
            ))
        return expense

    def update_expense(self, expense_id: str, expense: dict, owner_id: str = None) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM expenses WHERE id = ? AND owner_id = ?", (expense_id, owner_id or '')).fetchone()
            if not row:
                return None
            conn.execute("""
                UPDATE expenses SET record_id=?, mode=?, category=?, amount=?, currency=?, description=?, date=?
                WHERE id=?
            """, (
                expense.get('record_id'),
                expense.get('mode', 'travel'),
                expense.get('category', '其他'),
                expense['amount'],
                expense.get('currency', 'CNY'),
                expense.get('description', ''),
                expense.get('date'),
                expense_id
            ))
        return self._get_expense_by_id(expense_id, owner_id)

    def delete_expense(self, expense_id: str, owner_id: str = None) -> Optional[dict]:
        expense = self._get_expense_by_id(expense_id, owner_id)
        if not expense:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
        return expense

    def _get_expense_by_id(self, expense_id: str, owner_id: str = None) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM expenses WHERE id = ? AND owner_id = ?", (expense_id, owner_id or '')).fetchone()
        return dict(row) if row else None

    def get_expense_stats(self, owner_id: str = None) -> dict:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM expenses WHERE owner_id = ?", (owner_id or '',)).fetchone()
            by_category = conn.execute(
                "SELECT category, COUNT(*), COALESCE(SUM(amount), 0) FROM expenses WHERE owner_id = ? GROUP BY category ORDER BY SUM(amount) DESC",
                (owner_id or '',)
            ).fetchall()
            by_mode = conn.execute(
                "SELECT mode, COUNT(*), COALESCE(SUM(amount), 0) FROM expenses WHERE owner_id = ? GROUP BY mode ORDER BY SUM(amount) DESC",
                (owner_id or '',)
            ).fetchall()
        return {
            'total_count': total[0],
            'total_amount': total[1],
            'by_category': [{'category': row[0], 'count': row[1], 'amount': row[2]} for row in by_category],
            'by_mode': [{'mode': row[0], 'count': row[1], 'amount': row[2]} for row in by_mode],
        }

    # ---- Users ----
    def create_user(self, user_id: str, username: str, password_hash: str, expires_at: str = None) -> dict:
        created_at = datetime.now().isoformat()
        with self._connect() as conn:
            # 第一个注册用户自动认领旧版本遗留的无主数据
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            # 首个注册用户或 ADMIN_USERNAMES 指定用户名为管理员
            is_admin = 1 if (count == 0 or username in _env_admin_usernames()) else 0
            conn.execute("""
                INSERT INTO users (id, username, password_hash, expires_at, created_at, is_admin, token_version)
                VALUES (?, ?, ?, ?, ?, ?, 0)
            """, (user_id, username, password_hash, expires_at, created_at, is_admin))
            if count == 0:
                conn.execute("UPDATE records SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,))
                conn.execute("UPDATE expenses SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,))
        return {'id': user_id, 'username': username, 'password_hash': password_hash,
                'expires_at': expires_at, 'created_at': created_at, 'is_admin': is_admin,
                'token_version': 0, 'failed_login_attempts': 0, 'locked_until': None}

    def get_user_by_username(self, username: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None

    def get_user_by_id(self, user_id: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def update_user_password(self, user_id: str, password_hash: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))

    def bump_token_version(self, user_id: str) -> int:
        with self._connect() as conn:
            conn.execute("UPDATE users SET token_version = COALESCE(token_version, 0) + 1 WHERE id = ?", (user_id,))
            row = conn.execute("SELECT token_version FROM users WHERE id = ?", (user_id,)).fetchone()
            return int(row['token_version']) if row else 0

    def record_login_failure(self, user_id: str, threshold: int, locked_until: str) -> dict:
        with self._connect() as conn:
            conn.execute("""
                UPDATE users SET
                    failed_login_attempts = COALESCE(failed_login_attempts, 0) + 1,
                    locked_until = CASE
                        WHEN COALESCE(failed_login_attempts, 0) + 1 >= ? THEN ?
                        ELSE locked_until
                    END
                WHERE id = ?
            """, (int(threshold), locked_until, user_id))
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else {}

    def reset_login_failures(self, user_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET failed_login_attempts = 0, locked_until = NULL WHERE id = ?",
                (user_id,),
            )
            conn.commit()

    def claim_orphan_data(self, user_id: str) -> int:
        with self._connect() as conn:
            records_n = conn.execute(
                "UPDATE records SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,)
            ).rowcount
            expenses_n = conn.execute(
                "UPDATE expenses SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,)
            ).rowcount
        return int(records_n or 0) + int(expenses_n or 0)

    def list_users(self) -> list:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY created_at ASC, id ASC").fetchall()
        return [dict(row) for row in rows]

    def count_media_assets(self, owner_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM media_assets WHERE owner_id = ?", (owner_id,)).fetchone()
        return int(row[0]) if row else 0

    def list_media_assets(self, owner_id: str = None) -> list:
        with self._connect() as conn:
            if owner_id is None:
                rows = conn.execute(
                    "SELECT filename, owner_id, created_at FROM media_assets "
                    "ORDER BY created_at ASC, filename ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT filename, owner_id, created_at FROM media_assets "
                    "WHERE owner_id = ? ORDER BY created_at ASC, filename ASC",
                    (owner_id,),
                ).fetchall()
        return [dict(row) for row in rows]

    # ---- User Features ----
    def get_user_features(self, owner_id: str) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT feature_key, data_json FROM user_features WHERE owner_id = ?",
                (owner_id,)
            ).fetchall()
            result = {}
            for row in rows:
                try:
                    result[row['feature_key']] = json.loads(row['data_json'])
                except Exception:
                    result[row['feature_key']] = None
            return result

    def save_user_feature(self, owner_id: str, feature_key: str, data: Any) -> None:
        now = datetime.now().isoformat()
        data_json = json.dumps(data, ensure_ascii=False)
        feature_id = f"{owner_id}_{feature_key}"
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO user_features (id, owner_id, feature_key, data_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, feature_key) DO UPDATE SET
                    data_json = excluded.data_json,
                    updated_at = excluded.updated_at
            """, (feature_id, owner_id, feature_key, data_json, now))
            conn.commit()

    def delete_user_feature(self, owner_id: str, feature_key: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM user_features WHERE owner_id = ? AND feature_key = ?",
                (owner_id, feature_key)
            )
            conn.commit()

    # ---- Couple Space Pairing ----
    # ---- Share Links (只读分享) ----
    def create_share_link(self, owner_id: str, token: str, mode_filter: str = 'all',
                          high_score_only: bool = False, password_hash: str = None,
                          expires_at: str = None) -> dict:
        now = datetime.now().isoformat()
        with self._connect() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO share_links
                    (token, owner_id, mode_filter, high_score_only, password_hash, revoked,
                     failed_attempts, locked_until, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, 0, 0, NULL, ?, ?)
            """, (token, owner_id, mode_filter or 'all', 1 if high_score_only else 0,
                  password_hash, now, expires_at))
            conn.commit()
        return {
            'token': token, 'owner_id': owner_id, 'mode_filter': mode_filter or 'all',
            'high_score_only': bool(high_score_only), 'password_hash': password_hash,
            'revoked': False, 'failed_attempts': 0, 'locked_until': None,
            'created_at': now, 'expires_at': expires_at
        }

    def get_share_link(self, token: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM share_links WHERE token = ?", (token,)).fetchone()
            return dict(row) if row else None

    def list_share_links(self, owner_id: str) -> list:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM share_links WHERE owner_id = ? AND revoked = 0 ORDER BY created_at DESC",
                (owner_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def revoke_share_link(self, token: str, owner_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE share_links SET revoked = 1 WHERE token = ? AND owner_id = ?",
                (token, owner_id)
            )
            conn.commit()
            return cur.rowcount > 0

    def record_share_password_failure(self, token: str, threshold: int, locked_until: str) -> dict:
        with self._connect() as conn:
            conn.execute("""
                UPDATE share_links SET
                    failed_attempts = COALESCE(failed_attempts, 0) + 1,
                    locked_until = CASE
                        WHEN COALESCE(failed_attempts, 0) + 1 >= ? THEN ?
                        ELSE locked_until
                    END
                WHERE token = ?
            """, (int(threshold), locked_until, token))
            conn.commit()
            row = conn.execute("SELECT * FROM share_links WHERE token = ?", (token,)).fetchone()
        return dict(row) if row else {}

    def reset_share_password_failures(self, token: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE share_links SET failed_attempts = 0, locked_until = NULL WHERE token = ?",
                (token,),
            )
            conn.commit()

    def register_media_asset(self, filename: str, owner_id: str) -> None:
        if not filename or not owner_id:
            return
        filename = os.path.basename(filename)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO media_assets (filename, owner_id, created_at) VALUES (?, ?, ?)",
                (filename, owner_id, datetime.now().isoformat())
            )
            conn.commit()

    def cloud_object_is_referenced(self, provider: str, key: str) -> bool:
        if not provider or not key:
            return False
        with self._connect() as conn:
            rows = conn.execute('SELECT metadata FROM records').fetchall()
        for row in rows:
            try:
                metadata = json.loads(row['metadata']) if row['metadata'] else {}
            except (TypeError, ValueError):
                metadata = {}
            if _metadata_uses_cloud_object(metadata, provider, key):
                return True
        return False

    def check_media_access(self, filename: str, user_id: str) -> bool:
        if not filename or not user_id:
            return False
        filename = os.path.basename(filename)
        with self._connect() as conn:
            row = conn.execute("SELECT owner_id FROM media_assets WHERE filename = ?", (filename,)).fetchone()
            if row:
                return row['owner_id'] == user_id

            user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if user_count == 0:
                return True

            rows = conn.execute(
                "SELECT images, metadata FROM records WHERE owner_id = ?",
                (user_id,),
            ).fetchall()

            for row in rows:
                try:
                    images = json.loads(row['images']) if row['images'] else []
                except (TypeError, ValueError):
                    images = []
                if isinstance(images, list) and any(
                    _image_matches_filename(image, filename) for image in images
                ):
                    return True
                try:
                    metadata = json.loads(row['metadata']) if row['metadata'] else {}
                except (TypeError, ValueError):
                    metadata = {}
                if _metadata_references_local_filename(metadata, filename):
                    return True
            return False

    def unregister_media_asset(self, filename: str, owner_id: str) -> None:
        if not isinstance(filename, str) or not filename or not owner_id:
            return
        filename = os.path.basename(filename)
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM media_assets WHERE filename = ? AND owner_id = ?",
                (filename, owner_id),
            )
            conn.commit()


class PostgresRecordStore(RecordStore):
    """PostgreSQL 记录存储。建表、迁移与业务写入均使用显式事务。"""

    _SCHEMA_LOCK_ID = 841197706
    _RECORD_COLUMNS = """
        id, mode, title, description, location, latitude, longitude, date,
        rating, price, tags, metadata, images, owner_id, revision,
        created_at, updated_at
    """
    _USER_COLUMNS = """
        id, username, password_hash, expires_at, partner_id, couple_space_id,
        is_admin, token_version, failed_login_attempts, locked_until, created_at
    """
    _EXPENSE_COLUMNS = """
        id, record_id, mode, category, amount, currency, description, date,
        owner_id, created_at
    """
    _SHARE_COLUMNS = """
        token, owner_id, mode_filter, high_score_only, password_hash, revoked,
        failed_attempts, locked_until, created_at, expires_at
    """

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._pool = None
        self._init_tables()

    def _connection_options(self):
        from psycopg2.extras import RealDictCursor
        options = {
            'host': self.config['host'],
            'port': self.config['port'],
            'database': self.config['name'],
            'user': self.config['user'],
            'password': self.config['password'],
            'connect_timeout': int(self.config.get('connect_timeout', 10)),
            'application_name': 'foodtime-machine',
            'cursor_factory': RealDictCursor,
            # 长连接由 TCP keepalive 尽早发现被中间设备回收
            'keepalives': 1,
            'keepalives_idle': 30,
            'keepalives_interval': 10,
            'keepalives_count': 3,
        }
        if self.config.get('sslmode'):
            options['sslmode'] = self.config['sslmode']
        return options

    def _get_pool(self):
        """线程安全连接池：跨请求复用连接，避免每次查询重新握手（本地约 30ms/次）。"""
        if self._pool is None:
            from psycopg2 import pool as pg_pool
            self._pool = pg_pool.ThreadedConnectionPool(1, 8, **self._connection_options())
        return self._pool

    def _connect(self):
        import psycopg2
        return psycopg2.connect(**self._connection_options())

    def close(self):
        """关闭连接池中的所有连接（供进程退出/缓存淘汰时调用）。"""
        if self._pool is not None:
            try:
                self._pool.closeall()
            except Exception:
                pass
            self._pool = None

    def health(self) -> bool:
        try:
            with self._connection() as cursor:
                cursor.execute('SELECT 1')
                cursor.fetchone()
            return True
        except Exception:
            return False

    @contextmanager
    def _connection(self):
        """从连接池借出连接：事务提交/回滚后在 finally 归还，仅丢弃断开的连接。"""
        import psycopg2
        pool = self._get_pool()
        conn = pool.getconn()
        broken = False
        try:
            with conn:
                with conn.cursor() as cursor:
                    yield cursor
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            broken = True
            raise
        finally:
            pool.putconn(conn, close=broken or conn.closed != 0)

    @staticmethod
    def _iso(value):
        if value is None:
            return None
        return value.isoformat() if hasattr(value, 'isoformat') else str(value)

    @staticmethod
    def _json_value(value, default):
        if value is None:
            return default
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (TypeError, ValueError):
                return default
        return value

    def _table_exists(self, cursor, table: str) -> bool:
        cursor.execute("""
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = current_schema() AND table_name = %s
        """, (table,))
        return cursor.fetchone() is not None

    def _column_exists(self, cursor, table: str, column: str) -> bool:
        cursor.execute("""
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = %s AND column_name = %s
        """, (table, column))
        return cursor.fetchone() is not None

    def _ensure_column(self, cursor, table: str, column: str, definition: str) -> bool:
        """幂等补列，返回本次是否新增。表名和定义仅使用类内固定值。"""
        from psycopg2 import sql

        if self._column_exists(cursor, table, column):
            return False
        cursor.execute(sql.SQL("ALTER TABLE {table} ADD COLUMN {column} {definition}").format(
            table=sql.Identifier(table),
            column=sql.Identifier(column),
            definition=sql.SQL(definition),
        ))
        return True

    def _ensure_record_columns(self, cursor) -> None:
        columns = (
            ('mode', "TEXT NOT NULL DEFAULT 'travel'"),
            ('title', "TEXT NOT NULL DEFAULT ''"),
            ('description', "TEXT DEFAULT ''"),
            ('location', 'TEXT'),
            ('latitude', 'DOUBLE PRECISION'),
            ('longitude', 'DOUBLE PRECISION'),
            ('date', 'DATE'),
            ('rating', 'INTEGER'),
            ('price', 'REAL'),
            ('tags', "JSONB NOT NULL DEFAULT '[]'::jsonb"),
            ('metadata', "JSONB NOT NULL DEFAULT '{}'::jsonb"),
            ('images', "JSONB NOT NULL DEFAULT '[]'::jsonb"),
            ('owner_id', "TEXT NOT NULL DEFAULT ''"),
            ('revision', 'INTEGER NOT NULL DEFAULT 1'),
            ('created_at', 'TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP'),
            ('updated_at', 'TIMESTAMP'),
        )
        for column, definition in columns:
            self._ensure_column(cursor, 'records', column, definition)

    def _migrate_from_payload(self, cursor) -> None:
        """原地展开旧 payload 列；任何异常都会回滚整次 schema 初始化。"""
        from psycopg2.extras import Json

        if not self._table_exists(cursor, 'records') or not self._column_exists(cursor, 'records', 'payload'):
            return

        self._ensure_record_columns(cursor)
        cursor.execute('SELECT id, payload FROM records')
        rows = cursor.fetchall()
        for row in rows:
            payload = self._json_value(row['payload'], None)
            if not isinstance(payload, dict):
                raise ValueError(f"记录 {row['id']} 的 payload 不是有效 JSON 对象")
            metadata = payload.get('metadata')
            if not isinstance(metadata, dict):
                metadata = {}
            tags = payload.get('tags')
            images = payload.get('images')
            cursor.execute("""
                UPDATE records SET
                    mode = %s, title = %s, description = %s, location = %s,
                    latitude = %s, longitude = %s, date = %s, rating = %s,
                    price = %s, tags = %s, metadata = %s, images = %s,
                    owner_id = %s, revision = %s, created_at = %s, updated_at = %s
                WHERE id = %s
            """, (
                payload.get('mode') or 'travel',
                payload.get('title') or '',
                payload.get('description') or '',
                payload.get('location'),
                payload.get('latitude'),
                payload.get('longitude'),
                payload.get('date') or None,
                payload.get('rating'),
                payload.get('price'),
                Json(tags if isinstance(tags, list) else []),
                Json(metadata),
                Json(images if isinstance(images, list) else []),
                payload.get('owner_id') or payload.get('ownerId') or '',
                int(payload.get('revision') or 1),
                payload.get('createdAt') or payload.get('created_at') or datetime.now().isoformat(),
                payload.get('updatedAt') or payload.get('updated_at') or None,
                row['id'],
            ))
        cursor.execute('ALTER TABLE records DROP COLUMN payload')

    # ---- Table initialization ----

    def _init_tables(self):
        with self._connection() as cursor:
            # 多 worker 同时启动时，串行执行兼容迁移；锁随事务结束自动释放。
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', (self._SCHEMA_LOCK_ID,))
            self._migrate_from_payload(cursor)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL DEFAULT 'travel',
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT DEFAULT '',
                    location TEXT,
                    latitude DOUBLE PRECISION,
                    longitude DOUBLE PRECISION,
                    date DATE,
                    rating INTEGER,
                    price REAL,
                    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    images JSONB NOT NULL DEFAULT '[]'::jsonb,
                    owner_id TEXT NOT NULL DEFAULT '',
                    revision INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    expires_at TEXT,
                    partner_id TEXT NOT NULL DEFAULT '',
                    couple_space_id TEXT NOT NULL DEFAULT '',
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    token_version INTEGER NOT NULL DEFAULT 0,
                    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until TEXT,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id TEXT PRIMARY KEY,
                    record_id TEXT,
                    mode TEXT DEFAULT 'travel',
                    category TEXT DEFAULT '其他',
                    amount REAL NOT NULL,
                    currency TEXT DEFAULT 'CNY',
                    description TEXT DEFAULT '',
                    date DATE,
                    owner_id TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (record_id) REFERENCES records(id) ON DELETE SET NULL
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS user_features (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    feature_key TEXT NOT NULL,
                    data_json JSONB NOT NULL,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(owner_id, feature_key)
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS media_assets (
                    filename TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS share_links (
                    token TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    mode_filter TEXT NOT NULL DEFAULT 'all',
                    high_score_only INTEGER NOT NULL DEFAULT 0,
                    password_hash TEXT,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    failed_attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until TEXT,
                    created_at TEXT NOT NULL,
                    expires_at TEXT
                )
            """)

            self._ensure_record_columns(cursor)
            self._ensure_column(cursor, 'users', 'expires_at', 'TEXT')
            self._ensure_column(cursor, 'users', 'partner_id', "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(cursor, 'users', 'couple_space_id', "TEXT NOT NULL DEFAULT ''")
            admin_added = self._ensure_column(cursor, 'users', 'is_admin', 'INTEGER NOT NULL DEFAULT 0')
            self._ensure_column(cursor, 'users', 'token_version', 'INTEGER NOT NULL DEFAULT 0')
            self._ensure_column(cursor, 'users', 'failed_login_attempts', 'INTEGER NOT NULL DEFAULT 0')
            self._ensure_column(cursor, 'users', 'locked_until', 'TEXT')
            if admin_added:
                cursor.execute("""
                    UPDATE users SET is_admin = 1
                    WHERE id = (
                        SELECT id FROM users ORDER BY created_at ASC, id ASC LIMIT 1
                    )
                """)
            self._ensure_column(cursor, 'expenses', 'owner_id', "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(cursor, 'share_links', 'failed_attempts', 'INTEGER NOT NULL DEFAULT 0')
            self._ensure_column(cursor, 'share_links', 'locked_until', 'TEXT')

            for statement in (
                'CREATE INDEX IF NOT EXISTS idx_records_mode ON records(mode)',
                'CREATE INDEX IF NOT EXISTS idx_records_date ON records(date)',
                'CREATE INDEX IF NOT EXISTS idx_records_location ON records(latitude, longitude)',
                'CREATE INDEX IF NOT EXISTS idx_records_owner_date ON records(owner_id, date DESC, created_at DESC)',
                '''CREATE INDEX IF NOT EXISTS idx_records_owner_pagination ON records(
                    owner_id, date DESC NULLS LAST, created_at DESC NULLS LAST, id DESC
                )''',
                'CREATE INDEX IF NOT EXISTS idx_records_images_gin ON records USING GIN(images)',
                'CREATE INDEX IF NOT EXISTS idx_expenses_owner_date ON expenses(owner_id, date DESC, created_at DESC)',
                'CREATE INDEX IF NOT EXISTS idx_features_owner ON user_features(owner_id)',
                'CREATE INDEX IF NOT EXISTS idx_media_assets_owner ON media_assets(owner_id)',
                'CREATE INDEX IF NOT EXISTS idx_share_links_owner ON share_links(owner_id, revoked, created_at DESC)',
            ):
                cursor.execute(statement)

    # ---- Record helpers ----
    def _row_to_record(self, row) -> Dict[str, Any]:
        metadata = self._json_value(row.get('metadata'), {})
        if not isinstance(metadata, dict):
            metadata = {}
        tags = self._json_value(row.get('tags'), [])
        images = self._json_value(row.get('images'), [])
        return {
            'id': row['id'],
            'mode': row['mode'],
            'is_couple': metadata.get('is_couple', False) or row['mode'] == 'love',
            'title': row['title'],
            'description': row.get('description') or '',
            'location': row.get('location'),
            'latitude': row.get('latitude'),
            'longitude': row.get('longitude'),
            'date': self._iso(row.get('date')),
            'rating': row.get('rating'),
            'price': row.get('price'),
            'tags': tags if isinstance(tags, list) else [],
            'metadata': metadata,
            'images': images if isinstance(images, list) else [],
            'revision': row.get('revision') or 1,
            'createdAt': self._iso(row.get('created_at')),
            'updatedAt': self._iso(row.get('updated_at')),
        }

    @staticmethod
    def _record_conflict(record: dict, current_revision: int, owner_conflict: bool = False) -> dict:
        conflict = dict(record)
        conflict['_conflict'] = True
        conflict['_current_revision'] = current_revision
        if owner_conflict:
            conflict['_owner_conflict'] = True
        return conflict

    def _upsert(self, record: Dict[str, Any], owner_id: str = None, cursor=None) -> Dict[str, Any]:
        if cursor is None:
            with self._connection() as owned_cursor:
                return self._upsert(record, owner_id, owned_cursor)

        from psycopg2.extras import Json

        tags = record.get('tags', [])
        metadata = record.get('metadata', {})
        images = record.get('images', [])
        created_at = record.get('createdAt') or record.get('created_at') or datetime.now().isoformat()
        updated_at = record.get('updatedAt') or record.get('updated_at') or datetime.now().isoformat()
        owner = owner_id or record.get('owner_id') or ''
        expected_rev = record.get('revision')
        values = (
            record.get('mode', 'travel'),
            record.get('title', ''),
            record.get('description', ''),
            record.get('location'),
            record.get('latitude'),
            record.get('longitude'),
            record.get('date') or None,
            record.get('rating'),
            record.get('price'),
            Json(tags),
            Json(metadata),
            Json(images),
        )

        cursor.execute(
            'SELECT owner_id, revision FROM records WHERE id = %s FOR UPDATE',
            (record['id'],),
        )
        existing = cursor.fetchone()

        if existing is None:
            record['revision'] = 1
            cursor.execute("""
                INSERT INTO records (
                    id, mode, title, description, location, latitude, longitude,
                    date, rating, price, tags, metadata, images, owner_id,
                    revision, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                ON CONFLICT(id) DO NOTHING
                RETURNING id
            """, (record['id'],) + values + (owner, created_at, updated_at))
            if cursor.fetchone():
                return record

            # 并发的同 ID INSERT 已提交：锁定后按既有记录重新校验 owner/revision。
            cursor.execute(
                'SELECT owner_id, revision FROM records WHERE id = %s FOR UPDATE',
                (record['id'],),
            )
            existing = cursor.fetchone()

        stored_owner = existing.get('owner_id') or ''
        current_rev = existing.get('revision') or 1
        if stored_owner not in ('', owner):
            return self._record_conflict(record, current_rev, owner_conflict=True)

        if expected_rev is not None:
            try:
                expected_rev = int(expected_rev)
            except (TypeError, ValueError):
                return self._record_conflict(record, current_rev)
            if expected_rev != current_rev:
                return self._record_conflict(record, current_rev)

        new_rev = current_rev + 1
        record['revision'] = new_rev
        cursor.execute("""
            UPDATE records SET
                mode = %s, title = %s, description = %s, location = %s,
                latitude = %s, longitude = %s, date = %s, rating = %s,
                price = %s, tags = %s, metadata = %s, images = %s,
                owner_id = %s, revision = %s, updated_at = %s
            WHERE id = %s
        """, values + (stored_owner or owner, new_rev, updated_at, record['id']))
        return record

    # ---- CRUD ----
    def list(self, mode: str = None, owner_id: str = None) -> List[Dict[str, Any]]:
        owner = owner_id or ''
        query = f'SELECT {self._RECORD_COLUMNS} FROM records WHERE owner_id = %s'
        params = [owner]
        if mode:
            query += ' AND mode = %s'
            params.append(mode)
        query += ' ORDER BY date DESC NULLS LAST, created_at DESC NULLS LAST'
        with self._connection() as cursor:
            cursor.execute(query, tuple(params))
            rows = cursor.fetchall()
        return [self._row_to_record(row) for row in rows]

    def list_paginated(self, owner_id: str, mode: str = None, keyword: str = None,
                       year: int = None, page: int = 1, per_page: int = 20) -> dict:
        page, per_page = _pagination_bounds(page, per_page)
        where = ['owner_id = %s']
        params = [owner_id or '']
        if mode:
            where.append('mode = %s')
            params.append(mode)
        if keyword:
            where.append("""
                LOWER(COALESCE(title, '') || COALESCE(description, '') || COALESCE(location, ''))
                LIKE %s ESCAPE '!'
            """)
            params.append(_escaped_like_pattern(keyword))
        if year:
            where.append('date::text LIKE %s')
            params.append(f'{year}%')
        where_sql = ' AND '.join(where)

        with self._connection() as cursor:
            cursor.execute(f'SELECT COUNT(*) AS count FROM records WHERE {where_sql}', tuple(params))
            total = cursor.fetchone()['count']
            cursor.execute(f"""
                SELECT {self._RECORD_COLUMNS} FROM records WHERE {where_sql}
                ORDER BY date DESC NULLS LAST, created_at DESC NULLS LAST, id DESC
                LIMIT %s OFFSET %s
            """, tuple(params + [per_page, (page - 1) * per_page]))
            rows = cursor.fetchall()
        items = [self._row_to_record(row) for row in rows]
        return _pagination_result(items, int(total), page, per_page)

    def count_records(self, owner_id: str) -> int:
        with self._connection() as cursor:
            cursor.execute(
                'SELECT COUNT(*) AS count FROM records WHERE owner_id = %s', (owner_id or '',),
            )
            row = cursor.fetchone()
        return int(row['count']) if row else 0

    def share_contains_media(self, owner_id: str, filename: str, mode: str = None,
                             high_score_only: bool = False) -> bool:
        filename = _safe_share_filename(filename)
        if not owner_id or not filename:
            return False
        where = ['owner_id = %s']
        params = [owner_id]
        if mode and mode != 'all':
            where.append('mode = %s')
            params.append(mode)
        if high_score_only:
            where.append('rating >= 4')
        where_sql = ' AND '.join(where)
        image_path = f'/uploads/{filename}'

        with self._connection() as cursor:
            # 常见的无查询串元素直接走 JSONB containment / GIN。
            cursor.execute(f"""
                SELECT EXISTS (
                    SELECT 1 FROM records WHERE {where_sql}
                    AND images @> %s::jsonb
                ) AS found
            """, tuple(params + [json.dumps([image_path], ensure_ascii=False)]))
            if cursor.fetchone()['found']:
                return True

            # 旧数据可能保存 ?token=... 等后缀；仍按完整数组元素的路径部分匹配。
            cursor.execute(f"""
                SELECT EXISTS (
                    SELECT 1 FROM records WHERE {where_sql}
                    AND EXISTS (
                        SELECT 1 FROM jsonb_array_elements_text(records.images) AS image(url)
                        WHERE strpos(image.url, '?') > 0
                          AND split_part(image.url, '?', 1) = %s
                    )
                ) AS found
            """, tuple(params + [image_path]))
            return bool(cursor.fetchone()['found'])

    def media_is_referenced(self, filename: str) -> bool:
        filename = _safe_share_filename(filename)
        if not filename:
            return False
        image_path = f'/uploads/{filename}'

        with self._connection() as cursor:
            # 常见的无查询串元素直接走 JSONB containment / GIN。
            cursor.execute(
                'SELECT EXISTS (SELECT 1 FROM records WHERE images @> %s::jsonb) AS found',
                (json.dumps([image_path], ensure_ascii=False),),
            )
            if cursor.fetchone()['found']:
                return True

            # 旧数据的 ?token=... 后缀元素，以及 metadata.images 中的本地文件引用。
            cursor.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM records AS r
                    WHERE EXISTS (
                        SELECT 1 FROM jsonb_array_elements_text(
                            CASE WHEN jsonb_typeof(r.images) = 'array'
                                 THEN r.images ELSE '[]'::jsonb END
                        ) AS image(url)
                        WHERE strpos(image.url, '?') > 0
                          AND split_part(image.url, '?', 1) = %s
                    ) OR EXISTS (
                        SELECT 1 FROM jsonb_array_elements(
                            CASE WHEN jsonb_typeof(r.metadata -> 'images') = 'array'
                                 THEN r.metadata -> 'images' ELSE '[]'::jsonb END
                        ) AS meta(img)
                        WHERE COALESCE(meta.img ->> 'storage_provider', 'local') = 'local'
                          AND (meta.img ->> 'filename' = %s OR meta.img ->> 'storage_key' = %s)
                    )
                ) AS found
            """, (image_path, filename, filename))
            return bool(cursor.fetchone()['found'])

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._RECORD_COLUMNS} FROM records '
                'WHERE id = %s AND owner_id = %s',
                (record_id, owner_id or ''),
            )
            row = cursor.fetchone()
        return self._row_to_record(row) if row else None

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        """Insert only; conflicting concurrent inserts are classified, never updated."""
        from psycopg2.extras import Json

        created = dict(record)
        created['revision'] = 1
        owner = owner_id or created.get('owner_id') or ''
        created_at = created.get('createdAt') or created.get('created_at') or datetime.now().isoformat()
        updated_at = created.get('updatedAt') or created.get('updated_at') or datetime.now().isoformat()
        values = (
            created.get('mode', 'travel'), created.get('title', ''),
            created.get('description', ''), created.get('location'),
            created.get('latitude'), created.get('longitude'), created.get('date') or None,
            created.get('rating'), created.get('price'), Json(created.get('tags', [])),
            Json(created.get('metadata', {})), Json(created.get('images', [])),
        )
        with self._connection() as cursor:
            cursor.execute(f"""
                INSERT INTO records (
                    id, mode, title, description, location, latitude, longitude,
                    date, rating, price, tags, metadata, images, owner_id,
                    revision, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                ON CONFLICT(id) DO NOTHING
                RETURNING {self._RECORD_COLUMNS}
            """, (created['id'],) + values + (owner, created_at, updated_at))
            row = cursor.fetchone()
            if row is not None:
                record['revision'] = 1
                return self._row_to_record(row)

            cursor.execute(
                f'SELECT {self._RECORD_COLUMNS} FROM records WHERE id = %s',
                (created['id'],),
            )
            existing = cursor.fetchone()
            if existing is None:
                raise RuntimeError('record insert conflict could not be reloaded')
            current = self._row_to_record(existing)
            if (existing.get('owner_id') or '') != owner:
                return _owner_conflict_result()
            return _already_exists_result(current)

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        """Lock and update an existing row; missing or deleted rows are never inserted."""
        from psycopg2.extras import Json

        owner = owner_id or ''
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._RECORD_COLUMNS} FROM records '
                'WHERE id = %s AND owner_id = %s FOR UPDATE',
                (record_id, owner),
            )
            existing = cursor.fetchone()
            if existing is None:
                return None
            current = self._row_to_record(existing)
            current_rev = current.get('revision') or 1
            expected_rev = record.get('revision')
            if expected_rev is not None and (
                type(expected_rev) is not int or expected_rev != current_rev
            ):
                return _revision_conflict_result(record, current)

            updated = dict(record)
            updated['id'] = record_id
            new_rev = current_rev + 1
            updated_at = updated.get('updatedAt') or updated.get('updated_at') or datetime.now().isoformat()
            values = (
                updated.get('mode', 'travel'), updated.get('title', ''),
                updated.get('description', ''), updated.get('location'),
                updated.get('latitude'), updated.get('longitude'), updated.get('date') or None,
                updated.get('rating'), updated.get('price'), Json(updated.get('tags', [])),
                Json(updated.get('metadata', {})), Json(updated.get('images', [])),
            )
            cursor.execute(f"""
                UPDATE records SET
                    mode = %s, title = %s, description = %s, location = %s,
                    latitude = %s, longitude = %s, date = %s, rating = %s, price = %s,
                    tags = %s, metadata = %s, images = %s, revision = %s, updated_at = %s
                WHERE id = %s AND owner_id = %s AND revision = %s
                RETURNING {self._RECORD_COLUMNS}
            """, values + (new_rev, updated_at, record_id, owner, current_rev))
            row = cursor.fetchone()
            if row is None:
                return None
            record['revision'] = new_rev
            return self._row_to_record(row)

    def replace_records(self, records: List[Dict[str, Any]], owner_id: str = None) -> tuple:
        """在一个事务内完成差异写入；行锁保护保留记录与待删除记录。"""
        owner = owner_id or ''
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._RECORD_COLUMNS} FROM records '
                'WHERE owner_id = %s FOR UPDATE',
                (owner,),
            )
            existing = {
                row['id']: self._row_to_record(row)
                for row in cursor.fetchall()
            }
            incoming_ids = {record['id'] for record in records}
            removed = [
                record for record_id, record in existing.items()
                if record_id not in incoming_ids
            ]

            saved = []
            for record in records:
                result = self._upsert(record, owner, cursor=cursor)
                if result.get('_conflict'):
                    raise RecordConflictError(result)
                saved.append(result)

            for record in removed:
                cursor.execute(
                    'DELETE FROM records WHERE id = %s AND owner_id = %s',
                    (record['id'], owner),
                )
        return saved, removed

    def delete(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._RECORD_COLUMNS} FROM records '
                'WHERE id = %s AND owner_id = %s FOR UPDATE',
                (record_id, owner_id or ''),
            )
            row = cursor.fetchone()
            if not row:
                return None
            cursor.execute(
                'DELETE FROM records WHERE id = %s AND owner_id = %s',
                (record_id, owner_id or ''),
            )
        return self._row_to_record(row)

    # ---- Expenses ----
    def _row_to_expense(self, row) -> Dict[str, Any]:
        return {
            'id': row['id'],
            'record_id': row.get('record_id'),
            'mode': row.get('mode'),
            'category': row.get('category'),
            'amount': float(row['amount']),
            'currency': row.get('currency'),
            'description': row.get('description') or '',
            'date': self._iso(row.get('date')),
            'owner_id': row.get('owner_id') or '',
            'created_at': self._iso(row.get('created_at')),
        }

    def list_expenses(self, record_id: str = None, owner_id: str = None) -> list:
        query = (
            f'SELECT {self._EXPENSE_COLUMNS} FROM expenses '
            'WHERE owner_id = %s'
        )
        params = [owner_id or '']
        if record_id:
            query += ' AND record_id = %s'
            params.append(record_id)
        query += ' ORDER BY date DESC NULLS LAST, created_at DESC NULLS LAST'
        with self._connection() as cursor:
            cursor.execute(query, tuple(params))
            rows = cursor.fetchall()
        return [self._row_to_expense(row) for row in rows]

    def create_expense(self, expense: dict, owner_id: str = None) -> dict:
        expense.setdefault('id', str(uuid.uuid4()))
        expense.setdefault('created_at', datetime.now().isoformat())
        owner = owner_id or expense.get('owner_id') or ''
        with self._connection() as cursor:
            cursor.execute("""
                INSERT INTO expenses (
                    id, record_id, mode, category, amount, currency,
                    description, date, owner_id, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                expense['id'],
                expense.get('record_id'),
                expense.get('mode', 'travel'),
                expense.get('category', '其他'),
                expense['amount'],
                expense.get('currency', 'CNY'),
                expense.get('description', ''),
                expense.get('date') or None,
                owner,
                expense['created_at'],
            ))
        return expense

    def update_expense(self, expense_id: str, expense: dict, owner_id: str = None) -> Optional[dict]:
        owner_filter = (expense_id, owner_id or '')
        with self._connection() as cursor:
            cursor.execute(
                'SELECT id FROM expenses WHERE id = %s AND owner_id = %s FOR UPDATE',
                owner_filter,
            )
            if not cursor.fetchone():
                return None
            cursor.execute("""
                UPDATE expenses SET
                    record_id = %s, mode = %s, category = %s, amount = %s,
                    currency = %s, description = %s, date = %s
                WHERE id = %s AND owner_id = %s
            """, (
                expense.get('record_id'),
                expense.get('mode', 'travel'),
                expense.get('category', '其他'),
                expense['amount'],
                expense.get('currency', 'CNY'),
                expense.get('description', ''),
                expense.get('date') or None,
            ) + owner_filter)
            cursor.execute(
                f'SELECT {self._EXPENSE_COLUMNS} FROM expenses WHERE id = %s',
                (expense_id,),
            )
            row = cursor.fetchone()
        return self._row_to_expense(row) if row else None

    def delete_expense(self, expense_id: str, owner_id: str = None) -> Optional[dict]:
        owner_filter = (expense_id, owner_id or '')
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._EXPENSE_COLUMNS} FROM expenses '
                'WHERE id = %s AND owner_id = %s FOR UPDATE',
                owner_filter,
            )
            row = cursor.fetchone()
            if not row:
                return None
            cursor.execute(
                'DELETE FROM expenses WHERE id = %s AND owner_id = %s',
                owner_filter,
            )
        return self._row_to_expense(row)

    def _get_expense_by_id(self, expense_id: str, owner_id: str = None) -> Optional[dict]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._EXPENSE_COLUMNS} FROM expenses '
                'WHERE id = %s AND owner_id = %s',
                (expense_id, owner_id or ''),
            )
            row = cursor.fetchone()
        return self._row_to_expense(row) if row else None

    def get_expense_stats(self, owner_id: str = None) -> dict:
        owner_filter = (owner_id or '',)
        with self._connection() as cursor:
            cursor.execute(
                'SELECT COUNT(*) AS count, COALESCE(SUM(amount), 0) AS amount '
                'FROM expenses WHERE owner_id = %s',
                owner_filter,
            )
            total = cursor.fetchone()
            cursor.execute(
                'SELECT category, COUNT(*) AS count, COALESCE(SUM(amount), 0) AS amount '
                'FROM expenses WHERE owner_id = %s '
                'GROUP BY category ORDER BY amount DESC',
                owner_filter,
            )
            by_category = cursor.fetchall()
            cursor.execute(
                'SELECT mode, COUNT(*) AS count, COALESCE(SUM(amount), 0) AS amount '
                'FROM expenses WHERE owner_id = %s '
                'GROUP BY mode ORDER BY amount DESC',
                owner_filter,
            )
            by_mode = cursor.fetchall()
        return {
            'total_count': total['count'],
            'total_amount': float(total['amount']),
            'by_category': [
                {'category': row['category'], 'count': row['count'], 'amount': float(row['amount'])}
                for row in by_category
            ],
            'by_mode': [
                {'mode': row['mode'], 'count': row['count'], 'amount': float(row['amount'])}
                for row in by_mode
            ],
        }

    # ---- Users ----
    def _row_to_user(self, row) -> Dict[str, Any]:
        return {
            'id': row['id'],
            'username': row['username'],
            'password_hash': row['password_hash'],
            'expires_at': row.get('expires_at'),
            'partner_id': row.get('partner_id') or '',
            'couple_space_id': row.get('couple_space_id') or '',
            'is_admin': int(bool(row.get('is_admin'))),
            'token_version': int(row.get('token_version') or 0),
            'failed_login_attempts': int(row.get('failed_login_attempts') or 0),
            'locked_until': row.get('locked_until'),
            'created_at': self._iso(row.get('created_at')),
        }

    def create_user(self, user_id: str, username: str, password_hash: str, expires_at: str = None) -> dict:
        created_at = datetime.now().isoformat()
        with self._connection() as cursor:
            # 注册是低频操作；表锁让“首个用户”判定与无主数据认领保持原子性。
            cursor.execute('LOCK TABLE users IN EXCLUSIVE MODE')
            cursor.execute('SELECT COUNT(*) AS count FROM users')
            count = cursor.fetchone()['count']
            is_admin = 1 if (count == 0 or username in _env_admin_usernames()) else 0
            cursor.execute("""
                INSERT INTO users (
                    id, username, password_hash, expires_at, created_at, is_admin, token_version
                ) VALUES (%s, %s, %s, %s, %s, %s, 0)
            """, (user_id, username, password_hash, expires_at, created_at, is_admin))
            if count == 0:
                cursor.execute(
                    "UPDATE records SET owner_id = %s WHERE owner_id = '' OR owner_id IS NULL",
                    (user_id,),
                )
                cursor.execute(
                    "UPDATE expenses SET owner_id = %s WHERE owner_id = '' OR owner_id IS NULL",
                    (user_id,),
                )
        return {
            'id': user_id,
            'username': username,
            'password_hash': password_hash,
            'expires_at': expires_at,
            'partner_id': '',
            'couple_space_id': '',
            'created_at': created_at,
            'is_admin': is_admin,
            'token_version': 0,
            'failed_login_attempts': 0,
            'locked_until': None,
        }

    def get_user_by_username(self, username: str) -> Optional[dict]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._USER_COLUMNS} FROM users WHERE username = %s',
                (username,),
            )
            row = cursor.fetchone()
        return self._row_to_user(row) if row else None

    def get_user_by_id(self, user_id: str) -> Optional[dict]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._USER_COLUMNS} FROM users WHERE id = %s',
                (user_id,),
            )
            row = cursor.fetchone()
        return self._row_to_user(row) if row else None

    def update_user_password(self, user_id: str, password_hash: str) -> None:
        with self._connection() as cursor:
            cursor.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))

    def bump_token_version(self, user_id: str) -> int:
        with self._connection() as cursor:
            cursor.execute(
                "UPDATE users SET token_version = COALESCE(token_version, 0) + 1 WHERE id = %s", (user_id,)
            )
            cursor.execute("SELECT token_version FROM users WHERE id = %s", (user_id,))
            row = cursor.fetchone()
            return int(row['token_version']) if row else 0

    def record_login_failure(self, user_id: str, threshold: int, locked_until: str) -> dict:
        with self._connection() as cursor:
            cursor.execute(f"""
                UPDATE users SET
                    failed_login_attempts = COALESCE(failed_login_attempts, 0) + 1,
                    locked_until = CASE
                        WHEN COALESCE(failed_login_attempts, 0) + 1 >= %s THEN %s
                        ELSE locked_until
                    END
                WHERE id = %s
                RETURNING {self._USER_COLUMNS}
            """, (int(threshold), locked_until, user_id))
            row = cursor.fetchone()
        return self._row_to_user(row) if row else {}

    def reset_login_failures(self, user_id: str) -> None:
        with self._connection() as cursor:
            cursor.execute(
                "UPDATE users SET failed_login_attempts = 0, locked_until = NULL WHERE id = %s",
                (user_id,),
            )

    def claim_orphan_data(self, user_id: str) -> int:
        with self._connection() as cursor:
            cursor.execute(
                "UPDATE records SET owner_id = %s WHERE owner_id = '' OR owner_id IS NULL",
                (user_id,),
            )
            records_n = cursor.rowcount
            cursor.execute(
                "UPDATE expenses SET owner_id = %s WHERE owner_id = '' OR owner_id IS NULL",
                (user_id,),
            )
            expenses_n = cursor.rowcount
        return int(records_n or 0) + int(expenses_n or 0)

    def list_users(self) -> list:
        with self._connection() as cursor:
            cursor.execute(
                'SELECT id, username, password_hash, expires_at, partner_id, couple_space_id, '
                'created_at, is_admin, token_version, failed_login_attempts, locked_until '
                'FROM users ORDER BY created_at ASC, id ASC'
            )
            return [dict(row) for row in cursor.fetchall()]

    def count_media_assets(self, owner_id: str) -> int:
        with self._connection() as cursor:
            cursor.execute('SELECT COUNT(*) AS count FROM media_assets WHERE owner_id = %s', (owner_id,))
            row = cursor.fetchone()
        return int(row['count']) if row else 0

    def list_media_assets(self, owner_id: str = None) -> list:
        with self._connection() as cursor:
            if owner_id is None:
                cursor.execute(
                    'SELECT filename, owner_id, created_at FROM media_assets '
                    'ORDER BY created_at ASC, filename ASC'
                )
            else:
                cursor.execute(
                    'SELECT filename, owner_id, created_at FROM media_assets '
                    'WHERE owner_id = %s ORDER BY created_at ASC, filename ASC',
                    (owner_id,),
                )
            rows = cursor.fetchall()
        records = []
        for row in rows:
            item = dict(row)
            item['created_at'] = self._iso(item.get('created_at'))
            records.append(item)
        return records

    # ---- User Features ----
    def get_user_features(self, owner_id: str) -> Dict[str, Any]:
        with self._connection() as cursor:
            cursor.execute(
                'SELECT feature_key, data_json FROM user_features WHERE owner_id = %s',
                (owner_id,),
            )
            rows = cursor.fetchall()
        return {
            row['feature_key']: self._json_value(row['data_json'], None)
            for row in rows
        }

    def save_user_feature(self, owner_id: str, feature_key: str, data: Any) -> None:
        from psycopg2.extras import Json

        feature_id = f'{owner_id}_{feature_key}'
        with self._connection() as cursor:
            cursor.execute("""
                INSERT INTO user_features (id, owner_id, feature_key, data_json, updated_at)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT(owner_id, feature_key) DO UPDATE SET
                    data_json = EXCLUDED.data_json,
                    updated_at = CURRENT_TIMESTAMP
            """, (feature_id, owner_id, feature_key, Json(data)))

    def delete_user_feature(self, owner_id: str, feature_key: str) -> None:
        with self._connection() as cursor:
            cursor.execute(
                'DELETE FROM user_features WHERE owner_id = %s AND feature_key = %s',
                (owner_id, feature_key),
            )

    # ---- Couple Space Pairing ----
    # ---- Share Links (只读分享) ----
    def _row_to_share_link(self, row) -> Dict[str, Any]:
        item = dict(row)
        item['created_at'] = self._iso(item.get('created_at'))
        item['expires_at'] = self._iso(item.get('expires_at'))
        item['high_score_only'] = int(bool(item.get('high_score_only')))
        item['revoked'] = int(bool(item.get('revoked')))
        item['failed_attempts'] = int(item.get('failed_attempts') or 0)
        item['locked_until'] = item.get('locked_until')
        return item

    def create_share_link(self, owner_id: str, token: str, mode_filter: str = 'all',
                          high_score_only: bool = False, password_hash: str = None,
                          expires_at: str = None) -> dict:
        now = datetime.now().isoformat()
        with self._connection() as cursor:
            cursor.execute("""
                INSERT INTO share_links (
                    token, owner_id, mode_filter, high_score_only,
                    password_hash, revoked, failed_attempts, locked_until,
                    created_at, expires_at
                ) VALUES (%s, %s, %s, %s, %s, 0, 0, NULL, %s, %s)
                ON CONFLICT(token) DO UPDATE SET
                    owner_id = EXCLUDED.owner_id,
                    mode_filter = EXCLUDED.mode_filter,
                    high_score_only = EXCLUDED.high_score_only,
                    password_hash = EXCLUDED.password_hash,
                    revoked = 0,
                    failed_attempts = 0,
                    locked_until = NULL,
                    created_at = EXCLUDED.created_at,
                    expires_at = EXCLUDED.expires_at
            """, (
                token,
                owner_id,
                mode_filter or 'all',
                1 if high_score_only else 0,
                password_hash,
                now,
                expires_at,
            ))
        return {
            'token': token,
            'owner_id': owner_id,
            'mode_filter': mode_filter or 'all',
            'high_score_only': bool(high_score_only),
            'password_hash': password_hash,
            'revoked': False,
            'failed_attempts': 0,
            'locked_until': None,
            'created_at': now,
            'expires_at': expires_at,
        }

    def get_share_link(self, token: str) -> Optional[dict]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._SHARE_COLUMNS} FROM share_links WHERE token = %s',
                (token,),
            )
            row = cursor.fetchone()
        return self._row_to_share_link(row) if row else None

    def list_share_links(self, owner_id: str) -> list:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._SHARE_COLUMNS} FROM share_links '
                'WHERE owner_id = %s AND revoked = 0 ORDER BY created_at DESC',
                (owner_id,),
            )
            rows = cursor.fetchall()
        return [self._row_to_share_link(row) for row in rows]

    def revoke_share_link(self, token: str, owner_id: str) -> bool:
        with self._connection() as cursor:
            cursor.execute(
                'UPDATE share_links SET revoked = 1 WHERE token = %s AND owner_id = %s',
                (token, owner_id),
            )
            return cursor.rowcount > 0

    def record_share_password_failure(self, token: str, threshold: int, locked_until: str) -> dict:
        with self._connection() as cursor:
            cursor.execute(f"""
                UPDATE share_links SET
                    failed_attempts = COALESCE(failed_attempts, 0) + 1,
                    locked_until = CASE
                        WHEN COALESCE(failed_attempts, 0) + 1 >= %s THEN %s
                        ELSE locked_until
                    END
                WHERE token = %s
                RETURNING {self._SHARE_COLUMNS}
            """, (int(threshold), locked_until, token))
            row = cursor.fetchone()
        return self._row_to_share_link(row) if row else {}

    def reset_share_password_failures(self, token: str) -> None:
        with self._connection() as cursor:
            cursor.execute(
                "UPDATE share_links SET failed_attempts = 0, locked_until = NULL WHERE token = %s",
                (token,),
            )

    # ---- Media Assets Ownership ----
    def register_media_asset(self, filename: str, owner_id: str) -> None:
        if not filename or not owner_id:
            return
        filename = os.path.basename(filename)
        with self._connection() as cursor:
            cursor.execute("""
                INSERT INTO media_assets (filename, owner_id, created_at)
                VALUES (%s, %s, %s)
                ON CONFLICT(filename) DO UPDATE SET
                    owner_id = EXCLUDED.owner_id,
                    created_at = EXCLUDED.created_at
            """, (filename, owner_id, datetime.now().isoformat()))

    def cloud_object_is_referenced(self, provider: str, key: str) -> bool:
        if not provider or not key:
            return False
        with self._connection() as cursor:
            cursor.execute('SELECT metadata FROM records')
            rows = cursor.fetchall()
        for row in rows:
            metadata = self._json_value(row.get('metadata'), {})
            if _metadata_uses_cloud_object(metadata, provider, key):
                return True
        return False

    def check_media_access(self, filename: str, user_id: str) -> bool:
        if not filename or not user_id:
            return False
        filename = os.path.basename(filename)
        with self._connection() as cursor:
            cursor.execute(
                'SELECT owner_id FROM media_assets WHERE filename = %s',
                (filename,),
            )
            asset = cursor.fetchone()
            if asset:
                return asset['owner_id'] == user_id

            cursor.execute('SELECT COUNT(*) AS count FROM users')
            if cursor.fetchone()['count'] == 0:
                return True

            cursor.execute(
                'SELECT images, metadata FROM records WHERE owner_id = %s',
                (user_id,),
            )
            rows = cursor.fetchall()
            for row in rows:
                images = self._json_value(row.get('images'), [])
                if isinstance(images, list) and any(
                    _image_matches_filename(image, filename) for image in images
                ):
                    return True
                metadata = self._json_value(row.get('metadata'), {})
                if _metadata_references_local_filename(metadata, filename):
                    return True
            return False

    def unregister_media_asset(self, filename: str, owner_id: str) -> None:
        if not isinstance(filename, str) or not filename or not owner_id:
            return
        filename = os.path.basename(filename)
        with self._connection() as cursor:
            cursor.execute(
                'DELETE FROM media_assets WHERE filename = %s AND owner_id = %s',
                (filename, owner_id),
            )




def create_record_store(metadata_file: str = None) -> RecordStore:
    """根据 DB_TYPE 创建记录存储。DB_TYPE=json 可强制使用旧 JSON 文件。"""
    db_type = os.environ.get('DB_TYPE', DB_CONFIG['type']).lower()
    if db_type == 'json':
        if not metadata_file:
            metadata_file = os.path.join(os.path.dirname(__file__), 'records.json')
        return JsonRecordStore(metadata_file)
    if db_type == 'sqlite':
        db_path = os.environ.get('DB_NAME', DB_CONFIG['name'])
        return SQLiteRecordStore(db_path, metadata_file)
    if db_type in ('postgres', 'postgresql'):
        config = dict(DB_CONFIG)
        config.update({
            'type': db_type,
            'host': os.environ.get('DB_HOST', config['host']),
            'port': int(os.environ.get('DB_PORT', config['port'])),
            'name': os.environ.get('DB_NAME') or 'foodtime_machine',
            'user': os.environ.get('DB_USER', config['user']),
            'password': os.environ.get('DB_PASSWORD', config['password']),
            'connect_timeout': int(os.environ.get('DB_CONNECT_TIMEOUT', config['connect_timeout'])),
            'sslmode': os.environ.get('DB_SSLMODE', config['sslmode']),
        })
        return PostgresRecordStore(config)
    raise ValueError(f"Unsupported DB_TYPE: {db_type}")

# ========== 云存储配置 ==========
STORAGE_CONFIG = {
    'provider': os.environ.get('STORAGE_PROVIDER', 'local'),  # local, aliyun, tencent, qiniu, aws, gcp, azure
    
    # 阿里云OSS
    'aliyun': {
        'access_key': os.environ.get('ALIYUN_ACCESS_KEY', ''),
        'secret_key': os.environ.get('ALIYUN_SECRET_KEY', ''),
        'bucket': os.environ.get('ALIYUN_BUCKET', ''),
        'endpoint': os.environ.get('ALIYUN_ENDPOINT', 'oss-cn-hangzhou.aliyuncs.com'),
        'domain': os.environ.get('ALIYUN_DOMAIN', ''),
    },
    
    # 腾讯云COS
    'tencent': {
        'secret_id': os.environ.get('TENCENT_SECRET_ID', ''),
        'secret_key': os.environ.get('TENCENT_SECRET_KEY', ''),
        'bucket': os.environ.get('TENCENT_BUCKET', ''),
        'region': os.environ.get('TENCENT_REGION', 'ap-guangzhou'),
        'domain': os.environ.get('TENCENT_DOMAIN', ''),
    },
    
    # 七牛云
    'qiniu': {
        'access_key': os.environ.get('QINIU_ACCESS_KEY', ''),
        'secret_key': os.environ.get('QINIU_SECRET_KEY', ''),
        'bucket': os.environ.get('QINIU_BUCKET', ''),
        'domain': os.environ.get('QINIU_DOMAIN', ''),
    },
    
    # AWS S3
    'aws': {
        'access_key': os.environ.get('AWS_ACCESS_KEY', ''),
        'secret_key': os.environ.get('AWS_SECRET_KEY', ''),
        'bucket': os.environ.get('AWS_BUCKET', ''),
        'region': os.environ.get('AWS_REGION', 'us-east-1'),
        'domain': os.environ.get('AWS_DOMAIN', ''),
    },
    
    # Google Cloud Storage
    'gcp': {
        'project_id': os.environ.get('GCP_PROJECT_ID', ''),
        'bucket': os.environ.get('GCP_BUCKET', ''),
        'credentials': os.environ.get('GCP_CREDENTIALS', ''),
    },
    
    # Azure Blob Storage
    'azure': {
        'account_name': os.environ.get('AZURE_ACCOUNT_NAME', ''),
        'account_key': os.environ.get('AZURE_ACCOUNT_KEY', ''),
        'container': os.environ.get('AZURE_CONTAINER', ''),
    },
}


SECRET_CONFIG_KEYS = {
    'amapKey', 'baiduKey', 'tencentKey', 'bingKey',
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


def _get_secrets_file() -> str:
    return RUNTIME_SECRETS_FILE


def load_runtime_config() -> Dict[str, Any]:
    """读取设置页保存的运行时配置（合并非机密偏好与独立权限的机密配置文件）。"""
    config = {}
    if os.path.exists(RUNTIME_CONFIG_FILE):
        try:
            with open(RUNTIME_CONFIG_FILE, 'r', encoding='utf-8') as f:
                config.update(json.load(f))
        except (OSError, json.JSONDecodeError):
            pass

    sec_file = _get_secrets_file()
    if os.path.exists(sec_file):
        try:
            with open(sec_file, 'r', encoding='utf-8') as f:
                config.update(json.load(f))
        except (OSError, json.JSONDecodeError):
            pass

    return config


def save_runtime_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """保存设置页配置：分离普通偏好写入 runtime_config.json，敏感机密写入独立的 runtime_secrets.json。"""
    current = load_runtime_config()
    current.update(config)

    preferences = {}
    secrets = {}
    for k, v in current.items():
        if k in SECRET_CONFIG_KEYS:
            secrets[k] = v
        else:
            preferences[k] = v

    _atomic_json_write(RUNTIME_CONFIG_FILE, preferences)
    sec_file = _get_secrets_file()
    _atomic_json_write(sec_file, secrets)
    try:
        os.chmod(sec_file, 0o600)
    except Exception:
        pass

    return current


def remove_runtime_config_keys(keys) -> list:
    """从运行时配置中删除指定键（下线功能的一次性清理），返回被删除的键。"""
    current = load_runtime_config()
    removed = [key for key in keys if key in current]
    if not removed:
        return []
    for key in removed:
        current.pop(key, None)
    preferences = {k: v for k, v in current.items() if k not in SECRET_CONFIG_KEYS}
    secrets = {k: v for k, v in current.items() if k in SECRET_CONFIG_KEYS}
    _atomic_json_write(RUNTIME_CONFIG_FILE, preferences)
    _atomic_json_write(_get_secrets_file(), secrets)
    return sorted(removed)


def get_storage_config() -> Dict[str, Any]:
    """合并环境变量和运行时配置，环境变量缺省时允许设置页配置生效。"""
    runtime = load_runtime_config()
    config = json.loads(json.dumps(STORAGE_CONFIG))
    if runtime.get('storageProvider'):
        config['provider'] = runtime['storageProvider']

    mappings = {
        'aliyun': {
            'aliyunAccessKey': 'access_key',
            'aliyunSecretKey': 'secret_key',
            'aliyunBucket': 'bucket',
            'aliyunEndpoint': 'endpoint',
            'aliyunDomain': 'domain',
        },
        'tencent': {
            'tencentSecretId': 'secret_id',
            'tencentSecretKey': 'secret_key',
            'tencentBucket': 'bucket',
            'tencentRegion': 'region',
            'tencentDomain': 'domain',
        },
        'qiniu': {
            'qiniuAccessKey': 'access_key',
            'qiniuSecretKey': 'secret_key',
            'qiniuBucket': 'bucket',
            'qiniuDomain': 'domain',
        },
        'aws': {
            'awsAccessKey': 'access_key',
            'awsSecretKey': 'secret_key',
            'awsBucket': 'bucket',
            'awsRegion': 'region',
            'awsDomain': 'domain',
        },
        'gcp': {
            'gcpProjectId': 'project_id',
            'gcpBucket': 'bucket',
            'gcpCredentials': 'credentials',
        },
        'azure': {
            'azureAccountName': 'account_name',
            'azureAccountKey': 'account_key',
            'azureContainer': 'container',
        },
    }

    for provider, provider_mapping in mappings.items():
        for runtime_key, config_key in provider_mapping.items():
            if runtime.get(runtime_key):
                config[provider][config_key] = runtime[runtime_key]
    return config

# ========== 云存储接口 ==========
class StorageProvider:
    """云存储接口基类"""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
    
    def upload(self, file_path: str, key: str) -> str:
        """上传文件，返回访问URL"""
        raise NotImplementedError
    
    def delete(self, key: str) -> bool:
        """删除文件"""
        raise NotImplementedError
    
    def get_url(self, key: str) -> str:
        """获取文件访问URL"""
        raise NotImplementedError


class LocalStorage(StorageProvider):
    """本地存储"""
    
    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.upload_dir = config.get('upload_dir', 'uploads')
        os.makedirs(self.upload_dir, exist_ok=True)
    
    def upload(self, file_path: str, key: str) -> str:
        import shutil
        dest = os.path.join(self.upload_dir, key)
        shutil.copy2(file_path, dest)
        return f'/uploads/{key}'
    
    def delete(self, key: str) -> bool:
        path = os.path.join(self.upload_dir, key)
        if os.path.exists(path):
            os.remove(path)
            return True
        return False
    
    def get_url(self, key: str) -> str:
        return f'/uploads/{key}'


class AliyunOSS(StorageProvider):
    """阿里云OSS"""
    
    def upload(self, file_path: str, key: str) -> str:
        import oss2
        auth = oss2.Auth(self.config['access_key'], self.config['secret_key'])
        bucket = oss2.Bucket(auth, self.config['endpoint'], self.config['bucket'])
        
        with open(file_path, 'rb') as f:
            bucket.put_object(key, f)
        
        return self.get_url(key)
    
    def delete(self, key: str) -> bool:
        import oss2
        auth = oss2.Auth(self.config['access_key'], self.config['secret_key'])
        bucket = oss2.Bucket(auth, self.config['endpoint'], self.config['bucket'])
        bucket.delete_object(key)
        return True
    
    def get_url(self, key: str) -> str:
        domain = self.config.get('domain', f"https://{self.config['bucket']}.{self.config['endpoint']}")
        return f"{domain}/{key}"


class TencentCOS(StorageProvider):
    """腾讯云COS"""
    
    def upload(self, file_path: str, key: str) -> str:
        from qcloud_cos import CosConfig, CosS3Client
        
        config = CosConfig(
            Region=self.config['region'],
            SecretId=self.config['secret_id'],
            SecretKey=self.config['secret_key']
        )
        client = CosS3Client(config)
        
        with open(file_path, 'rb') as f:
            client.put_object(
                Bucket=self.config['bucket'],
                Body=f,
                Key=key
            )
        
        return self.get_url(key)
    
    def delete(self, key: str) -> bool:
        from qcloud_cos import CosConfig, CosS3Client
        
        config = CosConfig(
            Region=self.config['region'],
            SecretId=self.config['secret_id'],
            SecretKey=self.config['secret_key']
        )
        client = CosS3Client(config)
        client.delete_object(Bucket=self.config['bucket'], Key=key)
        return True
    
    def get_url(self, key: str) -> str:
        domain = self.config.get('domain', f"https://{self.config['bucket']}.cos.{self.config['region']}.myqcloud.com")
        return f"{domain}/{key}"


class QiniuStorage(StorageProvider):
    """七牛云存储"""
    
    def upload(self, file_path: str, key: str) -> str:
        from qiniu import Auth, put_file
        
        q = Auth(self.config['access_key'], self.config['secret_key'])
        token = q.upload_token(self.config['bucket'], key)
        
        ret, _ = put_file(token, key, file_path)
        return self.get_url(key)
    
    def delete(self, key: str) -> bool:
        from qiniu import Auth, BucketManager
        
        q = Auth(self.config['access_key'], self.config['secret_key'])
        bucket = BucketManager(q)
        bucket.delete(self.config['bucket'], key)
        return True
    
    def get_url(self, key: str) -> str:
        domain = self.config.get('domain', f"https://{self.config['bucket']}.qiniucdn.com")
        return f"{domain}/{key}"


class AWSS3(StorageProvider):
    """AWS S3"""
    
    def upload(self, file_path: str, key: str) -> str:
        import boto3
        
        s3 = boto3.client(
            's3',
            aws_access_key_id=self.config['access_key'],
            aws_secret_access_key=self.config['secret_key'],
            region_name=self.config['region']
        )
        
        s3.upload_file(file_path, self.config['bucket'], key)
        return self.get_url(key)
    
    def delete(self, key: str) -> bool:
        import boto3
        
        s3 = boto3.client(
            's3',
            aws_access_key_id=self.config['access_key'],
            aws_secret_access_key=self.config['secret_key'],
            region_name=self.config['region']
        )
        
        s3.delete_object(Bucket=self.config['bucket'], Key=key)
        return True
    
    def get_url(self, key: str) -> str:
        domain = self.config.get('domain', f"https://{self.config['bucket']}.s3.{self.config['region']}.amazonaws.com")
        return f"{domain}/{key}"


class GCPStorage(StorageProvider):
    """Google Cloud Storage"""
    
    def upload(self, file_path: str, key: str) -> str:
        from google.cloud import storage
        
        client = storage.Client.from_service_account_json(self.config['credentials'])
        bucket = client.bucket(self.config['bucket'])
        blob = bucket.blob(key)
        blob.upload_from_filename(file_path)
        
        return self.get_url(key)
    
    def delete(self, key: str) -> bool:
        from google.cloud import storage
        
        client = storage.Client.from_service_account_json(self.config['credentials'])
        bucket = client.bucket(self.config['bucket'])
        blob = bucket.blob(key)
        blob.delete()
        return True
    
    def get_url(self, key: str) -> str:
        return f"https://storage.googleapis.com/{self.config['bucket']}/{key}"


class AzureBlob(StorageProvider):
    """Azure Blob Storage"""
    
    def upload(self, file_path: str, key: str) -> str:
        from azure.storage.blob import BlobServiceClient
        
        connect_str = f"DefaultEndpointsProtocol=https;AccountName={self.config['account_name']};AccountKey={self.config['account_key']};EndpointSuffix=core.windows.net"
        blob_service_client = BlobServiceClient.from_connection_string(connect_str)
        container_client = blob_service_client.get_container_client(self.config['container'])
        
        with open(file_path, 'rb') as data:
            container_client.upload_blob(name=key, data=data)
        
        return self.get_url(key)
    
    def delete(self, key: str) -> bool:
        from azure.storage.blob import BlobServiceClient
        
        connect_str = f"DefaultEndpointsProtocol=https;AccountName={self.config['account_name']};AccountKey={self.config['account_key']};EndpointSuffix=core.windows.net"
        blob_service_client = BlobServiceClient.from_connection_string(connect_str)
        container_client = blob_service_client.get_container_client(self.config['container'])
        
        blob_client = container_client.get_blob_client(key)
        blob_client.delete_blob()
        return True
    
    def get_url(self, key: str) -> str:
        return f"https://{self.config['account_name']}.blob.core.windows.net/{self.config['container']}/{key}"


def create_storage(provider_override: str = None) -> StorageProvider:
    """根据配置创建存储实例"""
    storage_config = get_storage_config()
    provider = provider_override or storage_config['provider']
    
    if provider == 'local':
        return LocalStorage({'upload_dir': 'uploads'})
    elif provider == 'aliyun':
        return AliyunOSS(storage_config['aliyun'])
    elif provider == 'tencent':
        return TencentCOS(storage_config['tencent'])
    elif provider == 'qiniu':
        return QiniuStorage(storage_config['qiniu'])
    elif provider == 'aws':
        return AWSS3(storage_config['aws'])
    elif provider == 'gcp':
        return GCPStorage(storage_config['gcp'])
    elif provider == 'azure':
        return AzureBlob(storage_config['azure'])
    else:
        raise ValueError(f"Unsupported storage provider: {provider}")

