"""桌面设备注册服务 + 动态 bridge 解析器单元测试。

覆盖「服务端 → 宿主机 worker」断链修复的核心链路：
- DesktopDeviceService.register 幂等 UPSERT
- DesktopDeviceService.resolve_bridge 按账号取默认在线设备并解密 token
- DesktopDeviceService.revoke / list_devices（token 脱敏）
- resolve_desktop_bridge 动态优先 + 静态环境变量回退
"""

from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import pytest

from internal.exception import NotFoundException, ValidateErrorException
from internal.lib.websocket_manager import WebSocketManager
from internal.model import DesktopDevice
from internal.service import desktop_bridge_resolver as resolver
from internal.service.desktop_device_service import (
    DEVICE_ONLINE_TTL_SECONDS,
    DesktopDeviceService,
    _utcnow_naive,
)
from internal.service.tool_credential_encryptor import encrypt_value


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, first_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._first_result = first_result
        self._all_result = all_result
        self.update_calls = []

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def first(self):
        return self._first_result

    def all(self):
        return self._all_result or []

    def update(self, values=None, **kwargs):
        self.update_calls.append((values, kwargs))
        return 0


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self.added = []
        self.commits = 0

    def query(self, *_args, **_kwargs):
        if self._queries:
            return self._queries.pop(0)
        return _QueryStub()

    def add(self, value):
        self.added.append(value)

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
    return DesktopDeviceService(db=_DBStub(session))


def test_register_creates_device_when_absent():
    session = _SessionStub([_QueryStub(one_or_none_result=None)])
    account_id = uuid4()

    result = _service(session).register(
        account_id=account_id,
        device_id="dev-1",
        bridge_origin="http://host.docker.internal:9876/",
        bridge_token="secret-token",
        name="我的电脑",
        platform="win32",
    )

    assert result["device_id"] == "dev-1"
    assert result["bridge_origin"] == "http://host.docker.internal:9876"
    assert result["status"] == "online"
    assert len(session.added) == 1
    created = session.added[0]
    assert isinstance(created, DesktopDevice)
    assert created.account_id == account_id


def test_register_new_device_clears_other_defaults():
    """新设备接管默认：同账号旧设备必须一并取消默认。

    历史缺陷：注册新设备直接 is_default=True 且不清旧值，重装/换机后
    同账号出现多条「默认设备」（2026-11-19 实测两条 is_default=true）。
    """
    lookup = _QueryStub(one_or_none_result=None)
    # machine_key 非空时先查同机旧身份（本用例无同机旧行），再重置默认
    siblings = _QueryStub(all_result=[])
    reset_query = _QueryStub()
    session = _SessionStub([lookup, siblings, reset_query])

    _service(session).register(
        account_id=uuid4(),
        device_id="dev-new",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token="secret-token",
        name="新电脑",
        platform="win32",
    )

    assert len(reset_query.update_calls) == 1
    values, kwargs = reset_query.update_calls[0]
    assert values == {DesktopDevice.is_default: False}
    assert kwargs == {"synchronize_session": False}
    assert session.added[0].is_default is True


def test_register_updates_existing_device_idempotently():
    existing = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="旧名",
        platform="win32",
        bridge_origin="http://old:1",
        bridge_token_encrypted=encrypt_value("old-token"),
        is_default=True,
        status="offline",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=existing)])

    result = _service(session).register(
        account_id=existing.account_id,
        device_id="dev-1",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token="new-token",
        name="新名",
    )

    assert result["bridge_origin"] == "http://host.docker.internal:9876"
    assert existing.bridge_origin == "http://host.docker.internal:9876"
    assert existing.status == "online"
    assert existing.name == "新名"
    assert session.added == [existing]


def test_register_new_device_persists_system_details():
    """系统明细（Windows 11/Build/架构/客户端版本）在首次注册时落库。

    2026-11-24 用户反馈：桌面端只显示 `win32`，分不清 Windows 10/11 与位数。
    精确信息只能由主进程上报（UA 只到 NT 10.0），因此注册必须接收并持久化。
    """
    session = _SessionStub([_QueryStub(one_or_none_result=None)])

    _service(session).register(
        account_id=uuid4(),
        device_id="dev-1",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token="secret-token",
        name="我的电脑",
        platform="win32",
        os_name="Windows 11",
        os_version="25H2",
        arch="x64",
        client_version="0.1.49",
    )

    created = session.added[0]
    assert (created.os_name, created.os_version) == ("Windows 11", "25H2")
    assert (created.arch, created.client_version) == ("x64", "0.1.49")


