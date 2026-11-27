"""
足迹 - 数据库模型和接口
支持多种数据库：SQLite（本地）、PostgreSQL、MySQL
支持多种云存储：阿里云OSS、腾讯云COS、七牛云、AWS S3、Google Cloud、Azure Blob
"""

import os
import json
import threading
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
class RecordStore:
    """记录存储接口，供 Flask API 使用。"""

    def list(self, mode: str = None, owner_id: str = None) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        raise NotImplementedError

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def delete(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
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

    # ---- Users ----
    def create_user(self, user_id: str, username: str, password_hash: str, expires_at: str = None) -> dict:
        raise NotImplementedError

    def get_user_by_username(self, username: str) -> Optional[dict]:
        raise NotImplementedError

    def get_user_by_id(self, user_id: str) -> Optional[dict]:
        raise NotImplementedError

    def claim_orphan_data(self, user_id: str) -> None:
        """把无主（旧版本导入）的数据归给指定用户，仅在数据尚无属主时执行。"""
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
    def create_couple_invite(self, owner_id: str, code: str, expires_at: str) -> dict:
        raise NotImplementedError

    def get_couple_invite(self, code: str) -> Optional[dict]:
        raise NotImplementedError

    def bind_couple_space(self, user_a_id: str, user_b_id: str, space_id: str) -> dict:
        raise NotImplementedError

    def get_couple_status(self, user_id: str) -> dict:
        raise NotImplementedError

    def unbind_couple_space(self, user_id: str) -> bool:
        raise NotImplementedError

    # ---- Media Assets Ownership ----
    def register_media_asset(self, filename: str, owner_id: str) -> None:
        """登记媒体文件的属主。"""
        raise NotImplementedError

    def check_media_access(self, filename: str, user_id: str) -> bool:
        """检查用户对媒体文件的访问授权。"""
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


class JsonRecordStore(RecordStore):
    """向后兼容的 JSON 文件存储。"""

    def __init__(self, metadata_file: str):
        self.metadata_file = metadata_file
        base_dir = os.path.dirname(metadata_file)
        os.makedirs(base_dir, exist_ok=True)
        self.users_file = os.path.join(base_dir, 'users.json')
        self.expenses_file = os.path.join(base_dir, 'expenses.json')
        self.features_file = os.path.join(base_dir, 'features.json')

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

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        records = self._load()
        if owner_id:
            records = [r for r in records if r.get('owner_id') == owner_id]
        return next((r for r in records if r.get('id') == record_id), None)

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        record = dict(record)
        if owner_id:
            record['owner_id'] = owner_id
        record['revision'] = record.get('revision') or 1
        records = self._load()
        records.insert(0, record)
        self._save(records)
        return record

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        records = self._load()
        for i, existing in enumerate(records):
            if existing.get('id') == record_id and (not owner_id or existing.get('owner_id') == owner_id):
                current_rev = existing.get('revision', 1)
                expected_rev = record.get('revision')
                if expected_rev is not None and expected_rev < current_rev:
                    conflict_rec = dict(record)
                    conflict_rec['_conflict'] = True
                    conflict_rec['_current_revision'] = current_rev
                    return conflict_rec
                record = dict(record)
                if owner_id:
                    record['owner_id'] = owner_id
                record['revision'] = current_rev + 1
                records[i] = record
                self._save(records)
                return record
        return None

    def delete(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        records = self._load()
        record = next(
            (r for r in records if r.get('id') == record_id and (not owner_id or r.get('owner_id') == owner_id)),
            None
        )
        if not record:
            return None
        self._save([r for r in records if r.get('id') != record_id])
        return record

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
        expenses = self._load_expenses()
        expenses.insert(0, expense)
        self._save_expenses(expenses)
        return expense

    def update_expense(self, expense_id: str, expense: dict, owner_id: str = None) -> Optional[dict]:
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
        }
        if not users:
            self.claim_orphan_data(user_id)
        users.append(user)
        self._save_users(users)
        return user

    def get_user_by_username(self, username: str) -> Optional[dict]:
        return next((u for u in self._load_users() if u.get('username') == username), None)

    def get_user_by_id(self, user_id: str) -> Optional[dict]:
        return next((u for u in self._load_users() if u.get('id') == user_id), None)

    def claim_orphan_data(self, user_id: str) -> None:
        """把无主（旧版本导入）的记录与费用归给第一个注册用户。"""
        records = self._load()
        changed = False
        for r in records:
            if not r.get('owner_id'):
                r['owner_id'] = user_id
                changed = True
        if changed:
            self._save(records)
        expenses = self._load_expenses()
        changed = False
        for e in expenses:
            if not e.get('owner_id'):
                e['owner_id'] = user_id
                changed = True
        if changed:
            self._save_expenses(expenses)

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

    def get_user_features(self, owner_id: str) -> Dict[str, Any]:
        return self._load_features().get(owner_id, {})

    def save_user_feature(self, owner_id: str, feature_key: str, data: Any) -> None:
        features = self._load_features()
        features.setdefault(owner_id, {})[feature_key] = data
        self._save_features(features)

    def delete_user_feature(self, owner_id: str, feature_key: str) -> None:
        features = self._load_features()
        if owner_id in features and feature_key in features[owner_id]:
            del features[owner_id][feature_key]
            self._save_features(features)

    def _load_couple_invites(self) -> list:
        invites_file = os.path.join(os.path.dirname(self.metadata_file), 'couple_invites.json')
        if os.path.exists(invites_file):
            try:
                with open(invites_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def _save_couple_invites(self, invites: list):
        invites_file = os.path.join(os.path.dirname(self.metadata_file), 'couple_invites.json')
        with open(invites_file, 'w', encoding='utf-8') as f:
            json.dump(invites, f, ensure_ascii=False, indent=2)

    def _load_couple_spaces(self) -> list:
        spaces_file = os.path.join(os.path.dirname(self.metadata_file), 'couple_spaces.json')
        if os.path.exists(spaces_file):
            try:
                with open(spaces_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def _save_couple_spaces(self, spaces: list):
        spaces_file = os.path.join(os.path.dirname(self.metadata_file), 'couple_spaces.json')
        with open(spaces_file, 'w', encoding='utf-8') as f:
            json.dump(spaces, f, ensure_ascii=False, indent=2)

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
        with open(links_file, 'w', encoding='utf-8') as f:
            json.dump(links, f, ensure_ascii=False, indent=2)

    def create_share_link(self, owner_id: str, token: str, mode_filter: str = 'all',
                          high_score_only: bool = False, password_hash: str = None,
                          expires_at: str = None) -> dict:
        links = [l for l in self._load_share_links() if l.get('token') != token]
        item = {
            'token': token,
            'owner_id': owner_id,
            'mode_filter': mode_filter or 'all',
            'high_score_only': bool(high_score_only),
            'password_hash': password_hash,
            'revoked': False,
            'created_at': datetime.now().isoformat(),
            'expires_at': expires_at
        }
        links.append(item)
        self._save_share_links(links)
        return item

    def get_share_link(self, token: str) -> Optional[dict]:
        for l in self._load_share_links():
            if l.get('token') == token:
                return l
        return None

    def list_share_links(self, owner_id: str) -> list:
        links = [l for l in self._load_share_links() if l.get('owner_id') == owner_id and not l.get('revoked')]
        links.sort(key=lambda l: l.get('created_at', ''), reverse=True)
        return links

    def revoke_share_link(self, token: str, owner_id: str) -> bool:
        links = self._load_share_links()
        found = False
        for l in links:
            if l.get('token') == token and l.get('owner_id') == owner_id:
                l['revoked'] = True
                found = True
        if found:
            self._save_share_links(links)
        return found

    def create_couple_invite(self, owner_id: str, code: str, expires_at: str) -> dict:
        invites = [i for i in self._load_couple_invites() if i.get('owner_id') != owner_id]
        item = {
            'code': code,
            'owner_id': owner_id,
            'created_at': datetime.now().isoformat(),
            'expires_at': expires_at
        }
        invites.append(item)
        self._save_couple_invites(invites)
        return item

    def get_couple_invite(self, code: str) -> Optional[dict]:
        now = datetime.now().isoformat()
        invites = self._load_couple_invites()
        for i in invites:
            if i.get('code') == code:
                if i.get('expires_at') > now:
                    return i
                return None
        return None

    def bind_couple_space(self, user_a_id: str, user_b_id: str, space_id: str) -> dict:
        spaces = self._load_couple_spaces()
        space_item = {
            'id': space_id,
            'user_a_id': user_a_id,
            'user_b_id': user_b_id,
            'created_at': datetime.now().isoformat()
        }
        spaces.append(space_item)
        self._save_couple_spaces(spaces)

        # Update users
        users = self._load_users()
        for u in users:
            if u.get('id') == user_a_id:
                u['partner_id'] = user_b_id
                u['couple_space_id'] = space_id
            elif u.get('id') == user_b_id:
                u['partner_id'] = user_a_id
                u['couple_space_id'] = space_id
        self._save_users(users)

        # Remove invites
        invites = [i for i in self._load_couple_invites() if i.get('owner_id') not in (user_a_id, user_b_id)]
        self._save_couple_invites(invites)
        return space_item

    def get_couple_status(self, user_id: str) -> dict:
        user = self.get_user_by_id(user_id)
        if not user or not user.get('couple_space_id'):
            return {'paired': False, 'couple_space_id': None, 'partner': None}
        partner = self.get_user_by_id(user.get('partner_id')) if user.get('partner_id') else None
        return {
            'paired': True,
            'couple_space_id': user.get('couple_space_id'),
            'partner': {
                'id': partner['id'],
                'username': partner['username']
            } if partner else None
        }

    def unbind_couple_space(self, user_id: str) -> bool:
        user = self.get_user_by_id(user_id)
        if not user or not user.get('couple_space_id'):
            return False
        partner_id = user.get('partner_id')
        users = self._load_users()
        for u in users:
            if u.get('id') in (user_id, partner_id):
                u['partner_id'] = ''
                u['couple_space_id'] = ''
        self._save_users(users)
        return True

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
        assets = self._load_media_assets()
        assets[filename] = {
            'owner_id': owner_id,
            'created_at': datetime.now().isoformat()
        }
        self._save_media_assets(assets)

    def check_media_access(self, filename: str, user_id: str) -> bool:
        if not filename or not user_id:
            return False
        filename = os.path.basename(filename)
        assets = self._load_media_assets()
        if filename in assets:
            owner_id = assets[filename].get('owner_id')
            if owner_id == user_id:
                return True
            status = self.get_couple_status(user_id)
            if status.get('paired') and status.get('partner') and status['partner'].get('id') == owner_id:
                return True
            return False

        users = self._load_users()
        if not users:
            return True

        status = self.get_couple_status(user_id)
        partner_id = status['partner'].get('id') if (status.get('paired') and status.get('partner')) else None
        target_owners = {user_id}
        if partner_id:
            target_owners.add(partner_id)

        records = self._load_records()
        for r in records:
            if r.get('owner_id') in target_owners:
                images = r.get('images', [])
                if any(filename in str(img) for img in images):
                    return True
                meta_images = r.get('metadata', {}).get('images', [])
                if any(filename in str(m) for m in meta_images):
                    return True
        return False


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
        self._init_couple_tables()

    def _init_users_table(self):
        """Create users table for authentication."""
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    expires_at TEXT,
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

    def _init_couple_tables(self):
        """Create couple invites and couple spaces table."""
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS couple_invites (
                    code TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS couple_spaces (
                    id TEXT PRIMARY KEY,
                    user_a_id TEXT NOT NULL,
                    user_b_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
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
                    created_at TEXT NOT NULL,
                    expires_at TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_couple_invites_owner ON couple_invites(owner_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_couple_spaces_users ON couple_spaces(user_a_id, user_b_id)")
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

    def _upsert(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        tags = record.get('tags', [])
        metadata = record.get('metadata', {})
        images = record.get('images', [])
        created_at = record.get('createdAt') or record.get('created_at') or datetime.now().isoformat()
        updated_at = record.get('updatedAt') or record.get('updated_at') or datetime.now().isoformat()
        owner = owner_id or record.get('owner_id') or ''

        # 乐观锁版本检查
        existing = None
        if record.get('id'):
            with self._connect() as conn:
                existing_row = conn.execute("SELECT * FROM records WHERE id = ?", (record['id'],)).fetchone()
                if existing_row:
                    existing = self._row_to_record(existing_row)

        expected_rev = record.get('revision')
        current_rev = existing.get('revision', 1) if existing else 1
        if existing and expected_rev is not None and expected_rev < current_rev:
            conflict_rec = dict(record)
            conflict_rec['_conflict'] = True
            conflict_rec['_current_revision'] = current_rev
            return conflict_rec

        new_rev = (current_rev + 1) if existing else 1
        record['revision'] = new_rev

        with self._connect() as conn:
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
                rows = conn.execute("SELECT * FROM records WHERE mode = ? AND (owner_id = ? OR owner_id = '') ORDER BY date DESC, created_at DESC", (mode, owner_id or '')).fetchall()
            else:
                rows = conn.execute("SELECT * FROM records WHERE owner_id = ? OR owner_id = '' ORDER BY date DESC, created_at DESC", (owner_id or '',)).fetchall()
        return [self._row_to_record(row) for row in rows]

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM records WHERE id = ? AND (owner_id = ? OR owner_id = '')", (record_id, owner_id or '')).fetchone()
        return self._row_to_record(row) if row else None

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        return self._upsert(record, owner_id)

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        if not self.get(record_id, owner_id):
            return None
        return self._upsert(record, owner_id)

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
                    "SELECT * FROM expenses WHERE record_id = ? AND (owner_id = ? OR owner_id = '') ORDER BY date DESC, created_at DESC",
                    (record_id, owner_id or '')
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM expenses WHERE owner_id = ? OR owner_id = '' ORDER BY date DESC, created_at DESC",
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
            row = conn.execute("SELECT * FROM expenses WHERE id = ? AND (owner_id = ? OR owner_id = '')", (expense_id, owner_id or '')).fetchone()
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
            row = conn.execute("SELECT * FROM expenses WHERE id = ? AND (owner_id = ? OR owner_id = '')", (expense_id, owner_id or '')).fetchone()
        return dict(row) if row else None

    def get_expense_stats(self, owner_id: str = None) -> dict:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM expenses WHERE owner_id = ? OR owner_id = ''", (owner_id or '',)).fetchone()
            by_category = conn.execute(
                "SELECT category, COUNT(*), COALESCE(SUM(amount), 0) FROM expenses WHERE owner_id = ? OR owner_id = '' GROUP BY category ORDER BY SUM(amount) DESC",
                (owner_id or '',)
            ).fetchall()
            by_mode = conn.execute(
                "SELECT mode, COUNT(*), COALESCE(SUM(amount), 0) FROM expenses WHERE owner_id = ? OR owner_id = '' GROUP BY mode ORDER BY SUM(amount) DESC",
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
                INSERT INTO users (id, username, password_hash, expires_at, created_at, is_admin)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (user_id, username, password_hash, expires_at, created_at, is_admin))
            if count == 0:
                conn.execute("UPDATE records SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,))
                conn.execute("UPDATE expenses SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,))
        return {'id': user_id, 'username': username, 'password_hash': password_hash,
                'expires_at': expires_at, 'created_at': created_at, 'is_admin': is_admin}

    def get_user_by_username(self, username: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None

    def get_user_by_id(self, user_id: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def claim_orphan_data(self, user_id: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE records SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,))
            conn.execute("UPDATE expenses SET owner_id = ? WHERE owner_id = '' OR owner_id IS NULL", (user_id,))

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
    def create_couple_invite(self, owner_id: str, code: str, expires_at: str) -> dict:
        now = datetime.now().isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM couple_invites WHERE owner_id = ?", (owner_id,))
            conn.execute("""
                INSERT INTO couple_invites (code, owner_id, created_at, expires_at)
                VALUES (?, ?, ?, ?)
            """, (code, owner_id, now, expires_at))
            conn.commit()
        return {'code': code, 'owner_id': owner_id, 'created_at': now, 'expires_at': expires_at}

    # ---- Share Links (只读分享) ----
    def create_share_link(self, owner_id: str, token: str, mode_filter: str = 'all',
                          high_score_only: bool = False, password_hash: str = None,
                          expires_at: str = None) -> dict:
        now = datetime.now().isoformat()
        with self._connect() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO share_links
                    (token, owner_id, mode_filter, high_score_only, password_hash, revoked, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?)
            """, (token, owner_id, mode_filter or 'all', 1 if high_score_only else 0,
                  password_hash, now, expires_at))
            conn.commit()
        return {
            'token': token, 'owner_id': owner_id, 'mode_filter': mode_filter or 'all',
            'high_score_only': bool(high_score_only), 'password_hash': password_hash,
            'revoked': False, 'created_at': now, 'expires_at': expires_at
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

    def get_couple_invite(self, code: str) -> Optional[dict]:
        now = datetime.now().isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM couple_invites WHERE code = ?", (code,)).fetchone()
            if not row:
                return None
            item = dict(row)
            if item.get('expires_at') and item['expires_at'] < now:
                conn.execute("DELETE FROM couple_invites WHERE code = ?", (code,))
                conn.commit()
                return None
            return item

    def bind_couple_space(self, user_a_id: str, user_b_id: str, space_id: str) -> dict:
        now = datetime.now().isoformat()
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO couple_spaces (id, user_a_id, user_b_id, created_at)
                VALUES (?, ?, ?, ?)
            """, (space_id, user_a_id, user_b_id, now))
            conn.execute("UPDATE users SET partner_id = ?, couple_space_id = ? WHERE id = ?", (user_b_id, space_id, user_a_id))
            conn.execute("UPDATE users SET partner_id = ?, couple_space_id = ? WHERE id = ?", (user_a_id, space_id, user_b_id))
            conn.execute("DELETE FROM couple_invites WHERE owner_id IN (?, ?)", (user_a_id, user_b_id))
            conn.commit()
        return {'id': space_id, 'user_a_id': user_a_id, 'user_b_id': user_b_id, 'created_at': now}

    def get_couple_status(self, user_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                return {'paired': False, 'couple_space_id': None, 'partner': None}
            u = dict(row)
            couple_space_id = u.get('couple_space_id')
            partner_id = u.get('partner_id')
            if not couple_space_id or not partner_id:
                return {'paired': False, 'couple_space_id': None, 'partner': None}

            p_row = conn.execute("SELECT id, username FROM users WHERE id = ?", (partner_id,)).fetchone()
            partner = dict(p_row) if p_row else None
            return {
                'paired': True,
                'couple_space_id': couple_space_id,
                'partner': partner
            }

    def unbind_couple_space(self, user_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT partner_id, couple_space_id FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                return False
            u = dict(row)
            partner_id = u.get('partner_id')
            conn.execute("UPDATE users SET partner_id = '', couple_space_id = '' WHERE id = ?", (user_id,))
            if partner_id:
                conn.execute("UPDATE users SET partner_id = '', couple_space_id = '' WHERE id = ?", (partner_id,))
            conn.commit()
            return True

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

    def check_media_access(self, filename: str, user_id: str) -> bool:
        if not filename or not user_id:
            return False
        filename = os.path.basename(filename)
        with self._connect() as conn:
            row = conn.execute("SELECT owner_id FROM media_assets WHERE filename = ?", (filename,)).fetchone()
            if row:
                owner_id = row['owner_id']
                if owner_id == user_id:
                    return True
                status = self.get_couple_status(user_id)
                if status.get('paired') and status.get('partner') and status['partner'].get('id') == owner_id:
                    return True
                return False

            user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if user_count == 0:
                return True

            status = self.get_couple_status(user_id)
            partner_id = status['partner'].get('id') if (status.get('paired') and status.get('partner')) else None
            target_ids = [user_id]
            if partner_id:
                target_ids.append(partner_id)

            pattern = f"%{filename}%"
            placeholders = ','.join(['?'] * len(target_ids))
            query = f"SELECT id FROM records WHERE owner_id IN ({placeholders}) AND (images LIKE ? OR metadata LIKE ?)"
            match = conn.execute(query, target_ids + [pattern, pattern]).fetchone()
            return match is not None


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
        is_admin, created_at
    """
    _EXPENSE_COLUMNS = """
        id, record_id, mode, category, amount, currency, description, date,
        owner_id, created_at
    """
    _SHARE_COLUMNS = """
        token, owner_id, mode_filter, high_score_only, password_hash, revoked,
        created_at, expires_at
    """

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._init_tables()

    def _connect(self):
        import psycopg2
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
        }
        if self.config.get('sslmode'):
            options['sslmode'] = self.config['sslmode']
        return psycopg2.connect(**options)

    @contextmanager
    def _connection(self):
        """提交/回滚后始终关闭连接，避免 psycopg2 上下文管理器只管事务不管连接。"""
        conn = self._connect()
        try:
            with conn:
                with conn.cursor() as cursor:
                    yield cursor
        finally:
            conn.close()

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

    # ---- Migration from old payload schema ----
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
                CREATE TABLE IF NOT EXISTS couple_invites (
                    code TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS couple_spaces (
                    id TEXT PRIMARY KEY,
                    user_a_id TEXT NOT NULL,
                    user_b_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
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
                    created_at TEXT NOT NULL,
                    expires_at TEXT
                )
            """)

            self._ensure_record_columns(cursor)
            self._ensure_column(cursor, 'users', 'expires_at', 'TEXT')
            self._ensure_column(cursor, 'users', 'partner_id', "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(cursor, 'users', 'couple_space_id', "TEXT NOT NULL DEFAULT ''")
            admin_added = self._ensure_column(cursor, 'users', 'is_admin', 'INTEGER NOT NULL DEFAULT 0')
            if admin_added:
                cursor.execute("""
                    UPDATE users SET is_admin = 1
                    WHERE id = (
                        SELECT id FROM users ORDER BY created_at ASC, id ASC LIMIT 1
                    )
                """)
            self._ensure_column(cursor, 'expenses', 'owner_id', "TEXT NOT NULL DEFAULT ''")

            for statement in (
                'CREATE INDEX IF NOT EXISTS idx_records_mode ON records(mode)',
                'CREATE INDEX IF NOT EXISTS idx_records_date ON records(date)',
                'CREATE INDEX IF NOT EXISTS idx_records_location ON records(latitude, longitude)',
                'CREATE INDEX IF NOT EXISTS idx_records_owner_date ON records(owner_id, date DESC, created_at DESC)',
                'CREATE INDEX IF NOT EXISTS idx_expenses_owner_date ON expenses(owner_id, date DESC, created_at DESC)',
                'CREATE INDEX IF NOT EXISTS idx_features_owner ON user_features(owner_id)',
                'CREATE INDEX IF NOT EXISTS idx_couple_invites_owner ON couple_invites(owner_id)',
                'CREATE INDEX IF NOT EXISTS idx_couple_spaces_users ON couple_spaces(user_a_id, user_b_id)',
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

    def _upsert(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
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

        with self._connection() as cursor:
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
                if expected_rev < current_rev:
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
        query = f'SELECT {self._RECORD_COLUMNS} FROM records WHERE (owner_id = %s OR owner_id = %s)'
        params = [owner, '']
        if mode:
            query += ' AND mode = %s'
            params.append(mode)
        query += ' ORDER BY date DESC NULLS LAST, created_at DESC NULLS LAST'
        with self._connection() as cursor:
            cursor.execute(query, tuple(params))
            rows = cursor.fetchall()
        return [self._row_to_record(row) for row in rows]

    def get(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._RECORD_COLUMNS} FROM records '
                'WHERE id = %s AND (owner_id = %s OR owner_id = %s)',
                (record_id, owner_id or '', ''),
            )
            row = cursor.fetchone()
        return self._row_to_record(row) if row else None

    def create(self, record: Dict[str, Any], owner_id: str = None) -> Dict[str, Any]:
        return self._upsert(record, owner_id)

    def update(self, record_id: str, record: Dict[str, Any], owner_id: str = None) -> Optional[Dict[str, Any]]:
        if not self.get(record_id, owner_id):
            return None
        record['id'] = record_id
        return self._upsert(record, owner_id)

    def delete(self, record_id: str, owner_id: str = None) -> Optional[Dict[str, Any]]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._RECORD_COLUMNS} FROM records '
                'WHERE id = %s AND (owner_id = %s OR owner_id = %s) FOR UPDATE',
                (record_id, owner_id or '', ''),
            )
            row = cursor.fetchone()
            if not row:
                return None
            cursor.execute(
                'DELETE FROM records WHERE id = %s AND (owner_id = %s OR owner_id = %s)',
                (record_id, owner_id or '', ''),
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
            'WHERE (owner_id = %s OR owner_id = %s)'
        )
        params = [owner_id or '', '']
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
        owner_filter = (expense_id, owner_id or '', '')
        with self._connection() as cursor:
            cursor.execute(
                'SELECT id FROM expenses WHERE id = %s AND (owner_id = %s OR owner_id = %s) FOR UPDATE',
                owner_filter,
            )
            if not cursor.fetchone():
                return None
            cursor.execute("""
                UPDATE expenses SET
                    record_id = %s, mode = %s, category = %s, amount = %s,
                    currency = %s, description = %s, date = %s
                WHERE id = %s AND (owner_id = %s OR owner_id = %s)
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
        owner_filter = (expense_id, owner_id or '', '')
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._EXPENSE_COLUMNS} FROM expenses '
                'WHERE id = %s AND (owner_id = %s OR owner_id = %s) FOR UPDATE',
                owner_filter,
            )
            row = cursor.fetchone()
            if not row:
                return None
            cursor.execute(
                'DELETE FROM expenses WHERE id = %s AND (owner_id = %s OR owner_id = %s)',
                owner_filter,
            )
        return self._row_to_expense(row)

    def _get_expense_by_id(self, expense_id: str, owner_id: str = None) -> Optional[dict]:
        with self._connection() as cursor:
            cursor.execute(
                f'SELECT {self._EXPENSE_COLUMNS} FROM expenses '
                'WHERE id = %s AND (owner_id = %s OR owner_id = %s)',
                (expense_id, owner_id or '', ''),
            )
            row = cursor.fetchone()
        return self._row_to_expense(row) if row else None

    def get_expense_stats(self, owner_id: str = None) -> dict:
        owner_filter = (owner_id or '', '')
        with self._connection() as cursor:
            cursor.execute(
                'SELECT COUNT(*) AS count, COALESCE(SUM(amount), 0) AS amount '
                'FROM expenses WHERE owner_id = %s OR owner_id = %s',
                owner_filter,
            )
            total = cursor.fetchone()
            cursor.execute(
                'SELECT category, COUNT(*) AS count, COALESCE(SUM(amount), 0) AS amount '
                'FROM expenses WHERE owner_id = %s OR owner_id = %s '
                'GROUP BY category ORDER BY amount DESC',
                owner_filter,
            )
            by_category = cursor.fetchall()
            cursor.execute(
                'SELECT mode, COUNT(*) AS count, COALESCE(SUM(amount), 0) AS amount '
                'FROM expenses WHERE owner_id = %s OR owner_id = %s '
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
                    id, username, password_hash, expires_at, created_at, is_admin
                ) VALUES (%s, %s, %s, %s, %s, %s)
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

    def claim_orphan_data(self, user_id: str) -> None:
        with self._connection() as cursor:
            cursor.execute(
                "UPDATE records SET owner_id = %s WHERE owner_id = '' OR owner_id IS NULL",
                (user_id,),
            )
            cursor.execute(
                "UPDATE expenses SET owner_id = %s WHERE owner_id = '' OR owner_id IS NULL",
                (user_id,),
            )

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
    def create_couple_invite(self, owner_id: str, code: str, expires_at: str) -> dict:
        now = datetime.now().isoformat()
        with self._connection() as cursor:
            cursor.execute('DELETE FROM couple_invites WHERE owner_id = %s', (owner_id,))
            cursor.execute("""
                INSERT INTO couple_invites (code, owner_id, created_at, expires_at)
                VALUES (%s, %s, %s, %s)
            """, (code, owner_id, now, expires_at))
        return {'code': code, 'owner_id': owner_id, 'created_at': now, 'expires_at': expires_at}

    def get_couple_invite(self, code: str) -> Optional[dict]:
        now = datetime.now().isoformat()
        with self._connection() as cursor:
            cursor.execute(
                'SELECT code, owner_id, created_at, expires_at FROM couple_invites WHERE code = %s',
                (code,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            item = dict(row)
            item['created_at'] = self._iso(item.get('created_at'))
            item['expires_at'] = self._iso(item.get('expires_at'))
            if item.get('expires_at') and item['expires_at'] < now:
                cursor.execute('DELETE FROM couple_invites WHERE code = %s', (code,))
                return None
            return item

    def bind_couple_space(self, user_a_id: str, user_b_id: str, space_id: str) -> dict:
        now = datetime.now().isoformat()
        if user_a_id == user_b_id:
            return {'_conflict': True, 'error': '不能与自己配对'}
        with self._connection() as cursor:
            cursor.execute("""
                SELECT id, partner_id, couple_space_id FROM users
                WHERE id IN (%s, %s) ORDER BY id FOR UPDATE
            """, (user_a_id, user_b_id))
            rows = cursor.fetchall()
            if len(rows) != 2:
                return {'_conflict': True, 'error': '配对用户不存在'}
            if any(row.get('partner_id') or row.get('couple_space_id') for row in rows):
                return {'_conflict': True, 'error': '其中一方已绑定情侣空间，请刷新后重试'}

            cursor.execute("""
                INSERT INTO couple_spaces (id, user_a_id, user_b_id, created_at)
                VALUES (%s, %s, %s, %s)
            """, (space_id, user_a_id, user_b_id, now))
            cursor.execute(
                'UPDATE users SET partner_id = %s, couple_space_id = %s WHERE id = %s',
                (user_b_id, space_id, user_a_id),
            )
            cursor.execute(
                'UPDATE users SET partner_id = %s, couple_space_id = %s WHERE id = %s',
                (user_a_id, space_id, user_b_id),
            )
            cursor.execute(
                'DELETE FROM couple_invites WHERE owner_id IN (%s, %s)',
                (user_a_id, user_b_id),
            )
        return {'id': space_id, 'user_a_id': user_a_id, 'user_b_id': user_b_id, 'created_at': now}

    def _couple_status(self, cursor, user_id: str) -> dict:
        unpaired = {'paired': False, 'couple_space_id': None, 'partner': None}
        cursor.execute(
            'SELECT id, partner_id, couple_space_id FROM users WHERE id = %s',
            (user_id,),
        )
        user = cursor.fetchone()
        if not user or not user.get('couple_space_id') or not user.get('partner_id'):
            return unpaired
        cursor.execute(
            'SELECT id, username FROM users WHERE id = %s',
            (user['partner_id'],),
        )
        partner_row = cursor.fetchone()
        return {
            'paired': True,
            'couple_space_id': user['couple_space_id'],
            'partner': dict(partner_row) if partner_row else None,
        }

    def get_couple_status(self, user_id: str) -> dict:
        with self._connection() as cursor:
            return self._couple_status(cursor, user_id)

    def unbind_couple_space(self, user_id: str) -> bool:
        with self._connection() as cursor:
            cursor.execute(
                'SELECT partner_id FROM users WHERE id = %s FOR UPDATE',
                (user_id,),
            )
            user = cursor.fetchone()
            if not user:
                return False
            partner_id = user.get('partner_id')
            cursor.execute(
                "UPDATE users SET partner_id = '', couple_space_id = '' WHERE id = %s",
                (user_id,),
            )
            if partner_id:
                cursor.execute(
                    "UPDATE users SET partner_id = '', couple_space_id = '' WHERE id = %s",
                    (partner_id,),
                )
            return True

    # ---- Share Links (只读分享) ----
    def _row_to_share_link(self, row) -> Dict[str, Any]:
        item = dict(row)
        item['created_at'] = self._iso(item.get('created_at'))
        item['expires_at'] = self._iso(item.get('expires_at'))
        item['high_score_only'] = int(bool(item.get('high_score_only')))
        item['revoked'] = int(bool(item.get('revoked')))
        return item

    def create_share_link(self, owner_id: str, token: str, mode_filter: str = 'all',
                          high_score_only: bool = False, password_hash: str = None,
                          expires_at: str = None) -> dict:
        now = datetime.now().isoformat()
        with self._connection() as cursor:
            cursor.execute("""
                INSERT INTO share_links (
                    token, owner_id, mode_filter, high_score_only,
                    password_hash, revoked, created_at, expires_at
                ) VALUES (%s, %s, %s, %s, %s, 0, %s, %s)
                ON CONFLICT(token) DO UPDATE SET
                    owner_id = EXCLUDED.owner_id,
                    mode_filter = EXCLUDED.mode_filter,
                    high_score_only = EXCLUDED.high_score_only,
                    password_hash = EXCLUDED.password_hash,
                    revoked = 0,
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
                owner_id = asset['owner_id']
                if owner_id == user_id:
                    return True
                status = self._couple_status(cursor, user_id)
                return bool(
                    status.get('paired')
                    and status.get('partner')
                    and status['partner'].get('id') == owner_id
                )

            cursor.execute('SELECT COUNT(*) AS count FROM users')
            if cursor.fetchone()['count'] == 0:
                return True

            status = self._couple_status(cursor, user_id)
            partner_id = (
                status['partner'].get('id')
                if status.get('paired') and status.get('partner') else None
            )
            target_ids = [user_id]
            if partner_id:
                target_ids.append(partner_id)

            pattern = f'%{filename}%'
            placeholders = ','.join(['%s'] * len(target_ids))
            cursor.execute(
                f'SELECT id FROM records WHERE owner_id IN ({placeholders}) '
                'AND (images::text LIKE %s OR metadata::text LIKE %s) LIMIT 1',
                tuple(target_ids) + (pattern, pattern),
            )
            return cursor.fetchone() is not None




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

