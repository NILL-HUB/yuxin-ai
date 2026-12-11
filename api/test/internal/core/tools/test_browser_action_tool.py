import json
import importlib
import urllib.request

from internal.core.tools.builtin_tools.providers.browser_automation.browser_action import (
    BrowserActionTool,
)

browser_action_module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.browser_automation.browser_action"
)


def test_browser_action_returns_disabled_error_when_not_configured(monkeypatch):
    monkeypatch.delenv("BROWSER_AUTOMATION_URL", raising=False)
    monkeypatch.delenv("BROWSER_AUTOMATION_TOKEN", raising=False)
    monkeypatch.delenv("DESKTOP_BRIDGE_URL", raising=False)
    monkeypatch.delenv("DESKTOP_BRIDGE_TOKEN", raising=False)

    result = json.loads(BrowserActionTool()._run(action="navigate", url="https://example.com"))

    assert result["ok"] is False
    assert "默认关闭" in result["error"]


def test_browser_action_marks_desktop_offline_as_hard_stop(monkeypatch):
    """桌面端离线时必须硬停止，禁止模型改用终端/沙箱抓 HTML 冒充登录。"""
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload: {
            "ok": False,
            "error": "桌面端未连接",
            "error_code": "desktop_offline",
        },
    )

    result = json.loads(
        BrowserActionTool()._run(action="navigate", url="https://example.com")
    )

    assert result["hard_stop"] is True
    assert "os_terminal" in result["fallback_forbidden"]
    assert "execute_code" in result["fallback_forbidden"]
    assert "不要用终端" in result["error"]


def test_browser_action_calls_worker(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "title": "Example", "text": "hello"}

    monkeypatch.setattr(browser_action_module, "_call_worker", fake_call_worker)

    result = json.loads(
        BrowserActionTool()._run(
            action="click",
            url="https://example.com",
            selector="#btn",
            wait_ms=100,
            timeout=30000,
        )
    )

    assert result["ok"] is True
    assert result["text"] == "hello"
    assert captured["action"] == "click"
    assert captured["url"] == "https://example.com"
    assert captured["selector"] == "#btn"
    assert captured["wait_ms"] == 100


def test_browser_action_uses_desktop_bridge(monkeypatch):
    monkeypatch.setenv("DESKTOP_BRIDGE_URL", "http://127.0.0.1:9876")
    monkeypatch.setenv("DESKTOP_BRIDGE_TOKEN", "bridge-token")
    captured = {}

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"ok":true}'

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["auth"] = request.headers.get("Authorization")
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    result = json.loads(BrowserActionTool()._run(action="snapshot", url="https://example.com"))

    assert result["ok"] is True
    assert captured["url"] == "http://127.0.0.1:9876/browser"
    assert captured["auth"] == "Bearer bridge-token"


def test_browser_action_prefers_dynamic_desktop_bridge(monkeypatch):
    monkeypatch.setattr(
        "internal.service.desktop_bridge_resolver.resolve_desktop_bridge",
        lambda *args, **kwargs: ("http://dynamic-host:9876", "dynamic-token"),
    )
    monkeypatch.setenv("BROWSER_AUTOMATION_URL", "http://fallback:1")
    monkeypatch.setenv("BROWSER_AUTOMATION_TOKEN", "fallback-token")
    captured = {}

    class _FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"ok":true}'

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["auth"] = request.headers.get("Authorization")
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    tool = BrowserActionTool(requester="acct-1")
    result = json.loads(tool._run(action="snapshot", url="https://example.com"))

    assert result["ok"] is True
    assert captured["url"] == "http://dynamic-host:9876/browser"
    assert captured["auth"] == "Bearer dynamic-token"


def test_browser_action_passes_device_id_to_payload(monkeypatch):
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "title": "Example"}

    monkeypatch.setattr(browser_action_module, "_call_worker", fake_call_worker)

    BrowserActionTool(requester="acct-1", device_id="dev-2")._run(
        action="navigate", url="https://example.com"
    )

    assert captured["device_id"] == "dev-2"


def test_browser_action_passes_session_id_and_declares_workbench(monkeypatch):
    """同一会话必须复用 worker 页面（session_id），并在结果中声明工作台作业面。"""
    captured = {}

    def fake_call_worker(payload):
        captured.update(payload)
        return {"ok": True, "title": "Example", "url": "https://example.com/login"}

    monkeypatch.setattr(browser_action_module, "_call_worker", fake_call_worker)

    result = json.loads(
        BrowserActionTool(
            requester="acct-1", device_id="dev-2", session_id="conv-9"
        )._run(action="navigate", url="https://example.com/login")
    )

    assert captured["session_id"] == "conv-9"
    assert result["workbench"]["type"] == "browser_session"
    assert result["workbench"]["id"] == "conv-9"
    assert result["workbench"]["device_id"] == "dev-2"


