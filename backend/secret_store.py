"""
足迹 - 持久化密钥文件工具

自动生成型密钥（如 JWT 签名密钥）必须原子创建并落盘：多个 worker 同时启动时
只能有一个进程写入新密钥，其他进程读取同一个结果；创建或刷盘失败时宁可报错，
也不能返回一个未持久化的密钥（否则重启后所有 Token 失效）。
"""

import os
import secrets
import time

_RETRY_SECONDS = 1.0
_RETRY_INTERVAL = 0.02

_PERSIST_ERROR = '无法持久化 JWT 密钥，请设置 JWT_SECRET_KEY'


def _read_secret(path: str) -> str:
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return handle.read().strip()
    except OSError:
        return ''


def _best_effort_chmod(path: str) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_or_create_secret(path: str) -> str:
    """读取密钥；文件不存在或为空时原子创建。

    - 已有非空文件：尽力收紧权限为 0600 后返回内容。
    - 首次创建：O_CREAT|O_EXCL 保证只有一个进程写入，写入后 fsync。
    - 竞争失败（FileExistsError）：在约 1 秒内轮询读取胜者写入的内容；
      若仍为空则删除空文件后重试一次创建。
    - 创建/写入/fsync 失败：抛出 RuntimeError，绝不返回未持久化的密钥。
    """
    parent = os.path.dirname(path)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(_PERSIST_ERROR) from exc

    saved = _read_secret(path)
    if saved:
        _best_effort_chmod(path)
        return saved

    generated = secrets.token_hex(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # 另一个进程抢先创建：等待它写入完成。
        deadline = time.monotonic() + _RETRY_SECONDS
        while time.monotonic() < deadline:
            saved = _read_secret(path)
            if saved:
                _best_effort_chmod(path)
                return saved
            time.sleep(_RETRY_INTERVAL)
        # 胜者留下了空文件（异常退出）：移除后重试一次创建。
        try:
            os.remove(path)
        except OSError:
            pass
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as exc:
            raise RuntimeError(_PERSIST_ERROR) from exc
    except OSError as exc:
        raise RuntimeError(_PERSIST_ERROR) from exc

    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(generated)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        try:
            os.remove(path)
        except OSError:
            pass
        raise RuntimeError(_PERSIST_ERROR) from exc

    return generated
