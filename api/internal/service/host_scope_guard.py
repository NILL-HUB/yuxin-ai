"""本机目录越界的「信号转译」（API 侧唯一入口）。

## 背景（2026-12-09 实测）

worker（桌面端）**已经有**安全根校验：`os_file_task` 读 `E:\\` 返回

    {"ok": false, "error": "目录越界（安全根 C:\\Users\\Administrator）"}

授权机制也是通的：`SessionScopeService.grant(scope_root="E:\\")` → `_inject_session_scopes`
注入 → worker 放行（实测读出 E 盘目录）。但存在两个缺口：

1. **越界错误是裸文本**：没有 `error_code: needs_scope_grant`，模型不知道
   可以调 `os_workspace_scope` 申请，只能反复重试或改用终端绕过；
2. **`cwd` 越界被静默回退**：`os_terminal(cwd="E:\\")` 实际在
   `C:\\Users\\Administrator` 执行却返回 `ok: true`，模型与用户都不知道
   执行目录被换掉了。

## 为什么不在 API 侧重新实现路径判定

路径边界必须**单一权威**。worker 运行在用户机器上，只有它知道该机器的
`safe_root`、盘符布局、以及「安全根 ∪ 会话授权根」叠加后的真实边界。
若 API 侧再写一套白名单，需要把 `safe_root` 同步过来（设备注册上报或从
错误文本学习）——那是一个**会过期的缓存**，漂移后会造成「API 放行、
worker 拒绝」的双重真相源。

所以本模块只做两件事：
- 把 worker 的**判定结果**翻译成模型能行动的**结构化信号**；
- 把**静默降级**（cwd 回退）变成显式提示。

判定本身仍由 worker 负责。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable

logger = logging.getLogger(__name__)

__all__ = [
    "SCOPE_VIOLATION_MARKER",
    "annotate_scope_violation",
    "annotate_cwd_fallback",
    "is_under_any_root",
]

#: worker 越界文案的**全部已知形态**（2026-12-09 逐端点实测所得）。
#:
#: 同一语义在 worker 里有至少 3 种说法——这是本模块存在的理由：
#:   /exec, /exec_stream  → 结构化 {"needs_scope_grant": true, "path": ...}（已完整）
#:   /file (list)         → 「目录越界（安全根 C:\\Users\\Administrator）」
#:   /file (read/search)  → 「路径超出允许目录: E:\\x」
#:   /snapshot            → 「路径超出允许目录」
#: 新增端点若引入新文案，**必须补进本表并加测试**，否则模型又回到「看到裸错误
#: 只会重试/绕路」的老路。
SCOPE_VIOLATION_MARKERS: tuple[str, ...] = (
    "目录越界",
    "路径超出允许目录",
    "超出允许目录",
    "不在当前会话的允许范围内",
)

#: 兼容旧引用：主标记（最常见形态）
SCOPE_VIOLATION_MARKER = SCOPE_VIOLATION_MARKERS[0]

#: 从 `目录越界（安全根 C:\Users\Administrator）` 里取安全根
_SAFE_ROOT_RE = re.compile(r"安全根\s*[:：]?\s*([^）)\n]+)")

#: 从 `路径超出允许目录: E:\x` 里取目标路径
_VIOLATION_PATH_RE = re.compile(r"(?:超出允许目录|不在当前会话的允许范围内)\s*[:：]?\s*([^\n]+)")

#: 已授权但仍被拒时，附带的可申请路径
_GRANT_HINT = (
    "【需要授权】{target} 不在当前会话的工作区授权范围内。"
    "请调用 os_workspace_scope(path={target!r}, reason=为什么需要) 发起授权"
    "（用户会收到确认弹窗），批准后**重试原操作**。"
    "不要改用电脑控制（computer_action）或改写命令绕过——那是越权。"
)


def _normalize_path(value: Any) -> str:
    """路径规范化（用于比较，不用于展示）。

    Windows 盘符大小写、正反斜杠、尾部斜杠都会造成「看起来不一样」的误判，
    这里统一成：小写、正斜杠、去尾斜杠。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace("\\", "/")
    # 折叠重复斜杠（保留 UNC 前缀 //）
    text = re.sub(r"(?<!:)/{2,}", "/", text)
    if len(text) > 1 and text.endswith("/"):
        text = text.rstrip("/") or "/"
    return text.lower()


