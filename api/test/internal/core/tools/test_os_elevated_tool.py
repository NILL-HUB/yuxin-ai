"""按需提权工具 `os_elevated`（2026-12-03 方案 B）。

## 为什么这些断言值得写

提权是本项目**权限最高**的能力（拿到即为整机管理员）。它必须同时满足：

1. **白名单**：只能执行预登记的端点，不能变成 root shell；
2. **不可嵌套**：`/elevate` 自身不在白名单 → 不能「提权进程再提权」当放大器；
3. **用户取消 = 明确失败**：UAC 点「否」要如实告知未执行，
   **禁止**静默回退到终端/沙箱绕路（与 device_required 的 fallback_forbidden 同源）；
4. **reason 必填**：确认卡上要能回答「为什么要给管理员权限」；
5. **拒绝要可读**：用户看到的是「这一步没有执行」，不是 `rc=5`。

网络与 UAC 全被替身接管——**不会真的弹框、不会真提权**。
"""
import json
from types import SimpleNamespace

import pytest

import importlib

# 注意：包 `host_os/__init__.py` 导出同名**函数** os_elevated，
# `from ... import os_elevated` 拿到的是函数而非模块 → 必须用 importlib。
oe = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.host_os.os_elevated"
)


def _tool(**kw):
    return oe.os_elevated(account_id="acc-1", **kw)


class TestSchemaAndWhitelist:
    def test_is_base_tool(self):
        """`BaseTool` 子类（不是单输入 Tool）——多参数必须如此。"""
        tool = _tool()
        assert type(tool).__name__ == "OsElevatedTool"

    def test_declares_expected_params(self):
        props = _tool().args_schema.model_json_schema().get("properties") or {}
        assert {"purpose", "payload", "reason"} <= set(props.keys())

    def test_purpose_and_reason_required(self):
        required = _tool().args_schema.model_json_schema().get("required") or []
        assert "purpose" in required
        assert "reason" in required

    @pytest.mark.parametrize("bad", ["/rm-rf", "/exec_background", "/elevate", "", "cleanup"])
    def test_rejects_out_of_whitelist(self, bad):
        """`/exec_background` 与 `/elevate` 都不是提权入口——
        前者绕过确认卡后的部分守卫，后者是提权放大器。"""
        payload = json.loads(_tool().invoke({"purpose": bad, "reason": "x"}))
        assert payload["ok"] is False
        assert "不支持提权执行" in payload["error"]

    def test_whitelist_matches_worker_side(self):
        """工具侧白名单必须与 worker 侧 `ELEVATABLE_PURPOSES` 一致。

        两处不一致的后果：工具放行但 worker 拒绝（用户白等一次 UAC 弹窗），
        或工具拒绝但 worker 放行（能力不可达）。
        """
        import importlib.util
        from pathlib import Path as _P

        worker_path = _P(__file__).resolve().parents[4] / "scripts/os_automation_worker.py"
        src = worker_path.read_text(encoding="utf-8")
        # 静态解析字面量集合，避免导入 worker（它会读 env、拉 HTTP server）
        import ast

        found = None
        for node in ast.walk(ast.parse(src)):
            if (
                isinstance(node, ast.Assign)
                and any(getattr(t, "id", "") == "ELEVATABLE_PURPOSES" for t in node.targets)
                and isinstance(node.value, ast.Call)
            ):
                try:
                    found = set(ast.literal_eval(node.value.args[0]))
                except Exception:
                    found = None
        assert found is not None, "未能解析 worker 侧 ELEVATABLE_PURPOSES"
        assert found == set(oe.ELEVATABLE_PURPOSES), (
            f"两侧白名单不一致：仅工具侧 {set(oe.ELEVATABLE_PURPOSES) - found}，"
            f"仅 worker 侧 {found - set(oe.ELEVATABLE_PURPOSES)}"
        )


