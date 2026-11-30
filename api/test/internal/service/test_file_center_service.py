"""FileCenterService 目录树操作单测。

连真实开发库（与仓库其他 service 测试一致），用唯一 account_id 隔离，
并在测试结束后清理本测试产生的行。
"""
import uuid

import pytest

from internal.exception import NotFoundException, ValidateErrorException
from internal.extension.database_extension import db
from internal.model import FileCenterEntry
from internal.service.file_center_service import FileCenterService


@pytest.fixture
def env():
    from app.http.app import app as flask_app
    from internal.model import UploadFile

    with flask_app.app_context():
        accounts: list = []
        yield accounts
        if accounts:
            db.session.query(FileCenterEntry).filter(
                FileCenterEntry.account_id.in_(accounts)
            ).delete(synchronize_session=False)
            db.session.query(UploadFile).filter(
                UploadFile.account_id.in_(accounts)
            ).delete(synchronize_session=False)
            db.session.commit()


class _FakeRecycleBin:
    def __init__(self):
        self.calls = []

    def delete_resource(self, **kwargs):
        self.calls.append(kwargs)
        return True


def _svc() -> FileCenterService:
    return FileCenterService()


def _make_upload_file(account_id, *, name="a.txt", size=1):
    """按新契约：导入/挂载必须先有一条属于当前账号的 UploadFile 记录。"""
    from internal.model import UploadFile

    upload_file = UploadFile(
        account_id=account_id,
        name=name,
        key=f"tests/{uuid.uuid4().hex}-{name}",
        size=size,
        extension=name.rsplit(".", 1)[-1].lower() if "." in name else "",
        mime_type="text/plain",
        hash="h",
        storage_backend="local",
    )
    db.session.add(upload_file)
    db.session.commit()
    return upload_file


