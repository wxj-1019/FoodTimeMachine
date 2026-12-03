"""JSON 存储的两处一致性回归：媒体访问回退、覆盖导入的版本规则。"""
import threading

import pytest

from backend.database import JsonRecordStore, RecordConflictError


def _store(tmp_path):
    return JsonRecordStore(str(tmp_path / "records.json"))


def test_json_check_media_access_falls_back_to_record_references(tmp_path):
    """未登记的文件在有用户存在时，按记录引用判断归属，而不是抛出 AttributeError。"""
    store = _store(tmp_path)
    owner = store.create_user("owner-1", "owner", "hash")
    other = store.create_user("owner-2", "other", "hash")
    store.create({
        "id": "rec-0001", "mode": "travel", "title": "带图记录",
        "images": ["/uploads/photo.jpg"],
    }, owner["id"])

    assert store.check_media_access("photo.jpg", owner["id"]) is True
    assert store.check_media_access("photo.jpg", other["id"]) is False
    assert store.check_media_access("missing.jpg", owner["id"]) is False


def test_json_concurrent_expense_writes_preserve_all_rows(tmp_path):
    """JSON 费用写入在记录写锁内完成，并发提交不会互相覆盖。"""
    store = JsonRecordStore(str(tmp_path / "records.json"))
    total = 20

    def writer(index):
        store.create_expense({'id': f'exp-{index:03d}', 'amount': index}, 'owner-1')

    threads = [threading.Thread(target=writer, args=(index,)) for index in range(total)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    expenses = store.list_expenses(owner_id='owner-1')
    assert len(expenses) == total
    assert {expense['id'] for expense in expenses} == {f'exp-{index:03d}' for index in range(total)}


def test_json_metadata_media_access_requires_exact_unregistered_filename(tmp_path):
    """另一个用户 metadata 中的相近文件名不能作为本用户访问未登记文件的依据。"""
    store = _store(tmp_path)
    owner = store.create_user("access-owner", "access_owner", "hash")
    other = store.create_user("access-other", "access_other", "hash")
    store.create({
        "id": "access-owner-record", "mode": "food", "title": "相似文件名",
        "images": ["/uploads/secret.png.bak"],
        "metadata": {"images": [{"filename": "secret.png.backup"}]},
    }, owner["id"])
    store.create({
        "id": "access-other-record", "mode": "food", "title": "真实引用",
        "metadata": {"images": [{"filename": "secret.png"}]},
    }, other["id"])

    assert store.check_media_access("secret.png", owner["id"]) is False
    assert store.check_media_access("secret.png", other["id"]) is True


def test_json_replace_import_uses_exact_revisions_and_starts_new_rows_at_one(tmp_path):
    """覆盖导入与单条更新一样精确匹配 revision；新导入行从版本 1 开始，与 SQL 存储一致。"""
    store = _store(tmp_path)
    owner = store.create_user("owner-rev", "rev", "hash")
    store.create({"id": "keep-0001", "mode": "travel", "title": "原始"}, owner["id"])
    store.update("keep-0001", {"id": "keep-0001", "mode": "travel", "title": "较新编辑"}, owner["id"])
    assert store.get("keep-0001", owner["id"])["revision"] == 2

    with pytest.raises(RecordConflictError):
        store.replace_records([{"id": "keep-0001", "mode": "travel", "title": "旧备份", "revision": 1}], owner["id"])
    assert store.get("keep-0001", owner["id"])["title"] == "较新编辑"

    saved, removed = store.replace_records([
        {"id": "keep-0001", "mode": "travel", "title": "匹配版本", "revision": 2},
        {"id": "new-00001", "mode": "travel", "title": "新记录", "revision": 7},
    ], owner["id"])
    assert [record["id"] for record in saved] == ["keep-0001", "new-00001"]
    assert removed == []
    assert store.get("keep-0001", owner["id"])["revision"] == 3
    assert store.get("new-00001", owner["id"])["revision"] == 1
