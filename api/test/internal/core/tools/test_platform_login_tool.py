"""platform_login 工具测试：登录态查询 + 未登录时的可执行指引。

背景（2026-10-14）：小红书/抖音的「自己账号作品」与「发布」都要登录态。小钰需要能查清
登录状态，并在未登录时给出**可执行的下一步**（让用户在桌面客户端扫码），而不是干等或
误把公开内容当成用户自己账号的内容。
"""

import importlib
import json
from types import SimpleNamespace
from uuid import uuid4

module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.platform_tools.platform_login"
)


class _FakeService:
    def __init__(self, sessions):
        self._sessions = sessions

    def list_sessions(self, *, account_id):
        return self._sessions


def _patch(monkeypatch, *, account, sessions):
    monkeypatch.setattr(module, "_load_account", lambda account_id: account)
    # 工具内部 `from app.http.module import injector` + injector.get(...)
    import app.http.module as module_pkg

    monkeypatch.setattr(module_pkg.injector, "get", lambda cls: _FakeService(sessions), raising=False)


_SESSIONS_LOGGED_OUT = [
    {
        "platform": "xhs",
        "name": "小红书",
        "enabled": True,
        "logged_in": False,
        "status": "none",
        "device_id": "",
        "last_verified_at": None,
        "last_error": "",
    }
]
_SESSIONS_LOGGED_IN = [
    {
        "platform": "xhs",
        "name": "小红书",
        "enabled": True,
        "logged_in": True,
        "status": "active",
        "device_id": "dev-1",
        "last_verified_at": None,
        "last_error": "",
    }
]


def test_missing_account_returns_readable_error(monkeypatch):
    monkeypatch.setattr(module, "_load_account", lambda account_id: None)
    payload = json.loads(module.platform_login()._run(account_id=""))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_not_logged_in_returns_actionable_guidance(monkeypatch):
    _patch(monkeypatch, account=SimpleNamespace(id=uuid4()), sessions=_SESSIONS_LOGGED_OUT)

    payload = json.loads(module.platform_login()._run(account_id=str(uuid4())))

    assert payload["ok"] is True
    assert payload["logged_in_platforms"] == []
    # 必须给出可执行指引：桌面客户端扫码 + 明确「服务端不代登录」
    guidance = payload["action_required"]
    assert "桌面客户端" in guidance and "扫码" in guidance
    assert "服务端不代登录" in guidance


def test_logged_in_reports_ready(monkeypatch):
    _patch(monkeypatch, account=SimpleNamespace(id=uuid4()), sessions=_SESSIONS_LOGGED_IN)

    payload = json.loads(module.platform_login()._run(account_id=str(uuid4())))

    assert payload["ok"] is True
    assert payload["logged_in_platforms"] == ["xhs"]
    assert "action_required" not in payload
    assert "登录态就绪" in payload["message"]


def test_unknown_platform_filter_is_rejected(monkeypatch):
    _patch(monkeypatch, account=SimpleNamespace(id=uuid4()), sessions=_SESSIONS_LOGGED_OUT)

    payload = json.loads(module.platform_login()._run(platform="weibo", account_id=str(uuid4())))

    assert payload["ok"] is False
    assert "未接入" in payload["error"]


def test_platform_filter_selects_single_platform(monkeypatch):
    _patch(monkeypatch, account=SimpleNamespace(id=uuid4()), sessions=_SESSIONS_LOGGED_IN)

    payload = json.loads(module.platform_login()._run(platform="XHS", account_id=str(uuid4())))

    assert payload["ok"] is True
    assert [item["platform"] for item in payload["sessions"]] == ["xhs"]


# ── platform_my_works：抓自己账号作品（浏览在设备端、解析在服务端） ────────────

works_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.platform_tools.platform_my_works"
)


def test_my_works_returns_links_and_next_step_hint(monkeypatch):
    monkeypatch.setattr(works_module, "_load_account", lambda account_id: SimpleNamespace(id=uuid4()))

    import internal.service.platform_works_service as works_service

    monkeypatch.setattr(
        works_service,
        "fetch_platform_works",
        lambda *, account_id, platform: {
            "ok": True,
            "platform": "xhs",
            "platform_name": "小红书",
            "works": [
                {"note_id": "a" * 24, "url": f"https://www.xiaohongshu.com/explore/{'a' * 24}", "title": "开悟篇"},
                {"note_id": "b" * 24, "url": f"https://www.xiaohongshu.com/explore/{'b' * 24}", "title": "抄经篇"},
            ],
            "note_count": 2,
        },
    )

    payload = json.loads(works_module.platform_my_works()._run(platform="xhs", account_id=str(uuid4())))

    assert payload["ok"] is True
    assert payload["note_count"] == 2
    assert payload["links"][0].startswith("https://www.xiaohongshu.com/explore/")
    # 必须指向下一步（复用既有风格学习，不新建第二套）
    assert "video_style_learn" in payload["hint"]


def test_my_works_respects_limit(monkeypatch):
    monkeypatch.setattr(works_module, "_load_account", lambda account_id: SimpleNamespace(id=uuid4()))
    import internal.service.platform_works_service as works_service

    monkeypatch.setattr(
        works_service,
        "fetch_platform_works",
        lambda *, account_id, platform: {
            "ok": True,
            "platform": "xhs",
            "works": [{"note_id": str(i), "url": f"https://www.xiaohongshu.com/explore/{i}"} for i in range(30)],
        },
    )

    payload = json.loads(works_module.platform_my_works()._run(platform="xhs", limit=3, account_id=str(uuid4())))

    assert payload["note_count"] == 3


def test_my_works_passes_through_login_required(monkeypatch):
    monkeypatch.setattr(works_module, "_load_account", lambda account_id: SimpleNamespace(id=uuid4()))
    import internal.service.platform_works_service as works_service

    monkeypatch.setattr(
        works_service,
        "fetch_platform_works",
        lambda *, account_id, platform: {
            "ok": False,
            "platform": "xhs",
            "login_required": True,
            "error": "小红书 尚未登录（或登录已失效）：请在桌面客户端打开「平台登录」扫码后重试",
        },
    )

    payload = json.loads(works_module.platform_my_works()._run(platform="xhs", account_id=str(uuid4())))

    assert payload["ok"] is False
    assert payload["login_required"] is True
    assert "扫码" in payload["error"]
