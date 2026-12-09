"""目录越界信号转译（API 侧唯一入口）。

## 为什么需要这层（2026-12-09 逐端点实测）

worker 已有安全根校验，但同一语义返回**至少三种形态**：

| 端点 | 越界返回 |
|---|---|
| `/exec`, `/exec_stream` | 结构化：`{"needs_scope_grant": true, "path": "E:\\"}` ✅ |
| `/file` (list) | 裸文本：`目录越界（安全根 C:\\Users\\Administrator）` |
| `/file` (read/search)、`/snapshot` | 裸文本：`路径超出允许目录: E:\\x` |

裸文本形态下模型只看到「越界」，不知道可以调 `os_workspace_scope` 申请，
于是反复重试或改用终端绕过（实测 `dsk-scope-grant` 场景 28 次 os_terminal
扫全盘）。本层把所有形态统一成 `error_code=needs_scope_grant` + `scope_path`
+ 申请指引，模型无论调哪个工具都拿到同样的可操作信号。

**新增 worker 端点若引入新文案，必须补进 `SCOPE_VIOLATION_MARKERS` 并加测试**，
否则又回到「看到裸错误只会重试」的老路。
"""

import pytest

from internal.service.host_scope_guard import (
    SCOPE_VIOLATION_MARKERS,
    annotate_cwd_fallback,
    annotate_scope_violation,
    is_under_any_root,
)


class TestScopeMarkerCoverage:
    def test_all_known_worker_wording_is_registered(self):
        """实测到的每种 worker 文案都必须能被识别。

        这是「新增端点/文案必须登记」的守卫：worker 是独立二进制，改不了它的
        输出格式，只能在 API 侧覆盖。漏一种 = 该端点的越界又变回裸错误。
        """
        wording_samples = [
            "目录越界（安全根 C:\\Users\\Administrator）",   # /file list
            "路径超出允许目录",                              # /snapshot
            "路径超出允许目录: E:\\x",                       # /file read/search
            "E:\\ 不在当前会话的允许范围内（安全根与会话授权根之外）",  # /exec 文本部分
        ]
        for text in wording_samples:
            assert any(m in text for m in SCOPE_VIOLATION_MARKERS), (
                f"未覆盖的 worker 文案：{text!r}"
            )


class TestStructuredForm:
    """形态 1：worker 已给结构化信号（/exec）。"""

    def test_fills_unified_fields_without_duplicating_hint(self):
        raw = {
            "ok": False,
            "needs_scope_grant": True,
            "path": "E:\\",
            "error": "目录 E:\\ 不在当前会话的允许范围内。请先调用 os_workspace_scope 请求用户授权。",
        }
        out = annotate_scope_violation(dict(raw), requested_path="")

        assert out["error_code"] == "needs_scope_grant"
        assert out["scope_path"] == "E:\\"
        # worker 文案已含指引，不重复追加（避免同一句说两遍）
        assert out["error"] == raw["error"]
        assert out["error"].count("os_workspace_scope") == 1


class TestPlainTextForm:
    """形态 2/3：裸文本（/file、/snapshot）。"""

    def test_directory_escape_with_safe_root(self):
        raw = {
            "ok": False,
            "error": "目录越界（安全根 C:\\Users\\Administrator）",
        }
        out = annotate_scope_violation(dict(raw), requested_path="F:\\")

        assert out["error_code"] == "needs_scope_grant"
        assert out["needs_scope_grant"] is True
        assert out["scope_path"] == "F:\\"
        assert out["safe_root"] == "C:\\Users\\Administrator"
        assert "os_workspace_scope" in out["error"]

    def test_path_outside_allowed_dir_with_inline_target(self):
        """`路径超出允许目录: E:\\x` —— 目标路径在文案里，要能解析。"""
        raw = {"ok": False, "error": "路径超出允许目录: E:\\proj\\a.txt"}
        out = annotate_scope_violation(dict(raw), requested_path="")

        assert out["error_code"] == "needs_scope_grant"
        assert out["scope_path"] == "E:\\proj\\a.txt"
        assert "os_workspace_scope" in out["error"]

    def test_requested_path_wins_over_inline_when_both_present(self):
        raw = {"ok": False, "error": "路径超出允许目录: E:\\from-text"}
        out = annotate_scope_violation(dict(raw), requested_path="E:\\from-payload")

        assert out["scope_path"] == "E:\\from-payload"