def test_browser_action_returns_cancelled_without_calling_worker(monkeypatch):
    """用户已点停止：不再发起新的浏览器动作。"""
    called = {"value": False}

    def fake_call_worker(payload):
        called["value"] = True
        return {"ok": True}

    class _CancelledToken:
        def is_cancelled(self):
            return True

    monkeypatch.setattr(browser_action_module, "_call_worker", fake_call_worker)

    result = json.loads(
        BrowserActionTool(cancel_token=_CancelledToken())._run(
            action="navigate", url="https://example.com"
        )
    )

    assert called["value"] is False
    assert result["cancelled"] is True
    assert result["error_code"] == "cancelled"


def test_browser_action_strips_screenshot_payload_from_model_context(monkeypatch):
    """截图只走工作台后端接口：不能把 base64 回灌模型上下文/工具消息。"""
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload: {
            "ok": True,
            "title": "Login",
            "url": "https://example.com/login",
            "image_base64": "abc",
            "image_data_url": "data:image/jpeg;base64,abc",
        },
    )

    result = json.loads(
        BrowserActionTool(session_id="conv-1")._run(action="screenshot")
    )

    assert "image_base64" not in result
    assert "image_data_url" not in result
    assert result["image_available"] is True
    assert result["workbench"]["type"] == "browser_session"


def test_browser_action_captcha_is_scoped_stop_not_task_hard_stop(monkeypatch):
    """验证码只停用浏览器工具，不结束整个任务（交给模型换方案/交接用户）。"""
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload: {
            "ok": False,
            "session_id": "conv-1",
            "url": "https://example.com/login",
            "title": "Login",
            "error": "Captcha verification failed",
            "console": [
                {
                    "type": "error",
                    "text": (
                        "Refused to connect to 'data:,' because it violates the CSP; "
                        "https://challenges.cloudflare.com/turnstile blocked"
                    ),
                }
            ],
        },
    )

    result = json.loads(
        BrowserActionTool(session_id="conv-1")._run(
            action="click", selector="#login"
        )
    )

    assert result["ok"] is False
    assert result["error_code"] == "captcha_blocked"
    assert result.get("blocked") is True
    assert not result.get("hard_stop")
    assert result["agent_directive"]["kind"] == "handoff"
    assert result["agent_directive"]["stop_tool"] == "browser_action"
    assert result["agent_directive"]["handoff"] == "user"
    assert result["handoff"]["session_id"] == "conv-1"
    assert "继续" in result["handoff"]["message"]
    assert result["retryable"] is False
    assert "不要重复填写" in result["error"]
    assert "桌面设备" in result["error"]


def test_browser_action_does_not_misread_loaded_turnstile_widget(monkeypatch):
    """页面只是正常加载 Turnstile 组件（无失败/CSP 证据）时不得硬停止。"""
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload: {
            "ok": True,
            "session_id": "conv-1",
            "url": "https://example.com/login",
            "title": "Login",
            "console": [
                {
                    "type": "info",
                    "text": "loaded script https://challenges.cloudflare.com/turnstile/v0/api.js",
                }
            ],
        },
    )

    result = json.loads(
        BrowserActionTool(session_id="conv-1")._run(action="snapshot")
    )

    assert result["ok"] is True
    assert "error_code" not in result


def test_browser_action_budget_stops_runaway_loop(monkeypatch):
    """连续 20 次动作后强制停止，避免登录/验证码页面无限重试。"""
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload: {"ok": True, "session_id": "conv-1", "title": "Login"},
    )
    tool = BrowserActionTool(session_id="conv-1")

    results = [
        json.loads(tool._run(action="snapshot"))
        for _ in range(browser_action_module.MAX_ACTIONS_PER_RUN + 1)
    ]

    assert results[-2]["ok"] is True
    assert results[-1]["ok"] is False
    assert results[-1]["error_code"] == "browser_action_budget_exceeded"
    assert results[-1]["hard_stop"] is True


def test_browser_action_budget_warns_at_80_percent(monkeypatch):
    """预算只做安全网：到 80% 先给收尾提醒，不打断正常多步任务。"""
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload: {"ok": True, "session_id": "conv-1", "title": "Login"},
    )
    tool = BrowserActionTool(session_id="conv-1")
    threshold = int(browser_action_module.MAX_ACTIONS_PER_RUN * browser_action_module.BUDGET_WARNING_RATIO)

    results = [
        json.loads(tool._run(action="snapshot")) for _ in range(threshold)
    ]

    assert results[-2].get("budget_warning") is None
    assert "优先收尾" in results[-1]["budget_warning"]


