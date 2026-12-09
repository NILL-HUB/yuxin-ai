"""平台登录态服务单测（加密落库 + 脱敏读取 + 失效语义）。

覆盖 2026-10-14 新增的「小红书/抖音登录态」骨架（见
docs/superpowers/plans/2026-10-14-xhs-chain-and-local-kb.md §A1）：
- save_session：upsert、加密（库里不得出现明文 cookie）、空/超大/非 JSON 拒绝
- list_sessions：脱敏（不回 cookie）、未登录平台给占位项、只暴露已启用平台
- mark_expired / touch_verified / delete_session 的状态语义
- get_storage_state：解密 roundtrip（仅供内部使用）
"""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import ValidateErrorException
from internal.service.platform_session_service import (
    ENABLED_PLATFORMS,
    PlatformSessionService,
    public_platform_catalog,
)


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = all_result

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def all(self):
        return self._all_result or []


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self.added = []
        self.deleted = []
        self.commits = 0

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()

    def add(self, value):
        self.added.append(value)

    def delete(self, value):
        self.deleted.append(value)

    def commit(self):
        self.commits += 1


class _DBStub:
    def __init__(self, session):
        self.session = session

    @contextmanager
    def auto_commit(self):
        yield self.session
        self.session.commit()


def _service(session):
    return PlatformSessionService(db=_DBStub(session))


_STATE = {"cookies": [{"name": "web_session", "value": "SECRET-TOKEN", "domain": ".xiaohongshu.com"}], "origins": []}


def test_save_session_encrypts_and_never_stores_plaintext():
    session = _SessionStub([_QueryStub(one_or_none_result=None)])
    account_id = uuid4()

    result = _service(session).save_session(
        account_id=account_id, platform="xhs", storage_state=_STATE, device_id="dev-1"
    )

    assert result["logged_in"] is True
    assert result["status"] == "active"
    assert result["device_id"] == "dev-1"
    # 脱敏：返回值不得带 cookie / 加密串
    assert "cookies" not in result and "storage_state_encrypted" not in result
    # 落库的是密文
    row = session.added[0]
    assert "SECRET-TOKEN" not in row.storage_state_encrypted
    assert row.storage_state_encrypted.startswith("gAAAA")


def test_save_session_upserts_existing_row():
    existing = SimpleNamespace(
        platform="xhs",
        status="expired",
        storage_state_encrypted="old",
        device_id="dev-old",
        last_verified_at=None,
        last_error="登录态已失效",
        qr_image="",
        qr_updated_at=None,
    )
    session = _SessionStub([_QueryStub(one_or_none_result=existing)])

    result = _service(session).save_session(
        account_id=uuid4(), platform="xhs", storage_state=_STATE, device_id=""
    )

    assert result["status"] == "active"
    assert existing.status == "active"
    assert existing.storage_state_encrypted.startswith("gAAAA")
    # 未提供 device_id 时保留原设备（不把「在哪台机器上登录」抹掉）
    assert existing.device_id == "dev-old"
    # upsert 不新建行：`added` 里只有 BaseService.update 的「重新 attach」那一条（同一实例）
    assert session.added == [existing]


@pytest.mark.parametrize(
    "bad_state",
    [{}, "{}", "", "null", "not-json"],
)
def test_save_session_rejects_empty_or_invalid_state(bad_state):
    session = _SessionStub()
    with pytest.raises(ValidateErrorException):
        _service(session).save_session(
            account_id=uuid4(), platform="xhs", storage_state=bad_state
        )


def test_save_session_rejects_oversized_state():
    session = _SessionStub()
    huge = {"cookies": [{"name": "x", "value": "y" * (600 * 1024)}]}
    with pytest.raises(ValidateErrorException):
        _service(session).save_session(
            account_id=uuid4(), platform="xhs", storage_state=huge
        )


def test_save_session_rejects_unknown_platform():
    session = _SessionStub()
    with pytest.raises(ValidateErrorException):
        _service(session).save_session(
            account_id=uuid4(), platform="weibo", storage_state=_STATE
        )


def test_list_sessions_is_masked_and_includes_placeholders():
    row = SimpleNamespace(
        platform="xhs",
        status="active",
        storage_state_encrypted="gAAAA-encrypted",
        device_id="dev-1",
        last_verified_at=None,
        last_error="",
        qr_image="",
        qr_updated_at=None,
    )
    session = _SessionStub([_QueryStub(all_result=[row])])

    items = _service(session).list_sessions(account_id=uuid4())

    by_platform = {item["platform"]: item for item in items}
    assert by_platform["xhs"]["logged_in"] is True
    assert by_platform["xhs"]["status"] == "active"
    # 抖音未接入：以占位项返回且标记 enabled=False（前端只展示已启用平台）
    assert by_platform["douyin"]["logged_in"] is False
    assert by_platform["douyin"]["status"] == "none"
    assert by_platform["douyin"]["enabled"] is False
    for item in items:
        assert "cookies" not in item
        assert "storage_state_encrypted" not in item