class TestNegativeCases:
    def test_success_result_untouched(self):
        ok = {"ok": True, "entries": []}
        assert annotate_scope_violation(dict(ok), requested_path="E:\\") == ok

    def test_business_error_not_marked(self):
        """文件不存在 / 回收站无此条目 等业务错误不得标成需要授权。"""
        for err in ("文件不存在", "回收站中未找到对应条目", "补丁格式错误"):
            out = annotate_scope_violation({"ok": False, "error": err})
            assert "error_code" not in out, err
            assert "needs_scope_grant" not in out, err

    def test_existing_error_code_not_overwritten(self):
        """工具自己判定的 error_code 优先，不被本层覆盖。"""
        raw = {"ok": False, "error": "目录越界（安全根 X）", "error_code": "custom_code"}
        out = annotate_scope_violation(dict(raw))
        assert out["error_code"] == "custom_code"


class TestGrantMismatch:
    def test_marks_mismatch_when_target_already_granted(self):
        """已授权却仍被 worker 拒 → DB 与 worker 边界不一致，要标记。"""
        raw = {"ok": False, "error": "目录越界（安全根 C:\\Users）"}
        out = annotate_scope_violation(
            dict(raw), requested_path="E:\\proj", session_scopes=["E:\\"]
        )
        assert out["grant_mismatch"] is True

    def test_no_mismatch_when_target_outside_grants(self):
        raw = {"ok": False, "error": "目录越界（安全根 C:\\Users）"}
        out = annotate_scope_violation(
            dict(raw), requested_path="F:\\x", session_scopes=["E:\\"]
        )
        assert "grant_mismatch" not in out


class TestRootMatching:
    @pytest.mark.parametrize(
        "path,roots,expected",
        [
            ("E:\\proj\\a.txt", ["E:\\"], True),
            ("E:\\proj", ["E:\\"], True),
            ("E:\\", ["E:\\"], True),
            ("E:/proj/a.txt", ["E:\\"], True),        # 正反斜杠
            ("e:\\proj", ["E:\\"], True),             # 盘符大小写
            ("E:\\proj2\\x", ["E:\\proj"], False),    # 前缀必须是目录边界
            ("F:\\x", ["E:\\"], False),
            ("", ["E:\\"], False),
            ("E:\\x", None, False),
        ],
    )
    def test_prefix_matching_respects_dir_boundary(self, path, roots, expected):
        assert is_under_any_root(path, roots) is expected


class TestCwdFallback:
    def test_reports_fallback_when_actual_differs(self):
        out = annotate_cwd_fallback(
            {"ok": True, "cwd": "C:\\Users\\Administrator"},
            requested_cwd="E:\\",
        )
        assert out["cwd_fallback"] == {
            "requested": "E:\\",
            "actual": "C:\\Users\\Administrator",
        }
        assert "os_workspace_scope" in out["notice"]

    def test_same_dir_no_noise(self):
        out = annotate_cwd_fallback(
            {"ok": True, "cwd": "C:\\Users\\Administrator"},
            requested_cwd="c:/users/administrator",
        )
        assert "cwd_fallback" not in out

    def test_failure_result_untouched(self):
        """失败结果不追加 cwd 提示（错误本身已说明问题）。"""
        raw = {"ok": False, "error": "命令超时"}
        assert annotate_cwd_fallback(dict(raw), requested_cwd="E:\\") == raw

    def test_empty_requested_cwd_no_noise(self):
        raw = {"ok": True, "cwd": "C:\\Users"}
        assert annotate_cwd_fallback(dict(raw), requested_cwd="") == raw
