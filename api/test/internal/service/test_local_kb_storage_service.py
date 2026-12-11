"""本地知识库设备通道单测（取根目录 / 按需读字节 / 删除）。

本地库（storage_location=local）的文件只存在于用户电脑上：
- 产物登记前要拿到**稳定目录**（worker 临时目录会被清扫）；
- 解析需要字节时按需拉取（原文件不上云）；
- 删除移入本机回收站。
桌面离线时一律给**可读错误**（不静默失败）。
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.service import local_kb_storage_service as mod


def test_root_requires_online_device(monkeypatch):
    """没有可用设备时明确报不可用。

    2026-12-05 起「取根目录」不再只看桌面 bridge：手机 App 走设备网关，
    因此错误文案不再限定「桌面」，而是「未指定设备 / 设备不在线」。
    无 device_id 时连网关也无从下发，必须 fail 且给出可读原因。
    """
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: None)
    result = mod.resolve_local_kb_root(account_id=uuid4())
    assert result["ok"] is False
    assert result["unavailable"] is True
    # 文案要覆盖两种端（桌面/手机），不能只说「桌面」
    assert "设备" in result["error"]


def test_root_falls_back_to_device_gateway_for_mobile(monkeypatch):
    """手机 App 场景：没有 bridge HTTP 端口，必须经设备网关下发。"""
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: None)

    called = {}

    class _FakeGateway:
        def call_device(self, device_id, *, purpose, payload, timeout):
            called["device_id"] = device_id
            called["purpose"] = purpose
            called["payload"] = payload
            return {"ok": True, "root": "/storage/emulated/0/钰见我", "device_id": device_id}

    import app.http.module as module_pkg

    monkeypatch.setattr(module_pkg.injector, "get", lambda _cls: _FakeGateway())

    result = mod.resolve_local_kb_root(account_id=uuid4(), device_id="mobile-dev-1")
    assert result["ok"] is True
    assert result["root"] == "/storage/emulated/0/钰见我"
    # 必须走 /localfile 用途、并把 op=root 传给设备
    assert called["device_id"] == "mobile-dev-1"
    assert called["purpose"] == "/localfile"
    assert called["payload"] == {"op": "root"}


def test_gateway_offline_reports_readable_error(monkeypatch):
    """设备网关判定设备离线（返回 None）时，文案要能指导用户。"""
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: None)

    class _OfflineGateway:
        def call_device(self, *a, **kw):
            return None

    import app.http.module as module_pkg

    monkeypatch.setattr(module_pkg.injector, "get", lambda _cls: _OfflineGateway())

    result = mod.resolve_local_kb_root(account_id=uuid4(), device_id="mobile-dev-1")
    assert result["ok"] is False
    assert result["unavailable"] is True
    assert "不在线" in result["error"]


def test_root_returns_device_dir(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(
        mod, "_post_local_file",
        lambda **_: {"ok": True, "root": r"C:\Users\me\Documents\钰见我本地素材", "device_id": "dev-1"},
    )
    result = mod.resolve_local_kb_root(account_id=uuid4())
    assert result["ok"] is True
    assert result["root"].endswith("钰见我本地素材")
    assert result["device_id"] == "dev-1"


def test_read_decodes_bytes_and_reports_size(monkeypatch):
    import base64

    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(
        mod, "_post_local_file",
        lambda **_: {"ok": True, "size_bytes": 5, "content_base64": base64.b64encode(b"hello").decode()},
    )
    result = mod.read_local_kb_file(account_id=uuid4(), path=r"D:\x\a.mp4")
    assert result["ok"] is True
    assert result["content"] == b"hello"
    assert result["size_bytes"] == 5


def test_read_requires_path():
    assert mod.read_local_kb_file(account_id=uuid4(), path="")["ok"] is False


def test_read_surfaces_device_error(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(mod, "_post_local_file", lambda **_: {"ok": False, "error": "path_outside_local_kb_root"})
    result = mod.read_local_kb_file(account_id=uuid4(), path=r"D:\other\a.mp4")
    assert result["ok"] is False
    assert "path_outside_local_kb_root" in result["error"]


def test_delete_moves_to_local_recycle_bin(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(mod, "_post_local_file", lambda **_: {"ok": True, "removed": True})
    result = mod.delete_local_kb_file(account_id=uuid4(), path=r"D:\x\a.mp4")
    assert result["ok"] is True and result["removed"] is True


def test_stat_reports_exists_size_and_type(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda *a, **k: ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(
        mod,
        "_post_local_file",
        lambda **_: {"ok": True, "exists": True, "size": 9, "mtime": 123, "is_dir": False},
    )
    result = mod.stat_local_kb_file(
        account_id=uuid4(), path=r"D:\kb.txt", device_id="dev-1", root=r"D:\kb"
    )
    assert result == {"ok": True, "exists": True, "size": 9, "mtime": 123, "is_dir": False}


class TestGatewayOriginDevice:
    """网关型设备（手机 App）的识别与解析分流（2026-12-05）。

    手机 App 没有本地 HTTP 服务，注册时 `bridge_origin` 存占位值
    `gateway://device`。这类设备：
    - 仍要有 device 记录（在线判定、会话绑定都依赖）；
    - 但 `resolve_bridge` / `resolve_bridge_for` 必须返回 None，
      让调用方自动走设备网关下发——而不是拿占位值去拼 HTTP 地址。
    """

    def test_is_gateway_origin(self):
        from internal.service.desktop_device_service import is_gateway_origin

        assert is_gateway_origin("gateway://device") is True
        assert is_gateway_origin("GATEWAY://DEVICE") is True
        assert is_gateway_origin("http://127.0.0.1:9876") is False
        assert is_gateway_origin("") is False
        assert is_gateway_origin(None) is False

    def test_register_accepts_gateway_origin(self, monkeypatch):
        """注册时 gateway:// 占位应被接受，不再被 http(s) 前缀校验拦下。"""
        from uuid import uuid4

        from internal.service import desktop_device_service as module

        service = module.DesktopDeviceService(db=SimpleNamespace(session=SimpleNamespace()))

        captured = {}

        class _Query:
            def filter(self, *a, **k):
                return self

            def one_or_none(self):
                return None

        monkeypatch.setattr(
            service,
            "db",
            SimpleNamespace(
                session=SimpleNamespace(
                    query=lambda *a, **k: _Query(),
                    add=lambda obj: captured.setdefault("obj", obj),
                )
            ),
        )
        # 只需要确认「不因 origin 前缀抛错」，后续逻辑用桩替换掉
        monkeypatch.setattr(
            module, "encrypt_value", lambda v: f"enc:{v}", raising=False
        )
        monkeypatch.setattr(module, "normalize_machine_key", lambda **k: "mk", raising=False)

        try:
            service.register(
                account_id=uuid4(),
                device_id="mobile-1",
                bridge_origin="gateway://device",
                bridge_token="gateway-mobile-1",
                name="手机",
                platform="mobile",
            )
        except Exception as exc:  # noqa: BLE001
            # 除「origin 前缀」外，其余（DB/默认设备接管等）失败可接受——
            # 本用例只钉「不再因占位 origin 被拒」
            assert "bridge_origin 必须" not in str(exc), exc
        else:
            assert captured.get("obj") is not None

    def test_gateway_device_not_resolvable_as_http_bridge(self):
        """网关型设备不应被解析成 HTTP bridge（否则会去请求 gateway:// 地址）。"""
        from internal.service import desktop_device_service as module

        class _Device:
            bridge_origin = "gateway://device"
            bridge_token_encrypted = "enc"
            status = "online"
            is_default = True
            from datetime import UTC, datetime

            last_seen_at = datetime.now(UTC).replace(tzinfo=None)
            device_id = "mobile-1"

        class _Query:
            def filter(self, *a, **k):
                return self

            def order_by(self, *a, **k):
                return self

            def first(self):
                return _Device()

            def one_or_none(self):
                return _Device()

        service = module.DesktopDeviceService(
            db=SimpleNamespace(session=SimpleNamespace(query=lambda *a, **k: _Query()))
        )
        from uuid import uuid4

        assert service.resolve_bridge(uuid4()) is None
        assert service.resolve_bridge_for(uuid4(), "mobile-1") is None
