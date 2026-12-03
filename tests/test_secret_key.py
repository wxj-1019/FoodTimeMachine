"""JWT 密钥原子创建、复用与失败保护测试。"""
import multiprocessing
import os
import stat
import string

import pytest

from backend.secret_store import load_or_create_secret


def _worker(path, queue):
    from backend.secret_store import load_or_create_secret as load
    queue.put(load(path))


def _spawn_key(path):
    context = multiprocessing.get_context('spawn')
    queue = context.Queue()
    process = context.Process(target=_worker, args=(path, queue))
    process.start()
    try:
        key = queue.get(timeout=30)
    finally:
        process.join(timeout=30)
    assert process.exitcode == 0
    return key


def _is_hex64(value):
    return isinstance(value, str) and len(value) == 64 and all(char in string.hexdigits for char in value)


def test_spawned_workers_agree_on_one_persisted_key(tmp_path):
    path = str(tmp_path / '.jwt_secret')

    first = _spawn_key(path)
    second = _spawn_key(path)

    assert _is_hex64(first)
    assert first == second
    with open(path, 'r', encoding='utf-8') as handle:
        assert handle.read().strip() == first


def test_existing_secret_file_is_reused(tmp_path):
    path = tmp_path / '.jwt_secret'
    existing = 'a' * 64
    path.write_text(existing, encoding='utf-8')

    assert load_or_create_secret(str(path)) == existing
    assert path.read_text(encoding='utf-8') == existing


def test_empty_secret_file_is_replaced_with_a_persisted_key(tmp_path):
    path = tmp_path / '.jwt_secret'
    path.write_text('', encoding='utf-8')

    key = load_or_create_secret(str(path))

    assert _is_hex64(key)
    assert path.read_text(encoding='utf-8').strip() == key


def test_creation_failure_raises_instead_of_returning_unpersisted_key(tmp_path, monkeypatch):
    path = str(tmp_path / '.jwt_secret')

    def failing_open(*args, **kwargs):
        raise OSError('creation denied')

    monkeypatch.setattr(os, 'open', failing_open)
    with pytest.raises(RuntimeError, match='JWT'):
        load_or_create_secret(path)
    assert not os.path.exists(path)


def test_fsync_failure_raises_instead_of_returning_unpersisted_key(tmp_path, monkeypatch):
    path = str(tmp_path / '.jwt_secret')

    def failing_fsync(fd):
        raise OSError('disk full')

    monkeypatch.setattr(os, 'fsync', failing_fsync)
    with pytest.raises(RuntimeError, match='JWT'):
        load_or_create_secret(path)
    assert not os.path.exists(path)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX 权限位在 Windows 上不可用')
def test_secret_file_mode_is_0600_on_posix(tmp_path):
    path = tmp_path / '.jwt_secret'
    load_or_create_secret(str(path))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    # 读取已有文件时也尽力收紧权限。
    os.chmod(path, 0o644)
    load_or_create_secret(str(path))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