def test_mark_expired_and_touch_verified_semantics():
    row = SimpleNamespace(
        platform="xhs", status="active", storage_state_encrypted="gAAAA", device_id="d",
        last_verified_at=None, last_error="", qr_image="", qr_updated_at=None,
    )
    # 每次调用都会重新查一次行（服务内部 _get_row）→ 每次给一个 stub
    service = _service(
        _SessionStub([_QueryStub(one_or_none_result=row), _QueryStub(one_or_none_result=row)])
    )

    service.mark_expired(account_id=uuid4(), platform="xhs", reason="跳转登录页")
    assert row.status == "expired"
    assert "登录页" in row.last_error

    service.touch_verified(account_id=uuid4(), platform="xhs")
    assert row.status == "active"
    assert row.last_verified_at is not None


def test_delete_session_removes_row():
    row = SimpleNamespace(
        platform="xhs", status="active", storage_state_encrypted="gAAAA", device_id="d",
        last_verified_at=None, last_error="", qr_image="", qr_updated_at=None,
    )
    session = _SessionStub([_QueryStub(one_or_none_result=row)])
    assert _service(session).delete_session(account_id=uuid4(), platform="xhs") is True
    # BaseService.delete 走 auto_commit → session.delete；同一条行也可能被 add 过（re-attach）
    assert session.deleted == [row]

    session2 = _SessionStub([_QueryStub(one_or_none_result=None)])
    assert _service(session2).delete_session(account_id=uuid4(), platform="xhs") is False


def test_get_storage_state_roundtrips_encrypted_payload():
    session = _SessionStub([_QueryStub(one_or_none_result=None)])
    service = _service(session)
    account_id = uuid4()
    service.save_session(account_id=account_id, platform="xhs", storage_state=_STATE)
    saved_row = session.added[0]

    session2 = _SessionStub([_QueryStub(one_or_none_result=saved_row)])
    restored = _service(session2).get_storage_state(account_id=account_id, platform="xhs")

    assert restored == _STATE


def test_platform_catalog_only_exposes_enabled_platforms():
    catalog = public_platform_catalog()
    keys = [item["key"] for item in catalog]
    assert keys == list(ENABLED_PLATFORMS)
    assert "douyin" not in keys  # 抖音未接入（用户要求暂不做）
    xhs = catalog[0]
    assert xhs["name"] == "小红书"
    # 登录入口用创作者中心（2026-12-10 实测）：已登录直达「笔记管理」即为后续读作品的域，
    # 主站 explore/user/profile 在多次访问后会 302 到安全验证页（风控高发路径）。
    assert xhs["login_url"].startswith("https://creator.xiaohongshu.com")
    assert "web_session" in xhs["login_cookie_names"]
    # 采集范围必须覆盖创作者中心域：`access-token-creator.xiaohongshu.com` 挂在该域下，
    # 漏采会导致「上报成功但服务端读作品仍未登录」。
    assert "creator.xiaohongshu.com" in xhs["cookie_domains"]


# ── 登录二维码镜像（2026-10-14：让用户在对话内直接扫码） ──────────────────────

_DATA_URL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="


def test_save_qr_allows_upload_before_login_and_is_returned_masked():
    """允许「先有二维码后有登录态」：桌面端可能在用户扫码前就上报；二维码要给前端（供扫码）。"""
    session = _SessionStub([_QueryStub(one_or_none_result=None)])
    result = _service(session).save_session  # noqa: F841  (确保服务可构造)
    service = _service(session)
    saved = service.save_qr(account_id=uuid4(), platform="xhs", qr_image=_DATA_URL)

    assert saved["qr_image"] == _DATA_URL
    assert saved["logged_in"] is False  # 未完成登录前不算已登录
    row = session.added[0]
    assert row.qr_image == _DATA_URL
    assert row.status == "expired"


def test_save_qr_rejects_non_image_payload():
    with pytest.raises(ValidateErrorException):
        _service(_SessionStub()).save_qr(
            account_id=uuid4(), platform="xhs", qr_image="https://example.com/qr.png"
        )


def test_clear_qr_removes_one_time_image():
    row = SimpleNamespace(
        platform="xhs", status="expired", storage_state_encrypted="", device_id="d",
        last_verified_at=None, last_error="", qr_image=_DATA_URL, qr_updated_at=None,
    )
    service = _service(_SessionStub([_QueryStub(one_or_none_result=row)]))
    service.clear_qr(account_id=uuid4(), platform="xhs")
    assert row.qr_image == ""
    assert row.qr_updated_at is None