class TestInputValidation:
    def test_empty_reason_rejected(self):
        payload = json.loads(_tool().invoke({"purpose": "/defrag", "reason": "   "}))
        assert payload["ok"] is False
        assert "reason" in payload["error"]

    def test_missing_account_rejected(self):
        payload = json.loads(oe.os_elevated().invoke({"purpose": "/defrag", "reason": "x"}))
        assert payload["ok"] is False
        assert "账号" in payload["error"]


class TestWorkerResponseHandling:
    """worker `/elevate` 的各种 status 都要转成用户可读结论。"""

    def _install(self, monkeypatch, result):
        monkeypatch.setattr(oe, "call_host_worker", lambda *a, **kw: result)

    def test_cancelled_ux_is_explicit(self, monkeypatch):
        """UAC 点「否」：必须说「这一步没有执行」，且给出重试办法。"""
        self._install(monkeypatch, {"ok": False, "status": "cancelled", "error": "x"})
        payload = json.loads(_tool().invoke({"purpose": "/defrag", "reason": "整理碎片"}))
        assert payload["ok"] is False
        assert "取消了系统授权" in payload["error"]
        assert "重新弹出授权窗口" in payload["error"]

    def test_unsupported_platform_is_honest(self, monkeypatch):
        """Linux/macOS 不支持提权：如实说明，不假装成功。"""
        self._install(
            monkeypatch,
            {"ok": False, "status": "unsupported", "error": "按需提权目前仅支持 Windows"},
        )
        payload = json.loads(_tool().invoke({"purpose": "/defrag", "reason": "x"}))
        assert payload["ok"] is False
        assert "仅支持 Windows" in payload["error"]

    def test_timeout_marks_uncertain(self, monkeypatch):
        """超时不能当作失败——任务可能仍在后台跑，标 timeout 让模型不要盲目重试。"""
        self._install(
            monkeypatch, {"ok": False, "status": "timeout", "error": "超时未返回"}
        )
        payload = json.loads(_tool().invoke({"purpose": "/defrag", "reason": "x"}))
        assert payload["timeout"] is True

    def test_success_passes_through_result(self, monkeypatch):
        inner = {"ok": True, "op": "analyze", "fragmentation_percent": 12}
        self._install(monkeypatch, {"ok": True, "status": "succeeded", "result": inner})
        payload = json.loads(_tool().invoke({"purpose": "/defrag", "reason": "整理碎片"}))
        assert payload["ok"] is True
        assert payload["elevated"] is True
        assert payload["purpose"] == "/defrag"
        assert payload["label"] == "分析或整理磁盘碎片"
        assert payload["result"]["fragmentation_percent"] == 12

    def test_client_error_does_not_crash(self, monkeypatch):
        monkeypatch.setattr(
            oe, "call_host_worker",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("bridge down")),
        )
        payload = json.loads(_tool().invoke({"purpose": "/defrag", "reason": "x"}))
        assert payload["ok"] is False
        assert "bridge down" in payload["error"]


class TestNeedsAdminElevatability:
    """`needs_admin` 结果必须带提权指引，否则模型不会知道有 `os_elevated` 这条路。"""

    def test_defrag_analyze_reports_elevatable(self):
        from pathlib import Path as _P

        src = (
            _P(__file__).resolve().parents[4] / "scripts/os_disk_defrag.py"
        ).read_text(encoding="utf-8")
        assert '"elevatable": True' in src
        assert '"elevate_purpose": "/defrag"' in src
        # 旧文案「请以管理员身份运行桌面客户端」会把用户推去做他看不懂的事
        assert "请以管理员身份运行桌面客户端" not in src

    def test_cleanup_categories_still_flag_needs_admin(self):
        from pathlib import Path as _P

        src = (_P(__file__).resolve().parents[4] / "scripts/os_cleanup.py").read_text(
            encoding="utf-8"
        )
        assert "needs_admin=True" in src
