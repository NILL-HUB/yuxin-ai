"""工作区浏览器桥与 browser_action 工作区分支（P2，2026-12-10）。

## 要守住的三件事

1. **桥本身**：只监听 127.0.0.1、profile 在持久卷、动作白名单、文件操作限 /work
2. **接线**：browser_action 在有工作区时**先**走容器内桥，失败**静默降级** P0
3. **护栏不因换环境失效**：验证码拦截、动作预算、路径校验在工作区模式下同样生效

真实浏览器行为（navigate/upload/download）在本机实测脚本里验证，
单测只钉契约与降级逻辑——桥的 Playwright 调用不适合在无浏览器环境跑。
"""

from __future__ import annotations

import importlib
import json
import uuid
from pathlib import Path

import pytest


def _api_root() -> Path:
    """向上找 api/ 根（测试目录层级会变，不能写死 parents[N]）。"""
    for parent in Path(__file__).resolve().parents:
        if (parent / "scripts" / "agent_workspace_browser.py").exists():
            return parent
    raise RuntimeError("找不到 api/ 根目录（scripts/agent_workspace_browser.py）")


def _bridge():
    path = _api_root() / "scripts" / "agent_workspace_browser.py"
    spec = importlib.util.spec_from_file_location("agent_workspace_browser", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bridge_source() -> str:
    return (_api_root() / "scripts" / "agent_workspace_browser.py").read_text(
        encoding="utf-8"
    )


def _tool_module():
    return importlib.import_module(
        "internal.core.tools.builtin_tools.providers.browser_automation.browser_action"
    )


class TestBridgeContract:
    def test_listens_on_loopback_only(self, ):
        source = _bridge_source()
        assert '"127.0.0.1"' in source, (
            "桥必须只监听 127.0.0.1：容器外不可达，主项目经 daemon exec 调"
        )

    def test_persistent_profile_on_work_volume(self):
        module = _bridge()
        assert module.DEFAULT_PROFILE == "/work/.browser-profile", (
            "profile 必须落在持久卷，否则容器 stop/start 后登录态丢失"
        )
        source = _bridge_source()
        assert "launch_persistent_context" in source
        assert "user_data_dir=self.profile_dir" in source

    def test_action_whitelist(self):
        module = _bridge()
        for action in (
            "navigate",
            "snapshot",
            "click",
            "type",
            "upload_file",
            "download_file",
            # 工作台手动接管（2026-12-11）
            "click_xy",
            "type_text",
            "press_key",
        ):
            assert action in module._ALLOWED_ACTIONS
        assert "drop_database" not in module._ALLOWED_ACTIONS

    def test_sessions_are_isolated_by_page(self):
        """同一账号多会话必须各一个 page，不能共享页面状态。"""
        source = _bridge_source()
        assert "_page_for" in source
        assert "MAX_PAGES" in source
        assert "_page_last_action" in source
        assert "session_id" in source

    def test_screenshot_does_not_extend_idle_timer(self):
        """工作台截图轮询只算查看，不能续空闲回收计时。"""
        source = _bridge_source()
        assert "last_action" in source
        assert "截图只是" in source or "不续" in source

    def test_bridge_enforces_session_policy(self):
        """只读/域名白名单与 P0 共用 browser_policy，桥必须逐动作校验。"""
        source = _bridge_source()
        assert "_policies" in source
        assert "policy_block_reason" in source
        assert "policy_blocked" in source

    def test_workspace_payload_carries_policy(self):
        from internal.service.workspace_browser_client import build_bridge_payload

        payload = build_bridge_payload(
            {
                "action": "navigate",
                "session_id": "conv-1",
                "read_only": True,
                "allowed_origins": ["https://example.com"],
            }
        )
        assert payload["read_only"] is True
        assert payload["allowed_origins"] == ["https://example.com"]

    def test_file_actions_restricted_to_work(self):
        source = _bridge_source()
        assert 'if not path.startswith("/work/")' in source
        assert 'if not target.startswith("/work/")' in source

    def test_only_http_urls(self):
        source = _bridge_source()
        assert 'url.startswith(("http://", "https://"))' in source, (
            "不许 file:// / data: 等协议（防读宿主/容器内任意文件）"
        )

    def test_idle_close_keeps_profile(self):
        module = _bridge()
        assert module.IDLE_CLOSE_SECONDS >= 600, (
            "浏览器常驻吃 200~400MB，工作区 1GB，空闲必须释放"
        )
        source = _bridge_source()
        assert "profile 保留" in source, "空闲关闭必须说明保留 profile"

    def test_unknown_action_returns_readable_error(self):
        module = _bridge()
        session = module.BrowserSession("/tmp/does-not-matter")
        result = session.act({"action": "rm_rf"})
        assert result["ok"] is False
        assert "不支持" in result["error"]


class TestGracefulStopContract:
    """停止容器前必须先 flush 浏览器 profile（否则休眠后登录态丢失）。"""

    def test_scheduler_has_single_stop_entry(self):
        from pathlib import Path

        source = (_api_root() / "internal" / "service" / "workspace_scheduler.py").read_text(
            encoding="utf-8"
        )
        assert "def stop_container" in source
        # 源码里是 shell 里的 JSON（可能带反斜杠转义），只断言两个关键字段
        assert "action" in source and "close" in source, (
            "stop 前必须让容器内浏览器 close（flush cookie/localStorage）"
        )
        assert "client.stop(str(workspace_id))" in source

    def test_all_stop_callers_use_single_entry(self):
        """三处调用方都必须走 stop_container，漏一处登录态就会丢。"""
        from pathlib import Path

        root = _api_root() / "internal" / "service"
        service_src = (root / "agent_workspace_service.py").read_text(encoding="utf-8")
        admin_src = (root / "admin_agent_workspace_service.py").read_text(encoding="utf-8")
        for src, label in ((service_src, "agent_workspace_service"), (admin_src, "admin")):
            assert "stop_container(" in src, f"{label} 未走单一 stop 入口"
            # 直接 client.stop 只允许出现在 scheduler 里
            assert ".client_for(host).stop(" not in src, (
                f"{label} 绕过 stop_container 直接 stop —— 会跳过 profile flush"
            )

    def test_bridge_clears_stale_singleton_locks(self):
        """SIGKILL 会留下 SingletonLock，重启前必须清理（否则浏览器起不来）。"""
        source = _bridge_source()
        assert "_clear_stale_locks" in source
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            assert name in source

    def test_bridge_is_single_threaded(self):
        """Playwright sync API 绑定线程：ThreadingHTTPServer 会跨线程崩。"""
        source = _bridge_source()
        assert 'HTTPServer(("127.0.0.1"' in source
        assert "= ThreadingHTTPServer(" not in source, (
            "桥必须单线程：Playwright sync API 跨线程会崩"
        )

    def test_upload_reports_actual_files(self):
        """上传要回传 input.files（headless 不派发 change，页面文案不可靠）。"""
        source = _bridge_source()
        assert "el.files ? Array.from(el.files)" in source
        assert '"files": files' in source


class TestDockerfileWiring:
    def test_image_copies_and_starts_bridge(self):
        dockerfile = (_api_root() / "docker" / "agent-workspace.Dockerfile").read_text(
            encoding="utf-8"
        )
        assert "COPY agent_workspace_browser.py /opt/agent-tools/" in dockerfile, (
            "镜像必须把桥复制进去（否则工作区模式永远降级）"
        )
        assert "agent_workspace_browser.py >> /tmp/browser-bridge.log" in dockerfile, (
            "CMD 必须拉起桥（否则容器里 9222 无人监听）"
        )


class _FakeWorkspaceService:
    def __init__(self, *, status="running", exec_result=None, raise_exec=False):
        self.status_value = {
            "has_workspace": True,
            "status": status,
        }
        self.exec_result = exec_result or {
            "exit_code": 0,
            "stdout": json.dumps({"ok": True, "url": "https://example.com", "title": "T"}),
            "stderr": "",
        }
        self.raise_exec = raise_exec
        self.commands: list[str] = []

    def status(self, account_id):
        return dict(self.status_value)

    def exec(self, account_id, *, command, timeout_seconds=60, workdir=""):
        self.commands.append(command)
        if self.raise_exec:
            raise RuntimeError("daemon 不可达")
        return dict(self.exec_result)


class TestBrowserActionWorkspaceBranch:
    def _tool(self, service, monkeypatch, *, browser_in_workspace=True, enabled=True):
        module = _tool_module()
        monkeypatch.setattr(
            module.BrowserActionTool,
            "_workspace_service",
            lambda self: service if (enabled and browser_in_workspace) else None,
        )
        tool = module.BrowserActionTool(requester=str(uuid.uuid4()))
        return module, tool

    def test_bridge_result_passed_through_with_workspace_flag(self, monkeypatch):
        service = _FakeWorkspaceService()
        module, tool = self._tool(service, monkeypatch)
        result = tool._try_workspace_browser(
            {
                "action": "navigate",
                "url": "https://example.com",
                "timeout": 30000,
                "wait_ms": 0,
                "session_id": "s1",
            }
        )
        assert result is not None
        assert result["ok"] is True and result["workspace"] is True
        assert result["url"] == "https://example.com"
        # 命令必须经 daemon exec 访问容器内 127.0.0.1:9222
        assert "http://127.0.0.1:9222/act" in service.commands[-1]
        assert "base64 -d" in service.commands[-1], "payload 走 base64 避免转义问题"

    def test_payload_maps_wait_ms_to_seconds(self, monkeypatch):
        import base64
        import re

        service = _FakeWorkspaceService()
        module, tool = self._tool(service, monkeypatch)
        tool._try_workspace_browser(
            {"action": "wait", "timeout": 5000, "wait_ms": 2500, "session_id": "s"}
        )
        command = service.commands[-1]
        encoded = re.search(r"printf %s '([^']+)'", command).group(1)
        payload = json.loads(base64.b64decode(encoded).decode("utf-8"))
        assert payload["seconds"] == 2.5
        assert payload["timeout_ms"] == 5000

    def test_exec_failure_degrades_and_cools_down(self, monkeypatch):
        from internal.service import workspace_browser_client

        service = _FakeWorkspaceService(raise_exec=True)
        module, tool = self._tool(service, monkeypatch)
        account = tool.requester
        workspace_browser_client.reset(account)
        assert tool._try_workspace_browser({"action": "navigate", "session_id": "s"}) is None
        assert not workspace_browser_client.ready(account), (
            "失败后必须冷却，避免每次都先失败"
        )
        workspace_browser_client.reset(account)

    def test_no_bridge_returns_none(self, monkeypatch):
        from internal.service import workspace_browser_client

        service = _FakeWorkspaceService(
            exec_result={
                "exit_code": 7,
                "stdout": "",
                "stderr": "curl: (7) Failed to connect to 127.0.0.1 port 9222",
            }
        )
        module, tool = self._tool(service, monkeypatch)
        workspace_browser_client.reset(tool.requester)
        assert tool._try_workspace_browser({"action": "navigate", "session_id": "s"}) is None
        workspace_browser_client.reset(tool.requester)

    def test_stopped_workspace_still_tried(self, monkeypatch):
        """stopped 的工作区允许尝试（exec 会自动唤醒），不因此跳过。"""
        service = _FakeWorkspaceService(status="stopped")
        module, tool = self._tool(service, monkeypatch)
        assert tool._try_workspace_browser({"action": "snapshot", "session_id": "s"}) is not None

    def test_no_workspace_skips(self, monkeypatch):
        service = _FakeWorkspaceService()
        service.status_value = {"has_workspace": False, "status": None}
        module, tool = self._tool(service, monkeypatch)
        assert tool._try_workspace_browser({"action": "navigate", "session_id": "s"}) is None
        assert service.commands == []

    def test_disabled_config_skips(self, monkeypatch):
        service = _FakeWorkspaceService()
        module, tool = self._tool(service, monkeypatch, browser_in_workspace=False)
        assert tool._try_workspace_browser({"action": "navigate", "session_id": "s"}) is None

    def test_captcha_in_workspace_still_blocks(self, monkeypatch):
        """换到容器里跑也不能绕过验证码护栏。"""
        service = _FakeWorkspaceService(
            exec_result={
                "exit_code": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "url": "https://protected.example",
                        "title": "Just a moment...",
                        "text": "Verify you are human before continuing",
                    }
                ),
                "stderr": "",
            }
        )
        module, tool = self._tool(service, monkeypatch)
        result = tool._try_workspace_browser(
            {"action": "navigate", "url": "https://protected.example", "session_id": "s"}
        )
        assert result["ok"] is False
        assert result.get("error_code") == "captcha_blocked"

    def test_workspace_save_login_is_noop_message(self, monkeypatch):
        service = _FakeWorkspaceService()
        module, tool = self._tool(service, monkeypatch)
        reply = json.loads(tool._workspace_profile_action("save_login"))
        assert reply["ok"] is True and reply["workspace"] is True
        assert "/work/.browser-profile" in reply["message"]
        assert service.commands == [], "save_login 在工作区模式不该执行命令"

    def test_workspace_clear_login_removes_profile_dir(self, monkeypatch):
        service = _FakeWorkspaceService(
            exec_result={"exit_code": 0, "stdout": "cleared\n", "stderr": ""}
        )
        module, tool = self._tool(service, monkeypatch)
        reply = json.loads(tool._workspace_profile_action("clear_login"))
        assert reply["ok"] is True
        assert "rm -rf /work/.browser-profile" in service.commands[-1]

    def test_workspace_result_declares_workbench_and_strips_screenshot(self, monkeypatch):
        """工作区结果必须走统一后处理：面板要能打开，截图不能进模型上下文。"""
        service = _FakeWorkspaceService(
            exec_result={
                "exit_code": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "screenshot_b64": "abc",
                        "url": "https://example.com",
                        "title": "Example",
                    }
                ),
                "stderr": "",
            }
        )
        module, tool = self._tool(service, monkeypatch)
        tool.session_id = "conv-9"
        result = json.loads(tool._run(action="screenshot"))
        assert "screenshot_b64" not in result
        assert result["image_available"] is True
        assert result["workbench"]["id"] == "conv-9"
        assert result["workbench"]["channel"] == "workspace"

    def test_workspace_upload_is_not_rejected_as_unsupported(self, monkeypatch):
        service = _FakeWorkspaceService(
            exec_result={
                "exit_code": 0,
                "stdout": json.dumps({"ok": True, "files": []}),
                "stderr": "",
            }
        )
        module, tool = self._tool(service, monkeypatch)
        tool.session_id = "conv-9"
        result = json.loads(
            tool._run(action="upload_file", selector="#f", path="/work/a.txt")
        )
        assert result["ok"] is True
        assert result.get("error_code") != "unsupported_in_channel"