def test_browser_action_marks_transient_worker_error_retryable(monkeypatch):
    """超时/连接类失败标 retryable，交给 Agent 对幂等动作自动重试。"""
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload: {
            "ok": False,
            "session_id": "conv-1",
            "error": "Timeout 30000ms exceeded",
        },
    )

    result = json.loads(
        BrowserActionTool(session_id="conv-1")._run(action="snapshot")
    )

    assert result["ok"] is False
    assert result["retryable"] is True
    assert result["error_code"] in {"agent_timeout", "network_error"}


def test_browser_action_passes_session_policy(monkeypatch):
    """只读/域名白名单是会话级策略：首次动作随 payload 下发，worker 保存。"""
    captured = {}
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload, timeout=None: captured.update(payload) or {"ok": True},
    )

    BrowserActionTool(session_id="conv-policy")._run(
        action="navigate",
        url="https://example.com",
        read_only=True,
        allowed_origins=["https://example.com"],
    )

    assert captured["read_only"] is True
    assert captured["allowed_origins"] == ["https://example.com"]


def test_upload_without_source_returns_actionable_error(monkeypatch):
    """云端上传需要 file_url；/work 路径只在工作区模式有效。"""
    monkeypatch.setattr(
        BrowserActionTool, "_workspace_service", lambda self: None
    )
    called = {"value": False}

    def fake_call_worker(payload, timeout=None):
        called["value"] = True
        return {"ok": True}

    monkeypatch.setattr(browser_action_module, "_call_worker", fake_call_worker)

    result = json.loads(
        BrowserActionTool(requester="acct-1", session_id="conv-1")._run(
            action="upload_file", selector="#file", path="/work/a.txt"
        )
    )

    assert result["ok"] is False
    assert result["error_code"] == "missing_file_source"
    assert "file_url" in result["error"]
    assert called["value"] is False, "没有 file_url 时不应打到 worker"


def test_upload_file_url_is_encoded_to_worker(monkeypatch):
    import base64
    import uuid

    monkeypatch.setattr(
        BrowserActionTool, "_workspace_service", lambda self: None
    )
    monkeypatch.setattr(
        browser_action_module,
        "_download_file_url",
        lambda url: (b"hello", "a.txt", "text/plain"),
    )
    captured = {}

    def fake_call_worker(payload, timeout=None):
        captured.update(payload)
        return {"ok": True, "files": [{"name": "a.txt", "size": 5}]}

    monkeypatch.setattr(browser_action_module, "_call_worker", fake_call_worker)

    result = json.loads(
        BrowserActionTool(requester=str(uuid.uuid4()), session_id="conv-1")._run(
            action="upload_file",
            selector="#file",
            file_url="https://example.com/a.txt",
        )
    )

    assert result["ok"] is True
    assert captured["file_b64"] == base64.b64encode(b"hello").decode()
    assert captured["file_name"] == "a.txt"
    assert captured["file_mime"] == "text/plain"


def test_download_saves_artifact_and_strips_base64(monkeypatch):
    import base64
    import uuid

    monkeypatch.setattr(
        BrowserActionTool, "_workspace_service", lambda self: None
    )
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload, timeout=None: {
            "ok": True,
            "download_b64": base64.b64encode(b"data").decode(),
            "filename": "报告.pdf",
        },
    )
    monkeypatch.setattr(
        browser_action_module,
        "_save_download_artifact",
        lambda account_id, filename, content, mime: {
            "entry_id": "e1",
            "name": filename,
            "size": len(content),
        },
    )

    result = json.loads(
        BrowserActionTool(requester=str(uuid.uuid4()), session_id="conv-1")._run(
            action="download_file", selector="#dl"
        )
    )

    assert result["ok"] is True
    assert result["artifact"]["name"] == "报告.pdf"
    assert result["download_available"] is True
    assert "download_b64" not in result


def test_browser_action_passes_tab(monkeypatch):
    """多标签：tab 参数随每次动作透传，worker 按 tab 切换页面。"""
    captured = {}
    monkeypatch.setattr(
        browser_action_module,
        "_call_worker",
        lambda payload, timeout=None: captured.update(payload) or {"ok": True},
    )

    BrowserActionTool(session_id="conv-tab")._run(
        action="snapshot", tab="tab-2"
    )

    assert captured["tab"] == "tab-2"
