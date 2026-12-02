"""通用「按需提权」工具：把单个需要管理员权限的操作交给 Windows UAC。

## 为什么是独立工具（2026-12-03 用户决策：方案 B）

用户诉求：「能否让小钰拿到管理员权限？很多工作没有管理员权限只能让用户自己手动操作，
然而很多用户连复制黏贴命令行运行都看不懂。」

**否决了整包 `requireAdministrator`**：每次启动弹 UAC（比看不懂命令行更劝退），
且主进程+worker+全部工具都在 admin 上下文 → 一次误删的权限范围从用户目录变成
整个系统盘，现有 `needs_admin` fail-closed 检测也会恒为 True 而失效。

**本工具做的是**：只在某个具体动作上提权一次。链路：

```
Agent 调 os_elevated(purpose, payload, reason)
  → 确认卡（用户点「确认」，文案说明「会弹一次 Windows 授权框」）
  → 桌面 bridge → worker POST /elevate
  → ShellExecuteW("runas") 拉起短命管理员子进程
  → 子进程执行一个 purpose → 写结果文件 → 退出
```

## 安全边界（不可放宽）

1. **`purpose` 白名单**：只接受 worker 侧 `ELEVATABLE_PURPOSES` 里的端点，
   不接受任意命令。`/elevate` 自身不在名单内（防提权放大器）。
2. **`reason` 必填**：进入确认卡文案，用户看到「为什么要系统权限」。
3. **每次都要用户确认**（`always_confirm`）：UAC 语义就是每次问，不做授权缓存。
4. **不降级**：用户点「否」→ 明确告知未执行，禁止改用终端/沙箱绕路。
5. **既有守卫不松动**：子进程内 `/exec` 仍走删除命令守卫，`/cleanup` 仍走
   白名单根目录 + 时间阈值，提权不等于放开删除治理。

## 什么时候该用

先调**原工具**，看到返回里 `needs_admin: true` 再用本工具：
- `os_disk_defrag(op="analyze"/"optimize")` → 返回 `needs_admin: true`
- `os_disk_cleanup(op="clean", categories=[...])` → 含 `needs_admin` 分类时

不要一上来就提权——只读操作通常不需要。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import call_host_worker

logger = logging.getLogger(__name__)

#: 可提权端点（与 `api/scripts/os_automation_worker.py` 的
#: `ELEVATABLE_PURPOSES` 必须一致；工具侧先拦一道，让错误在确认卡之前出现）。
ELEVATABLE_PURPOSES = (
    "/file",
    "/recycle",
    "/snapshot",
    "/exec",
    "/exec_stream",
    "/system",
    "/cleanup",
    "/mover",
    "/defrag",
)

#: 端点 → 用户可读用途（进入确认卡，避免用户只看到 `/defrag` 这种内部路径）
PURPOSE_LABELS = {
    "/file": "读写电脑上的文件",
    "/recycle": "操作回收站文件",
    "/snapshot": "回滚文件改动",
    "/exec": "以系统权限运行一条命令",
    "/exec_stream": "以系统权限运行一条命令",
    "/system": "修改系统设置（注册表/进程）",
    "/cleanup": "清理系统级垃圾文件",
    "/mover": "移动安装在系统目录的软件",
    "/defrag": "分析或整理磁盘碎片",
}


class OsElevatedInput(BaseModel):
    """按需提权输入。"""

    purpose: str = Field(
        ...,
        description=(
            "要以管理员权限执行的端点。可选："
            "/defrag（磁盘碎片分析/整理）、/cleanup（系统级清理）、"
            "/mover（移动系统目录里的应用）、/exec（以系统权限运行命令）、"
            "/system（系统设置）、/file（文件读写）、/recycle（回收站）、"
            "/snapshot（回滚）。必须先用原工具确认确实返回 needs_admin=true。"
        ),
    )
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "要传给该端点的参数，原样复用原工具的入参。"
            "例：purpose=/defrag 时传 {\"op\":\"analyze\",\"drive\":\"C\"}；"
            "purpose=/cleanup 时传 {\"op\":\"clean\",\"categories\":[\"system_logs\"],\"confirm\":true}"
        ),
    )
    reason: str = Field(
        ...,
        description=(
            "一句话说明为什么要系统权限（会展示给用户，如「整理 C 盘碎片需要管理员权限」）"
        ),
    )


class OsElevatedTool(BaseTool):
    """按需提权工具（每次调用都会让 Windows 弹一次授权框）。"""

    name: str = "os_elevated"
    description: str = (
        "当某个操作返回「需要管理员权限」时，用本工具以管理员身份重新执行它。"
        "会弹出一次 Windows 授权窗口，用户点「是」后自动完成，不需要用户自己开命令行。"
        "用法：先用原工具（如 os_disk_defrag）执行，若结果里出现 needs_admin=true，"
        "再用本工具，purpose 填那个工具对应的端点、payload 填同样的参数。"
        "只读查看通常不需要管理员权限，不要一上来就提权。"
    )
    args_schema: type[BaseModel] = OsElevatedInput
    account_id: str = ""

    def _run(
        self,
        purpose: str = "",
        payload: dict[str, Any] | None = None,
        reason: str = "",
        **kwargs: Any,
    ) -> str:
        def _fail(message: str) -> str:
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

        normalized = str(purpose or "").strip()
        if normalized not in ELEVATABLE_PURPOSES:
            return _fail(
                f"不支持提权执行 {normalized or '（空）'}；"
                f"可选：{' / '.join(ELEVATABLE_PURPOSES)}"
            )
        normalized_reason = str(reason or "").strip()
        if not normalized_reason:
            return _fail("请说明为什么要系统权限（reason）")

        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法提权执行")

        request = {
            "purpose": normalized,
            "payload": dict(payload or {}),
            "requester": account_id,
        }
        try:
            result = call_host_worker(
                request,
                purpose="/elevate",
                error_prefix="提权执行失败",
                timeout=1900,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("提权执行失败 purpose=%s", normalized, exc_info=True)
            return _fail(f"提权执行失败：{exc}")

        if not isinstance(result, dict):
            return _fail("提权执行返回格式异常")

        status = str(result.get("status") or "")
        if status == "cancelled":
            return _fail(
                "你取消了系统授权，这一步没有执行。"
                "如果还想做，可以让我再试一次，Windows 会重新弹出授权窗口。"
            )
        if status == "unsupported":
            return _fail(str(result.get("error") or "当前系统不支持按需提权"))
        if status == "timeout":
            return json.dumps(
                {
                    "ok": False,
                    "error": str(result.get("error") or "管理员进程超时未返回结果"),
                    "timeout": True,
                },
                ensure_ascii=False,
            )
        if not result.get("ok"):
            return _fail(str(result.get("error") or "提权执行失败"))

        inner = result.get("result") if isinstance(result.get("result"), dict) else {}
        payload_out = {
            "ok": True,
            "elevated": True,
            "purpose": normalized,
            "label": PURPOSE_LABELS.get(normalized, normalized),
            "result": inner,
        }
        return json.dumps(payload_out, ensure_ascii=False, default=str)


def os_elevated(**kwargs: Any) -> BaseTool:
    """工厂函数（函数名必须与工具名一致，Provider 按此动态导入）。"""
    return OsElevatedTool(account_id=str(kwargs.get("account_id") or "").strip())


__all__ = ["OsElevatedTool", "OsElevatedInput", "ELEVATABLE_PURPOSES", "PURPOSE_LABELS"]