def is_under_any_root(path: Any, roots: Iterable[str] | None) -> bool:
    """路径是否位于任一授权根之下（含根本身）。"""
    normalized = _normalize_path(path)
    if not normalized:
        return False
    for root in roots or []:
        normalized_root = _normalize_path(root)
        if not normalized_root:
            continue
        if normalized == normalized_root:
            return True
        # 前缀匹配必须落在路径分隔符上，避免 /data/proj 命中 /data/project
        if normalized.startswith(normalized_root.rstrip("/") + "/"):
            return True
    return False


def annotate_scope_violation(
    result: Any,
    *,
    requested_path: str = "",
    session_scopes: Iterable[str] | None = None,
) -> Any:
    """把 worker 的目录越界结果统一成 `needs_scope_grant` 结构化信号。

    覆盖 worker 的全部已知形态（见 ``SCOPE_VIOLATION_MARKERS``）：

    - **已结构化**（`/exec`、`/exec_stream` 返回 `needs_scope_grant: true`）：
      补齐统一字段名（`error_code` / `scope_path`），不重复追加指引——
      worker 的文案已经足够模型行动。
    - **裸文本**（`/file`、`/snapshot` 的两个变体）：转成结构化 + 追加申请指引。

    Args:
        result: `call_host_worker` 的返回。
        requested_path: 本次请求的目标路径（来自 payload，可为空）。
        session_scopes: 当前会话的活跃授权根（用于识别「已授权仍被拒」的不一致）。

    Returns:
        原对象（就地补字段）或原样返回。
    """
    if not isinstance(result, dict) or result.get("ok"):
        return result

    # 形态 1：worker 已给结构化信号 —— 只补齐统一字段名，不动文案
    if result.get("needs_scope_grant") is True:
        result.setdefault("error_code", "needs_scope_grant")
        target = str(result.get("path") or requested_path or "").strip()
        if target:
            result.setdefault("scope_path", target)
        _flag_grant_mismatch(result, target, session_scopes)
        return result

    # 形态 2/3：裸文本，需要转译
    error = str(result.get("error") or result.get("message") or "")
    if not any(marker in error for marker in SCOPE_VIOLATION_MARKERS):
        return result

    # 已有其它结构化错误码（工具自己判断的）：不覆盖，避免两套语义打架
    if result.get("error_code"):
        return result

    target = str(requested_path or "").strip()
    safe_root = ""
    matched = _SAFE_ROOT_RE.search(error)
    if matched:
        safe_root = matched.group(1).strip()
    if not target:
        path_matched = _VIOLATION_PATH_RE.search(error)
        if path_matched:
            target = path_matched.group(1).strip()

    result["error_code"] = "needs_scope_grant"
    result["needs_scope_grant"] = True
    if target:
        result["scope_path"] = target
    if safe_root:
        result["safe_root"] = safe_root

    _flag_grant_mismatch(result, target, session_scopes)

    hint_target = target or "该目录"
    result["error"] = f"{error}\n{_GRANT_HINT.format(target=hint_target)}"
    return result


def _flag_grant_mismatch(
    result: dict,
    target: str,
    session_scopes: Iterable[str] | None,
) -> None:
    """已授权却仍被拒 → DB 授权与 worker 边界不一致，标记出来便于排查。"""
    if not target or not session_scopes:
        return
    if not is_under_any_root(target, session_scopes):
        return
    result["grant_mismatch"] = True
    logger.warning(
        "目录越界但目标已在会话授权根内（DB 与 worker 不一致）path=%s scopes=%s",
        target,
        list(session_scopes),
    )


def annotate_cwd_fallback(result: Any, *, requested_cwd: str = "") -> Any:
    """`os_terminal` 的 cwd 被 worker 回退到安全根时，显式告知模型。

    worker 对 cwd 越界的处理是**静默回退**（返回 `ok: true` 且 cwd 变成安全根）。
    对用户是危险的：他以为命令在自己指定目录执行，实际在别处（可能误删/误建
    文件）。这里把回退变成可见提示，并不改变命令已执行的事实。
    """
    if not isinstance(result, dict) or not result.get("ok"):
        return result
    requested = str(requested_cwd or "").strip()
    if not requested:
        return result
    actual = str(result.get("cwd") or "").strip()
    if not actual:
        return result
    if _normalize_path(requested) == _normalize_path(actual):
        return result

    result["cwd_fallback"] = {"requested": requested, "actual": actual}
    result["notice"] = (
        f"注意：请求的工作目录 {requested} 在安全根之外，实际已在 {actual} 执行。"
        f"如需在 {requested} 执行，请先用 os_workspace_scope(path={requested!r}) 申请授权后重试。"
    )
    return result