def test_register_heartbeat_preserves_system_details_and_accepts_updates():
    """心跳不带系统字段时必须保留原值；升级客户端后能刷新为新值。"""
    existing = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="旧名",
        platform="win32",
        os_name="Windows 11",
        os_version="25H2",
        arch="x64",
        client_version="0.1.48",
        bridge_origin="http://old:1",
        bridge_token_encrypted=encrypt_value("old-token"),
        is_default=True,
        status="online",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=existing)])

    _service(session).register(
        account_id=existing.account_id,
        device_id="dev-1",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token="new-token",
    )
    assert (existing.os_name, existing.os_version, existing.arch) == (
        "Windows 11",
        "25H2",
        "x64",
    )
    assert existing.client_version == "0.1.48"

    _service(_SessionStub([_QueryStub(one_or_none_result=existing)])).register(
        account_id=existing.account_id,
        device_id="dev-1",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token="new-token",
        os_name="Windows 11",
        os_version="25H2",
        arch="arm64",
        client_version="0.1.49",
    )
    assert existing.arch == "arm64"
    assert existing.client_version == "0.1.49"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"device_id": "", "bridge_origin": "http://h:1", "bridge_token": "t"},
        {"device_id": "d", "bridge_origin": "ftp://h:1", "bridge_token": "t"},
        {"device_id": "d", "bridge_origin": "http://h:1", "bridge_token": ""},
    ],
)
def test_register_rejects_invalid_payload(kwargs):
    session = _SessionStub()
    with pytest.raises(ValidateErrorException):
        _service(session).register(account_id=uuid4(), **kwargs)


def test_resolve_bridge_returns_decrypted_token():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9876/",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=True,
        status="online",
    )
    session = _SessionStub([_QueryStub(first_result=device)])

    resolved = _service(session).resolve_bridge(device.account_id)

    assert resolved == ("http://host.docker.internal:9876", "secret-token")


def test_resolve_bridge_returns_none_without_online_device():
    session = _SessionStub([_QueryStub(first_result=None)])

    assert _service(session).resolve_bridge(uuid4()) is None


def test_resolve_bridge_returns_none_when_token_undecryptable():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted="not-a-valid-fernet-token",
        is_default=True,
        status="online",
    )
    session = _SessionStub([_QueryStub(first_result=device)])

    assert _service(session).resolve_bridge(device.account_id) is None


def test_list_devices_masks_token():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="我的电脑",
        platform="win32",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=True,
        status="online",
    )
    session = _SessionStub([_QueryStub(all_result=[device])])

    rows = _service(session).list_devices(device.account_id)

    assert len(rows) == 1
    assert "bridge_token" not in rows[0]
    assert "bridge_token_encrypted" not in rows[0]


def test_revoke_marks_device_revoked():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=True,
        status="online",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    assert _service(session).revoke(device.account_id, "dev-1") is True
    assert device.status == "revoked"


def test_revoke_raises_when_device_missing():
    session = _SessionStub([_QueryStub(one_or_none_result=None)])

    with pytest.raises(NotFoundException):
        _service(session).revoke(uuid4(), "missing")


def test_resolver_prefers_dynamic_device(monkeypatch):
    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge",
        lambda self, account_id: ("http://host.docker.internal:9876", "dynamic"),
    )
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://fallback:1")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "fallback")

    assert resolver.resolve_desktop_bridge("acct-1") == (
        "http://host.docker.internal:9876",
        "dynamic",
    )


def test_resolver_falls_back_to_static_env(monkeypatch):
    monkeypatch.setattr(DesktopDeviceService, "resolve_bridge", lambda self, account_id: None)
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://fallback:1/")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "fallback")

    assert resolver.resolve_desktop_bridge("acct-1") == ("http://fallback:1", "fallback")