def test_mkdir_and_list(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    svc.mkdir(acc, parent_id=None, name="文档")
    names = [e.name for e in svc.list_children(acc, parent_id=None)]
    assert names == ["文档"]
    assert svc.list_children(acc, parent_id=None)[0].is_folder is True


def test_mkdir_duplicate_rejected(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    parent = svc.mkdir(acc, parent_id=None, name="A")
    svc.mkdir(acc, parent_id=parent.id, name="B")
    with pytest.raises(ValidateErrorException):
        svc.mkdir(acc, parent_id=parent.id, name="B")


def test_list_children_is_account_scoped(env):
    acc_a, acc_b = uuid.uuid4(), uuid.uuid4()
    env.extend([acc_a, acc_b])
    svc = _svc()
    svc.mkdir(acc_a, parent_id=None, name="a1")
    svc.mkdir(acc_b, parent_id=None, name="b1")
    assert [e.name for e in svc.list_children(acc_a, parent_id=None)] == ["a1"]


def test_mkdir_under_foreign_parent_rejected(env):
    acc_a, acc_b = uuid.uuid4(), uuid.uuid4()
    env.extend([acc_a, acc_b])
    svc = _svc()
    parent = svc.mkdir(acc_a, parent_id=None, name="A")
    with pytest.raises(NotFoundException):
        svc.mkdir(acc_b, parent_id=parent.id, name="x")


def test_rename_and_conflict(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    a = svc.mkdir(acc, parent_id=None, name="A")
    b = svc.mkdir(acc, parent_id=None, name="B")
    assert svc.rename(acc, b.id, "C").name == "C"
    with pytest.raises(ValidateErrorException):
        svc.rename(acc, b.id, "A")


def test_move_cycle_rejected_and_reparent(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    root = svc.mkdir(acc, parent_id=None, name="R")
    child = svc.mkdir(acc, parent_id=root.id, name="C")
    with pytest.raises(ValidateErrorException):
        svc.move(acc, root.id, child.id)
    a = svc.mkdir(acc, parent_id=None, name="A")
    b = svc.mkdir(acc, parent_id=None, name="B")
    assert svc.move(acc, a.id, b.id).parent_id == b.id


def test_import_upload_file_is_idempotent(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    fid = _make_upload_file(acc, name="a.txt").id
    e1 = svc.import_upload_file(acc, upload_file_id=fid, parent_id=None, name="a.txt")
    e2 = svc.import_upload_file(acc, upload_file_id=fid, parent_id=None, name="a.txt")
    assert e1.id == e2.id
    assert e1.is_folder is False


def test_delete_file_node_recycles_and_removes_node(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    fake = _FakeRecycleBin()
    svc.recycle_bin_service = fake
    fid = _make_upload_file(acc, name="a.txt").id
    entry = svc.import_upload_file(acc, upload_file_id=fid, parent_id=None, name="a.txt")
    svc.delete_node(acc, entry.id)
    assert [c["resource_id"] for c in fake.calls] == [fid]
    assert fake.calls[0]["resource_type"] == "upload_file"
    assert svc.list_children(acc, parent_id=None) == []


def test_delete_folder_recursively_recycles_files(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    fake = _FakeRecycleBin()
    svc.recycle_bin_service = fake
    folder = svc.mkdir(acc, parent_id=None, name="F")
    f1 = _make_upload_file(acc, name="1.txt").id
    f2 = _make_upload_file(acc, name="2.txt").id
    svc.import_upload_file(acc, upload_file_id=f1, parent_id=folder.id, name="1.txt")
    svc.import_upload_file(acc, upload_file_id=f2, parent_id=folder.id, name="2.txt")
    svc.delete_node(acc, folder.id)
    assert sorted(c["resource_id"] for c in fake.calls) == sorted([f1, f2])
    assert svc.list_children(acc, parent_id=None) == []


def test_import_rejects_foreign_or_missing_upload_file(env):
    """P0：他人/不存在的 upload_file 一律 404，不生成幽灵节点。"""
    owner, intruder = uuid.uuid4(), uuid.uuid4()
    env.extend([owner, intruder])
    svc = _svc()
    foreign_id = _make_upload_file(owner, name="secret.txt").id
    with pytest.raises(NotFoundException):
        svc.import_upload_file(intruder, upload_file_id=foreign_id, name="stolen.txt")
    with pytest.raises(NotFoundException):
        svc.import_upload_file(intruder, upload_file_id=uuid.uuid4(), name="ghost.txt")
    assert svc.list_children(intruder, parent_id=None) == []


def test_delete_folder_removes_descendant_file_entries(env):
    """P1：删目录必须同时删后代文件 entry，不能留幽灵节点。"""
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    svc.recycle_bin_service = _FakeRecycleBin()
    root = svc.mkdir(acc, parent_id=None, name="R")
    sub = svc.mkdir(acc, parent_id=root.id, name="Sub")
    uf = _make_upload_file(acc, name="deep.txt")
    svc.import_upload_file(acc, upload_file_id=uf.id, parent_id=sub.id, name="deep.txt")
    svc.delete_node(acc, root.id)
    assert svc.list_all_files(account_id=acc)["total"] == 0
    assert svc.list_children(acc, parent_id=sub.id) == []
    from internal.model import FileCenterEntry

    assert (
        db.session.query(FileCenterEntry)
        .filter(FileCenterEntry.account_id == acc)
        .count()
        == 0
    )


def test_list_all_files_paginates(env):
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    f1 = _make_upload_file(acc, name="1.txt")
    f2 = _make_upload_file(acc, name="2.txt")
    svc.import_upload_file(acc, upload_file_id=f1.id, parent_id=None, name="1.txt")
    svc.import_upload_file(acc, upload_file_id=f2.id, parent_id=None, name="2.txt")
    result = svc.list_all_files(account_id=acc, page=1, page_size=10)
    assert result["total"] == 2
    assert all(item["organized"] is True for item in result["items"])


# ---------------------------------------------------------------------------
# 编辑（双快照：原始版本 + 最新版本各保留一份）
# ---------------------------------------------------------------------------

class _FakeStorage:
    """替身存储：模拟 RuntimeStorageProxy.upload_bytes 的完整行为（建真实 UploadFile 记录）。

    service 的二次保存会按 `entry.upload_file_id` 回查 UploadFile 并清理中间版本，
    因此替身必须落真实记录，否则「第二次保存」会表现为文件不存在。
    """

    def __init__(self):
        self.uploads = []
        self.deleted_keys = []
        self.files = {}  # key -> bytes

    def upload_bytes(self, *, filename, content, account_id, mime_type=None, folder="artifacts"):
        from internal.model import UploadFile

        key = f"edits/{uuid.uuid4().hex}-{filename}"
        self.uploads.append({"filename": filename, "content": content, "folder": folder})
        self.files[key] = content
        record = UploadFile(
            account_id=account_id,
            name=filename,
            key=key,
            size=len(content),
            extension=filename.rsplit(".", 1)[-1].lower() if "." in filename else "",
            mime_type=mime_type or "text/plain",
            storage_backend="local",
        )
        db.session.add(record)
        db.session.commit()
        # 模拟真实 storage 的副作用：BaseService.create 的 auto_commit 提交后会
        # remove scoped session——调用方持有的 ORM 对象会变成 detached（2026-10-19
        # 真机验收实测：不处理会导致 entry 指针更新静默丢失）。
        db.session.remove()
        return record

    def download_file(self, key, target_file_path, backend=None):
        with open(target_file_path, "wb") as fh:
            fh.write(self.files[key])

    def delete_object(self, key, backend=None):
        self.deleted_keys.append(key)
        self.files.pop(key, None)
        return True

    def get_file_url(self, key, download_name=None, backend=None):
        return f"https://example.com/{key}"


class _FakeQuota:
    def __init__(self):
        self.released = []

    def release_usage(self, account_id, bytes_delta):
        self.released.append((str(account_id), int(bytes_delta)))
        return 0


@pytest.fixture
def env_with_uploads(env):
    from internal.model import UploadFile

    yield env
    if env:
        db.session.query(UploadFile).filter(UploadFile.account_id.in_(env)).delete(
            synchronize_session=False
        )
        db.session.commit()


def _make_text_entry(env, acc, *, name="note.md", content=b"# original\n"):
    """建一条真实 UploadFile 记录 + 文件中心节点（返回 svc/entry/原文件/storage/quota）。"""
    from internal.model import UploadFile

    storage = _FakeStorage()
    quota = _FakeQuota()
    svc = FileCenterService(storage=storage, storage_quota_service=quota)
    key = f"orig/{uuid.uuid4().hex}-{name}"
    storage.files[key] = content
    upload_file = UploadFile(
        account_id=acc,
        name=name,
        key=key,
        size=len(content),
        extension=name.rsplit(".", 1)[-1].lower(),
        mime_type="text/markdown",
    )
    db.session.add(upload_file)
    db.session.commit()
    entry = svc.import_upload_file(
        acc, upload_file_id=upload_file.id, parent_id=None, name=name
    )
    return svc, entry, upload_file, storage, quota


def test_save_content_keeps_original_snapshot(env_with_uploads):
    acc = uuid.uuid4()
    env_with_uploads.append(acc)
    svc, entry, original, storage, quota = _make_text_entry(env_with_uploads, acc)

    result = svc.save_content(acc, entry.id, content="edited", base_version=str(original.id))

    db.session.expire_all()
    refreshed = svc._get_owned_entry(acc, entry.id)
    assert str(refreshed.original_upload_file_id) == str(original.id)
    assert str(refreshed.upload_file_id) != str(original.id)
    assert result["upload_file_id"] == str(refreshed.upload_file_id)
    assert storage.uploads[-1]["content"] == b"edited"
    # 首次编辑不清理原始快照，也不释放配额
    assert storage.deleted_keys == []
    assert quota.released == []


def test_save_content_rejects_stale_base_version(env_with_uploads):
    acc = uuid.uuid4()
    env_with_uploads.append(acc)
    svc, entry, original, _, _ = _make_text_entry(env_with_uploads, acc)
    svc.save_content(acc, entry.id, content="v2", base_version=str(original.id))

    with pytest.raises(ValidateErrorException):
        svc.save_content(acc, entry.id, content="v3", base_version=str(original.id))


def test_second_edit_cleans_intermediate_version(env_with_uploads):
    acc = uuid.uuid4()
    env_with_uploads.append(acc)
    svc, entry, original, storage, quota = _make_text_entry(env_with_uploads, acc)
    first = svc.save_content(acc, entry.id, content="v2", base_version=str(original.id))
    second = svc.save_content(
        acc, entry.id, content="v3", base_version=first["upload_file_id"]
    )

    # 中间版本（非原始快照）被静默清理：对象删除 + 配额释放
    assert len(storage.deleted_keys) == 1
    assert quota.released and quota.released[-1][1] == len("v2")
    db.session.expire_all()
    refreshed = svc._get_owned_entry(acc, entry.id)
    assert str(refreshed.original_upload_file_id) == str(original.id)
    assert str(refreshed.upload_file_id) == second["upload_file_id"]


def test_save_content_rejects_non_text(env_with_uploads):
    acc = uuid.uuid4()
    env_with_uploads.append(acc)
    svc, entry, original, _, _ = _make_text_entry(
        env_with_uploads, acc, name="deck.pptx"
    )

    with pytest.raises(ValidateErrorException):
        svc.save_content(acc, entry.id, content="x", base_version=str(original.id))


def test_restore_original_copies_snapshot_content(env_with_uploads):
    acc = uuid.uuid4()
    env_with_uploads.append(acc)
    svc, entry, original, storage, _ = _make_text_entry(env_with_uploads, acc)
    svc.save_content(acc, entry.id, content="edited", base_version=str(original.id))

    result = svc.restore_original(acc, entry.id)

    assert storage.uploads[-1]["content"] == b"# original\n"
    db.session.expire_all()
    refreshed = svc._get_owned_entry(acc, entry.id)
    assert str(refreshed.upload_file_id) == result["upload_file_id"]


def test_delete_file_purges_original_version(env_with_uploads):
    """P1：删除文件必须清理原始快照版本，避免 UploadFile 行/对象/配额永久残留。"""
    from internal.model import UploadFile

    acc = uuid.uuid4()
    env_with_uploads.append(acc)
    svc, entry, original, storage, quota = _make_text_entry(env_with_uploads, acc)
    svc.save_content(acc, entry.id, content="v2", base_version=str(original.id))
    svc.recycle_bin_service = _FakeRecycleBin()

    svc.delete_node(acc, entry.id)

    db.session.expire_all()
    assert (
        db.session.query(UploadFile).filter(UploadFile.id == original.id).one_or_none()
        is None
    )
    assert original.key in storage.deleted_keys
    assert quota.released and quota.released[-1][1] == len("# original\n")


@pytest.mark.parametrize("bad_name", [".", "..", "  ", "a\x00b", "a\nb", "a/b", "a\\b"])
def test_invalid_names_are_rejected(env, bad_name):
    """P2：拒绝 . / .. / 空名 / 控制字符 / 路径分隔符。"""
    acc = uuid.uuid4()
    env.append(acc)
    with pytest.raises(ValidateErrorException):
        _svc().mkdir(acc, parent_id=None, name=bad_name)


def test_versioned_name_marks_artifact_versions(env):
    """产物重名用 _v2 表达「第二版」，用户能一眼看出哪份新。"""
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    parent = svc.mkdir(acc, parent_id=None, name="产物")
    svc.mkdir(acc, parent_id=parent.id, name="周报.pdf")

    assert svc._versioned_name(acc, parent.id, "周报.pdf") == "周报_v2.pdf"

    svc.mkdir(acc, parent_id=parent.id, name="周报_v2.pdf")
    assert svc._versioned_name(acc, parent.id, "周报.pdf") == "周报_v3.pdf"


def test_upsert_artifact_reuses_same_name_and_keeps_original_snapshot(env):
    """方案 B：同名产物复用同一条目（标记最新），旧版进 original 快照。

    用户决定（2026-12-01）：「文件方案用 B」（B = 标记最新 + 折叠旧版）。

    修复前：每次生成都 `_versioned_name` 追加 `_v2/_v3…`，同一需求反复生成会堆
    13 个近似名，用户分不清哪个是最终版（2026-11-30 用户 A 实测）。
    """
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    folder = svc.mkdir(acc, parent_id=None, name="产物")

    first = _make_upload_file(acc, name="报价表.xlsx")
    entry_v1 = svc.import_upload_file(
        acc, upload_file_id=first.id, parent_id=folder.id,
        name="报价表.xlsx", source="artifact",
    )

    # 第二次生成同名产物 → 应复用条目（不是新建 _v2）
    second = _make_upload_file(acc, name="报价表.xlsx")
    entry_v2 = svc._upsert_artifact_entry(
        acc, parent_id=folder.id, upload_file=second
    )

    assert str(entry_v2.id) == str(entry_v1.id), "应复用同一条目，而不是新建 _v2"
    assert entry_v2.name == "报价表.xlsx", "名字保持不变（用户不会看花眼）"
    assert str(entry_v2.upload_file_id) == str(second.id), "当前版指向最新文件"
    assert str(entry_v2.original_upload_file_id) == str(first.id), (
        "旧版进 original 快照（可回退）"
    )

    # 文件中心该目录下只有一条同名条目
    rows = (
        db.session.query(FileCenterEntry)
        .filter(
            FileCenterEntry.account_id == acc,
            FileCenterEntry.parent_id == folder.id,
            FileCenterEntry.name == "报价表.xlsx",
        )
        .all()
    )
    assert len(rows) == 1


def test_upsert_artifact_does_not_overwrite_user_upload(env):
    """同名但来源是用户上传 → 不能覆盖，走 _vN 后缀（保护用户数据）。"""
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    folder = svc.mkdir(acc, parent_id=None, name="产物")

    user_file = _make_upload_file(acc, name="清单.xlsx")
    user_entry = svc.import_upload_file(
        acc, upload_file_id=user_file.id, parent_id=folder.id,
        name="清单.xlsx", source="upload",   # 用户手动上传
    )

    artifact = _make_upload_file(acc, name="清单.xlsx")
    artifact_entry = svc._upsert_artifact_entry(
        acc, parent_id=folder.id, upload_file=artifact
    )

    assert str(artifact_entry.id) != str(user_entry.id), "不能复用用户上传的条目"
    assert artifact_entry.name != "清单.xlsx", "应加版本后缀避免覆盖"
    # 用户那条原封不动
    db.session.refresh(user_entry)
    assert str(user_entry.upload_file_id) == str(user_file.id)


def test_upsert_artifact_twice_keeps_only_latest_and_one_original(env):
    """连续三次生成：始终只有 1 条，original 保留「上一版」，当前=最新。"""
    acc = uuid.uuid4()
    env.append(acc)
    svc = _svc()
    folder = svc.mkdir(acc, parent_id=None, name="产物")

    files = []
    for _ in range(3):
        f = _make_upload_file(acc, name="报告.docx")
        files.append(f)
        entry = svc._upsert_artifact_entry(acc, parent_id=folder.id, upload_file=f)

    assert str(entry.upload_file_id) == str(files[2].id), "当前版 = 第三次"
    assert str(entry.original_upload_file_id) == str(files[1].id), "original = 第二次"

    rows = (
        db.session.query(FileCenterEntry)
        .filter(
            FileCenterEntry.account_id == acc,
            FileCenterEntry.parent_id == folder.id,
            FileCenterEntry.name == "报告.docx",
        )
        .all()
    )
    assert len(rows) == 1, "无论生成几次，文件中心只有一条"