def test_resolver_falls_back_when_dynamic_lookup_raises(monkeypatch):
    def _boom(self, account_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(DesktopDeviceService, "resolve_bridge", _boom)
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://fallback:1")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "fallback")

    assert resolver.resolve_desktop_bridge("acct-1") == ("http://fallback:1", "fallback")


def test_resolver_skips_dynamic_without_account(monkeypatch):
    called = []

    monkeypatch.setattr(
        DesktopDeviceService,
        "resolve_bridge",
        lambda self, account_id: called.append(account_id) or ("http://x:1", "y"),
    )
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://fallback:1")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "fallback")

    assert resolver.resolve_desktop_bridge(None) == ("http://fallback:1", "fallback")
    assert called == []


def test_resolver_returns_none_without_any_source(monkeypatch):
    monkeypatch.delenv("DESKTOP_BRIDGE_URL", raising=False)
    monkeypatch.delenv("DESKTOP_BRIDGE_TOKEN", raising=False)

    assert resolver.resolve_desktop_bridge(None) is None


class _FilterCapturingQuery(_QueryStub):
    """记录 filter 收到的表达式。

    _QueryStub.filter 是空实现（不执行真实 SQL），因此租约这类**发生在 SQL 层**的
    条件对普通 stub 完全不可见——必须捕获表达式本身，否则租约失效不会被单测发现。
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.filters = []

    def filter(self, *args, **_kwargs):
        self.filters.extend(args)
        return self


def test_resolve_bridge_filters_by_heartbeat_lease():
    """resolve_bridge 必须把租约作为 SQL 过滤条件，而非仅依赖 status 字段。

    回归保护：设备关机/休眠后 status 仍是 online（没有任何进程会去改它），
    只有 last_seen_at 租约才能识别离线，避免任务被派给已关机的设备。
    """
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=True,
        status="online",
        last_seen_at=_utcnow_naive(),
    )
    query = _FilterCapturingQuery(first_result=device)
    session = _SessionStub([query])

    _service(session).resolve_bridge(device.account_id)

    rendered = " ".join(str(expr) for expr in query.filters)
    assert "last_seen_at" in rendered
    assert "status" in rendered


@pytest.mark.parametrize(
    "age_seconds, expected",
    [
        (0, "online"),
        (DEVICE_ONLINE_TTL_SECONDS - 5, "online"),
        # 不写死在 TTL 精确边界：构造时刻与判定时刻各取一次 now，边界值会抖动
        (DEVICE_ONLINE_TTL_SECONDS + 5, "offline"),
    ],
)
def test_effective_status_marks_stale_device_offline(age_seconds, expected):
    """展示态读时计算：心跳超过租约即显示 offline，与 resolve_bridge 判定保持一致。"""
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        status="online",
        last_seen_at=_utcnow_naive() - timedelta(seconds=age_seconds),
    )

    assert DesktopDeviceService._effective_status(device) == expected


def test_effective_status_preserves_revoked():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        status="revoked",
        last_seen_at=_utcnow_naive(),
    )

    assert DesktopDeviceService._effective_status(device) == "revoked"


def test_effective_status_treats_missing_last_seen_as_offline():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        status="online",
        last_seen_at=None,
    )

    assert DesktopDeviceService._effective_status(device) == "offline"


# ---------------------------------------------------------------- update_device

def test_update_device_renames_and_strips():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="旧名",
        platform="win32",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=False,
        status="online",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    result = _service(session).update_device(device.account_id, "dev-1", name="  新名  ")

    assert result["name"] == "新名"
    assert device.name == "新名"
    assert device.is_default is False


def test_update_device_sets_default_and_unsets_others():
    account_id = uuid4()
    device = DesktopDevice(
        device_id="dev-1",
        account_id=account_id,
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=False,
        status="online",
    )
    other = DesktopDevice(
        device_id="dev-2",
        account_id=account_id,
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9877",
        bridge_token_encrypted=encrypt_value("secret-token-2"),
        is_default=True,
        status="online",
    )
    session = _SessionStub([
        _QueryStub(one_or_none_result=device),
        _QueryStub(all_result=[other]),
    ])

    result = _service(session).update_device(account_id, "dev-1", is_default=True)

    assert result["is_default"] is True
    assert device.is_default is True
    assert other.is_default is False


def test_update_device_allows_unsetting_default():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=True,
        status="online",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    result = _service(session).update_device(device.account_id, "dev-1", is_default=False)

    assert result["is_default"] is False
    assert device.is_default is False


def test_update_device_raises_when_device_missing():
    session = _SessionStub([_QueryStub(one_or_none_result=None)])

    with pytest.raises(NotFoundException):
        _service(session).update_device(uuid4(), "missing", name="x")


def test_update_device_rejects_empty_payload():
    session = _SessionStub()

    with pytest.raises(ValidateErrorException):
        _service(session).update_device(uuid4(), "dev-1")


def test_update_device_rejects_overlong_name():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=False,
        status="online",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    with pytest.raises(ValidateErrorException):
        _service(session).update_device(device.account_id, "dev-1", name="x" * 129)


def test_update_device_rejects_default_for_revoked_device():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9876",
        bridge_token_encrypted=encrypt_value("secret-token"),
        is_default=False,
        status="revoked",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    with pytest.raises(ValidateErrorException):
        _service(session).update_device(device.account_id, "dev-1", is_default=True)


# ------------------------------------------------- resolve_bridge_for / device_bindable

def test_resolve_bridge_for_returns_decrypted_token():
    device = DesktopDevice(
        device_id="dev-2",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9877/",
        bridge_token_encrypted=encrypt_value("device-token"),
        is_default=False,
        status="online",
        last_seen_at=_utcnow_naive(),
    )
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    resolved = _service(session).resolve_bridge_for(device.account_id, "dev-2")

    assert resolved == ("http://host.docker.internal:9877", "device-token")


def test_resolve_bridge_for_returns_none_when_device_offline_or_missing():
    session = _SessionStub([_QueryStub(one_or_none_result=None)])

    assert _service(session).resolve_bridge_for(uuid4(), "dev-x") is None


def test_device_bindable_true_for_online_device():
    device = DesktopDevice(
        device_id="dev-2",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9877",
        bridge_token_encrypted=encrypt_value("t"),
        is_default=False,
        status="online",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    assert _service(session).device_bindable(device.account_id, "dev-2") is True


def test_device_bindable_false_for_revoked_or_missing():
    revoked = DesktopDevice(
        device_id="dev-2",
        account_id=uuid4(),
        name="",
        platform="",
        bridge_origin="http://host.docker.internal:9877",
        bridge_token_encrypted=encrypt_value("t"),
        is_default=False,
        status="revoked",
    )
    session = _SessionStub([_QueryStub(one_or_none_result=revoked)])
    assert _service(session).device_bindable(revoked.account_id, "dev-2") is False

    session2 = _SessionStub([_QueryStub(one_or_none_result=None)])
    assert _service(session2).device_bindable(uuid4(), "missing") is False


# ------------------------------------------------- resolver: 指定设备语义

def test_resolver_with_device_id_uses_specified_device(monkeypatch):
    captured = {}

    def _resolve_for(self, account_id, device_id):
        captured["account_id"] = account_id
        captured["device_id"] = device_id
        return ("http://host.docker.internal:9876", "specified")

    monkeypatch.setattr(DesktopDeviceService, "resolve_bridge_for", _resolve_for)

    assert resolver.resolve_desktop_bridge("acct-1", purpose="/file", device_id="dev-2") == (
        "http://host.docker.internal:9876",
        "specified",
    )
    assert captured == {"account_id": "acct-1", "device_id": "dev-2"}


def test_resolver_with_device_id_skips_static_fallback(monkeypatch):
    """指定设备不可用时不得静默回退静态配置（否则会换到别的机器执行）。"""
    monkeypatch.setattr(DesktopDeviceService, "resolve_bridge_for", lambda self, account_id, device_id: None)
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://fallback:1")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "fallback")

    assert resolver.resolve_desktop_bridge("acct-1", purpose="/file", device_id="dev-2") is None


def test_resolver_with_device_id_survives_lookup_failure(monkeypatch):
    def _boom(self, account_id, device_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(DesktopDeviceService, "resolve_bridge_for", _boom)
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://fallback:1")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "fallback")

    assert resolver.resolve_desktop_bridge("acct-1", device_id="dev-2") is None


def test_resolve_unavailable_message_selects_variant():
    assert resolver.resolve_unavailable_message("dev-2") == resolver.DESKTOP_DEVICE_OFFLINE_MESSAGE
    assert resolver.resolve_unavailable_message("") == resolver.DESKTOP_UNAVAILABLE_MESSAGE
    assert resolver.resolve_unavailable_message(None) == resolver.DESKTOP_UNAVAILABLE_MESSAGE
    assert "指定的设备" in resolver.DESKTOP_DEVICE_OFFLINE_MESSAGE


# ------------------------------------------------- 设备状态变更广播（设备房间）

def _capture_device_emits(monkeypatch):
    emitted = []
    monkeypatch.setattr(
        WebSocketManager,
        "emit_to_device",
        lambda self, device_id, data, event="device_notification": emitted.append(
            (device_id, data, event)
        ),
    )
    return emitted


def test_register_emits_online_on_first_registration(monkeypatch):
    emitted = _capture_device_emits(monkeypatch)
    session = _SessionStub([_QueryStub(one_or_none_result=None)])

    _service(session).register(
        account_id=uuid4(), device_id="dev-1", bridge_origin="http://h:1", bridge_token="t"
    )

    assert emitted and emitted[0][0] == "dev-1"
    assert emitted[0][1]["status"] == "online"
    assert emitted[0][2] == "device_status_changed"


def test_register_heartbeat_does_not_emit(monkeypatch):
    """心跳（已在线设备重复注册）不得每次广播，避免 60s 一次的通知噪音。"""
    device = DesktopDevice(
        device_id="dev-1", account_id=uuid4(), name="", platform="",
        bridge_origin="http://h:1", bridge_token_encrypted=encrypt_value("t"),
        is_default=True, status="online",
    )
    emitted = _capture_device_emits(monkeypatch)
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    _service(session).register(
        account_id=device.account_id, device_id="dev-1", bridge_origin="http://h:2", bridge_token="t2"
    )

    assert emitted == []


def test_register_emits_when_transitioning_offline_to_online(monkeypatch):
    device = DesktopDevice(
        device_id="dev-1", account_id=uuid4(), name="", platform="",
        bridge_origin="http://h:1", bridge_token_encrypted=encrypt_value("t"),
        is_default=True, status="offline",
    )
    emitted = _capture_device_emits(monkeypatch)
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    _service(session).register(
        account_id=device.account_id, device_id="dev-1", bridge_origin="http://h:2", bridge_token="t2"
    )

    assert emitted and emitted[0][1]["status"] == "online"


def test_revoke_emits_revoked(monkeypatch):
    device = DesktopDevice(
        device_id="dev-1", account_id=uuid4(), name="", platform="",
        bridge_origin="http://h:1", bridge_token_encrypted=encrypt_value("t"),
        is_default=True, status="online",
    )
    emitted = _capture_device_emits(monkeypatch)
    session = _SessionStub([_QueryStub(one_or_none_result=device)])

    _service(session).revoke(device.account_id, "dev-1")

    assert emitted and emitted[0][0] == "dev-1" and emitted[0][1]["status"] == "revoked"


# ------------------------------------------------- verify_bridge_token（设备网关鉴权）

def test_verify_bridge_token_accepts_matching_token():
    device = DesktopDevice(
        device_id="dev-1",
        account_id=uuid4(),
        bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("secret-token"),
        status="online",
    )
    session = _SessionStub([_QueryStub(first_result=device)])

    assert _service(session).verify_bridge_token("dev-1", "secret-token") is True


def test_verify_bridge_token_rejects_wrong_revoked_or_missing():
    wrong = DesktopDevice(
        device_id="dev-1", account_id=uuid4(), bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("secret-token"), status="online",
    )
    revoked = DesktopDevice(
        device_id="dev-1", account_id=uuid4(), bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("secret-token"), status="revoked",
    )

    assert _service(_SessionStub([_QueryStub(first_result=wrong)])).verify_bridge_token("dev-1", "other") is False
    assert _service(_SessionStub([_QueryStub(first_result=revoked)])).verify_bridge_token("dev-1", "secret-token") is False
    assert _service(_SessionStub([_QueryStub(first_result=None)])).verify_bridge_token("missing", "t") is False
    assert _service(_SessionStub()).verify_bridge_token("", "t") is False


# ------------------------------------------------- 同机身份归并（machine_key）

def test_normalize_machine_key_ignores_install_and_version_variance():
    """归并键只取主机名+平台+架构：换安装形态/升级版本/系统升级都不能拆成两台。"""
    from internal.service.desktop_device_service import normalize_machine_key

    base = normalize_machine_key(name="WIN-SKJR7V57HO7", platform="win32", arch="x64")
    assert base == normalize_machine_key(name="win-skjr7v57ho7", platform="WIN32", arch="X64")
    assert base != normalize_machine_key(name="OTHER-PC", platform="win32", arch="x64")
    # 全空上报不造键（否则所有空上报会被并成同一台机器）
    assert normalize_machine_key(name="", platform="", arch="") == ""


def test_register_new_identity_revokes_same_machine_old_identity():
    """同一台机器换安装形态（生产版 ↔ Dev 版 userData 不同）注册新 device_id 时，
    旧行必须收敛为 revoked：否则设备列表出现「同名两台、版本一旧一新」，
    解绑旧的以后历史会话还会被判离线（2026-12-03 实测）。"""
    account_id = uuid4()
    old = DesktopDevice(
        device_id="old-device",
        account_id=account_id,
        machine_key="win-skjr7v57ho7|win32|x64",
        name="WIN-SKJR7V57HO7",
        platform="win32",
        arch="x64",
        client_version="0.1.51",
        bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("old"),
        is_default=True,
        status="online",
    )
    lookup = _QueryStub(one_or_none_result=None)
    siblings = _QueryStub(all_result=[old])
    reset_defaults = _QueryStub()
    session = _SessionStub([lookup, siblings, reset_defaults])

    _service(session).register(
        account_id=account_id,
        device_id="new-device",
        bridge_origin="http://h:2",
        bridge_token="new",
        name="WIN-SKJR7V57HO7",
        platform="win32",
        arch="x64",
        client_version="0.1.54",
    )

    assert old.status == "revoked"
    assert old.is_default is False
    created = session.added[0]
    assert created.device_id == "new-device"
    assert created.machine_key == "win-skjr7v57ho7|win32|x64"
    assert created.is_default is True


def test_resolve_bridge_for_falls_back_to_same_machine_online_identity():
    """历史会话绑旧 device_id：同机新身份在线时必须回退，否则「设备在线却报离线」。"""
    account_id = uuid4()
    old = DesktopDevice(
        device_id="old-device",
        account_id=account_id,
        machine_key="win|win32|x64",
        bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("old"),
        status="revoked",
    )
    sibling = DesktopDevice(
        device_id="new-device",
        account_id=account_id,
        machine_key="win|win32|x64",
        bridge_origin="http://h:2",
        bridge_token_encrypted=encrypt_value("new"),
        status="online",
        last_seen_at=_utcnow_naive(),
    )
    # 1) 指定 device_id 查在线行 → 未命中；2) 取锚点行 → old；3) 找同机在线行 → sibling
    session = _SessionStub(
        [
            _QueryStub(one_or_none_result=None),
            _QueryStub(one_or_none_result=old),
            _QueryStub(first_result=sibling),
        ]
    )

    assert _service(session).resolve_bridge_for(account_id, "old-device") == ("http://h:2", "new")


def test_resolve_bridge_for_does_not_fall_back_without_machine_key():
    """旧数据无 machine_key 时不得回退：否则可能落到另一台电脑执行。"""
    account_id = uuid4()
    old = DesktopDevice(
        device_id="old-device",
        account_id=account_id,
        machine_key="",
        bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("old"),
        status="revoked",
    )
    session = _SessionStub(
        [_QueryStub(one_or_none_result=None), _QueryStub(one_or_none_result=old)]
    )

    assert _service(session).resolve_bridge_for(account_id, "old-device") is None


def test_list_devices_hides_revoked_by_default():
    """解绑即从设备列表消失（用户删除动作）；排障可显式 include_revoked。"""
    account_id = uuid4()
    active = DesktopDevice(
        device_id="dev-1", account_id=account_id, bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("a"), status="online",
    )
    session = _SessionStub([_QueryStub(all_result=[active])])

    rows = _service(session).list_devices(account_id)

    assert [row["device_id"] for row in rows] == ["dev-1"]
    assert session._queries == []


def test_device_bindable_allows_revoked_identity_when_same_machine_online():
    """旧 device_id 已解绑、同机新身份在线：绑定不应失败（用户看到设备在线）。"""
    account_id = uuid4()
    old = DesktopDevice(
        device_id="old-device",
        account_id=account_id,
        machine_key="win|win32|x64",
        bridge_origin="http://h:1",
        bridge_token_encrypted=encrypt_value("old"),
        status="revoked",
    )
    sibling = DesktopDevice(
        device_id="new-device",
        account_id=account_id,
        machine_key="win|win32|x64",
        bridge_origin="http://h:2",
        bridge_token_encrypted=encrypt_value("new"),
        status="online",
        last_seen_at=_utcnow_naive(),
    )
    session = _SessionStub(
        [
            _QueryStub(one_or_none_result=old),
            _QueryStub(one_or_none_result=old),
            _QueryStub(first_result=sibling),
        ]
    )

    assert _service(session).device_bindable(account_id, "old-device") is True
