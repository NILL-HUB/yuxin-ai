"""用户可见任务进度叙述层（单一权威入口）。

用户面流式对话只展示「任务执行步骤」：口语化中文、实时进度、多智能体卡片明细。
技术细节（CoT/英文工具名/工具参数/原始结果）只服务管理端与调试面，不再进入用户面。

本模块承担两件事，均为**唯一权威**：

1. ``resolve_tool_label``：工具名 → 用户可读中文名（优先级：工具对象 metadata →
   内置工具注册表 label → 系统内部工具映射 → 名称本身含中文 → 「工具」兜底）。
2. ``build_progress_thought`` 系列：构造 ``agent_progress`` 事件的统一入口。

载荷约定（承载在 ``AgentThought.tool_input[progress]``，不改模型、不写迁移）：

.. code-block:: json

    {
      "stage": "plan | dispatch | tool | subagent | agent | memory",
      "status": "pending | running | success | error",
      "tool_label": "谷歌Serper搜索",
      "agent_id": "task-1",
      "agent_name": "资料检索",
      "steps": [{"text": "查资料", "status": "pending"}],
      "agents": [{"id": "task-1", "name": "资料检索"}],
      "reason": "blocked | cancelled | timeout | redirected | interrupted | replayed | error",
      "text": "可选补充（如子任务结果摘要）",
      "duration_ms": 1200
    }

``reason`` 由前端映射为对应口语化文案（用户取消/超时/被拦截等），前端未识别的
reason 走通用失败文案。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from enum import Enum
from typing import Any, Optional
from uuid import UUID

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.agent.work_log import apply_work_log_contract

logger = logging.getLogger(__name__)

# tool_input 中承载进度载荷的字段名（与 deep_step 的 tool_input.timeline 同层约定）
PROGRESS_FIELD = "progress"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 「我先跟你确认…」「要不要我…？」这类**承诺型反问**：模型说完这句通常并不会真的
# 停下来等用户，而是继续调工具直接给出答案。把它当作过程叙述展示会让界面看起来
# 在等用户确认，与随后出现的最终回答自相矛盾（2026-12-04 AB 实测）。
# 判据只收「明确指向向用户提问/等待确认」的措辞，正常的执行型前言（「我先查一下」）
# 不受影响。
_CUE_ASK_PROMISE_RE = re.compile(
    r"(跟你确认|和你确认|先确认一下|确认一下你|问一下你|需要你确认|等你确认|"
    r"你的意思是|你想要的是|你是想|要不要我|需要我先|我先问|麻烦你(确认|补充|说明)|"
    r"请(先)?(确认|补充|提供))"
)

# 系统内部工具（非 provider 注册，或注册名为英文别名）的中文名兜底映射。
# 注意：provider 内置工具**不在此表**——它们的权威中文名在注册表 label，
# 由 _builtin_tool_label 统一反查，避免在此重复维护。
_INTERNAL_TOOL_LABELS: dict[str, str] = {
    # deepagents 内置工具（待办唯一权威是仓库 todo 工具，其中文名在注册表 label；
    # 库内置 write_todos 已被排除，见 deep_thinking_agent._exclude_deepagents_todo_middleware）
    "task": "子任务",
    "execute": "执行代码",
    "write_file": "写入文件",
    "save_file": "保存文件",
    "read_file": "读取文件",
    "edit_file": "编辑文件",
    "ls": "查看目录",
    "glob": "查找文件",
    "grep": "搜索内容",
    # 本仓库系统工具
    "search_knowledge_base": "知识库检索",
    "dataset_retrieval": "知识库检索",
    "recall_dataset": "知识库检索",
    "request_more_tools": "申请补充工具",
    "request_clarification": "向你确认",
    "os_file_task": "本机文件操作",
    "os_snapshot": "系统快照",
    "os_workspace_scope": "工作区授权",
    "os_system_control": "系统设置修改",
    "os_disk_cleanup": "磁盘清理",
    "memory_remove": "删除记忆",
    "send_email": "发送邮件",
    "send_sms": "发送短信",
    "platform_publish": "对外发布",
    "purge_recycle_bin_item": "彻底删除",
    "account_change_email": "修改邮箱",
    "account_change_password": "修改密码",
    "computer_action": "电脑操作",
    "browser_action": "浏览器操作",
    # 远端 MCP 工具按**末段小写**命中（`mcp__windows-mcp__Screenshot` → screenshot）。
    # 只收实测出现过、且语义明确的：MCP 的 tool_title 是英文原名，
    # 直接展示就是「完成 | Screenshot」（2026-11-15 浏览器实测）。
    "screenshot": "截屏",
    "snapshot": "屏幕快照",
    "powershell": "本机终端",
}

_FALLBACK_TOOL_LABEL = "工具"


class ProgressStage(str, Enum):
    """用户进度阶段。"""

    THOUGHT = "thought"  # 本轮思考/汇报（模型前言或推理摘要）
    PLAN = "plan"  # 任务拆解/步骤梳理
    DISPATCH = "dispatch"  # 多智能体派发
    TOOL = "tool"  # 单步工具执行
    SUBAGENT = "subagent"  # 深度思考的 subagent 调度
    AGENT = "agent"  # 多智能体生命周期（某智能体开始/完成）
    MEMORY = "memory"  # 记忆召回


class ProgressStatus(str, Enum):
    """用户进度状态。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    ERROR = "error"
    # 未真正执行就结束（用户取消）——与「执行失败」区分：失败是尝试过但没成，
    # 取消是根本没跑，用户需要看到「已取消」而不是误以为系统出错。
    CANCELLED = "cancelled"


# deep_step 的 status → 用户进度 status
_DEEP_STEP_STATUS_MAP: dict[str, str] = {
    "start": ProgressStatus.RUNNING.value,
    "success": ProgressStatus.SUCCESS.value,
    "error": ProgressStatus.ERROR.value,
    "warning": ProgressStatus.ERROR.value,
}

# 待办状态别名 → 规范态（单一权威：normalize_plan_steps / 深度时间线中间件 /
# 收尾快照三处共用，禁止各自再维护一份别名表）
_TODO_STATUS_ALIASES: dict[str, str] = {
    "completed": "completed",
    "complete": "completed",
    "done": "completed",
    "success": "completed",
    "succeeded": "completed",
    "finished": "completed",
    "error": "error",
    "failed": "error",
    "fail": "error",
    "failure": "error",
    "in_progress": "in_progress",
    "progress": "in_progress",
    "running": "in_progress",
    "working": "in_progress",
    "doing": "in_progress",
    "start": "in_progress",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "pending": "pending",
    "todo": "pending",
    "to_do": "pending",
    "wait": "pending",
    "waiting": "pending",
    "not_started": "pending",
}

# 规范态 → 用户进度状态（cancelled 由 normalize_plan_steps 提前跳过，此处仅兜底）
_TODO_STATUS_MAP: dict[str, str] = {
    "completed": ProgressStatus.SUCCESS.value,
    "in_progress": ProgressStatus.RUNNING.value,
    "error": ProgressStatus.ERROR.value,
    "pending": ProgressStatus.PENDING.value,
    # 用户停止时未完成的步骤：显示「已取消」，不能落成「待执行」（会被误读成还在等）
    "cancelled": "cancelled",
}


def normalize_todo_status(status: Any) -> str:
    """待办状态别名 → 规范态（pending/in_progress/completed/error/cancelled）。"""
    normalized = str(status or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _TODO_STATUS_ALIASES.get(normalized, "pending")


def _metadata_label(tool: Any) -> str:
    """读取工具对象的展示名。

    优先级：``display_label`` 属性（本仓库自建工具直接声明）→ metadata
    （MCP/CLI 的 binding_label/tool_title、技能 display_label）。
    """
    direct = str(getattr(tool, "display_label", "") or "").strip()
    if direct:
        return direct
    metadata = getattr(tool, "metadata", None)
    if not isinstance(metadata, dict):
        return ""
    for key in ("display_label", "tool_title", "binding_label"):
        value = str(metadata.get(key) or "").strip()
        if value:
            return value
    return ""


def _builtin_tool_label(tool_name: str) -> str:
    """内置工具注册表反查中文名（DB 镜像 / YAML 的 ToolEntity.label）。"""
    try:
        from app.http.module import injector
        from internal.core.tools.builtin_tools.providers import BuiltinProviderManager

        manager = injector.get(BuiltinProviderManager)
    except Exception:
        return ""
    try:
        for provider in manager.get_providers():
            entity = provider.get_tool_entity(tool_name)
            label = str(getattr(entity, "label", "") or "").strip()
            if label:
                return label
    except Exception:
        logger.debug("内置工具中文名反查失败: %s", tool_name, exc_info=True)
    return ""


def resolve_tool_label(tool_name: str, tool: Any = None) -> str:
    """工具名 → 用户可读中文名（唯一权威解析入口，绝不回退英文原名）。

    最后统一经 ``neutralize_tool_label`` 去供应商化：即使 YAML/DB/MCP 标签里
    带「千问 / Kolors / DuckDuckGo」等后端品牌，用户面也只显示能力名
    （图片生成 / 网页搜索），保持黑盒（2026-11-03 用户反馈）。
    """
    from internal.core.backend_privacy import neutralize_tool_label

    name = str(tool_name or "").strip()
    if not name:
        return _FALLBACK_TOOL_LABEL
    # MCP/远端工具名形如 `mcp__<server>__<Tool>`：先按**末段小写**查中文能力名。
    # 远端 tool_title 是英文原名（Screenshot/Snapshot），优先它等于放弃中文化，
    # 用户面只会看到「完成 | Snapshot」（2026-11-15 浏览器实测）。
    if "__" in name:
        tail = name.rsplit("__", 1)[-1].strip().lower()
        tail_label = _INTERNAL_TOOL_LABELS.get(tail, "")
        if tail_label:
            return neutralize_tool_label(name, tail_label)
    label = _metadata_label(tool)
    if label:
        return neutralize_tool_label(name, label)
    label = _builtin_tool_label(name)
    if label:
        return neutralize_tool_label(name, label)
    label = _INTERNAL_TOOL_LABELS.get(name) or _INTERNAL_TOOL_LABELS.get(name.lower(), "")
    if label:
        return neutralize_tool_label(name, label)
    # 自定义工具（API 工具等）注册名本身可读时原样使用
    if _CJK_RE.search(name):
        return neutralize_tool_label(name, name)
    return _FALLBACK_TOOL_LABEL


def resolve_task_uuid(value: Any) -> UUID:
    """任务标识 → UUID（非 UUID 字符串按命名空间哈希稳定化，保证同一标识幂等）。"""
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return uuid.uuid5(uuid.NAMESPACE_URL, str(value))


# ── 工具执行的可视化载荷（终端/沙箱/搜索/文件）────────────────────────────────
#
# 用户面不只想知道「用了什么工具」，还想知道「具体在跑什么、跑到哪、结果如何」。
# 但原始 stdout/命令行可能很长，也可能带 token；因此这里只产出**有界预览**：
# 命令/代码截断、输出只取末尾 N 行、密钥等敏感片段打码。完整结果仍由工具结果
# 原文承载（管理端技术面/数据库），用户面只消费这份摘要。

_TERMINAL_TOOL_NAMES = {"os_terminal"}
_SANDBOX_TOOL_NAMES = {"execute_code", "code_interpreter", "skill_exec", "workflow_code"}
_SEARCH_TOOL_NAMES = {
    "web_search",
    "search_knowledge_base",
    "dataset_retrieval",
    "recall_dataset",
}
_FILE_TOOL_NAMES = {
    "read_file",
    "write_file",
    "edit_file",
    "ls",
    "glob",
    "grep",
    "os_file_task",
    "os_snapshot",
}

#: 屏幕类工具的**末段名**（MCP 形如 `mcp__windows-mcp__Snapshot`）。
#: 与 `os_snapshot`（本仓库的「系统快照」文件类工具）不同：前者是"看一眼屏幕"。
_SCREEN_TOOL_TAILS = {"screenshot", "snapshot"}
#: 屏幕尺寸的两种来源：截屏结果里的 `Screenshot Original Size: (W,H)`，
#: 快照结果里的 `Visible Displays: 0:\\.\DISPLAY1 (0,0,W,H) primary`。
_SCREEN_SIZE_PATTERNS = (
    re.compile(r"Screenshot Original Size:\s*\((\d+)\s*,\s*(\d+)\)", re.IGNORECASE),
    re.compile(r"Visible Displays:[^\n]*?\(\s*\d+\s*,\s*\d+\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", re.IGNORECASE),
)

_OUTPUT_PREVIEW_MAX_CHARS = 2000
_OUTPUT_PREVIEW_MAX_LINES = 20
_COMMAND_PREVIEW_MAX_CHARS = 1200
_SUMMARY_MAX_CHARS = 160

_SECRET_FLAG_RE = re.compile(
    r"(?i)(--?(?:token|password|passwd|secret|api[-_]?key|authorization)\s+)(\S+)"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(token|password|passwd|secret|api[-_]?key|authorization)\b(\s*[=:]\s*)(\S+)"
)


def _tool_kind(tool_name: str) -> str:
    name = str(tool_name or "").strip()
    if name in _TERMINAL_TOOL_NAMES:
        return "terminal"
    if name in _SANDBOX_TOOL_NAMES:
        return "sandbox"
    if name in _SEARCH_TOOL_NAMES:
        return "search"
    if name in _FILE_TOOL_NAMES:
        return "file"
    # 屏幕类（本机截屏/快照）：MCP 名形如 `mcp__windows-mcp__Snapshot`，
    # 按末段判定；摘要从结果文本里的屏幕尺寸生成（见 build_tool_display_payload）。
    tail = name.rsplit("__", 1)[-1].strip().lower() if "__" in name else name.lower()
    if tail in _SCREEN_TOOL_TAILS:
        return "screen"
    return "tool"


def _redact_command(text: Any) -> str:
    """命令/代码预览中的常见密钥形态打码（不追求覆盖全部，只挡明显泄露）。"""
    value = str(text or "")
    value = _SECRET_FLAG_RE.sub(lambda m: f"{m.group(1)}***", value)
    value = _SECRET_ASSIGN_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", value)
    return value


def _strip_display_markdown(text: str) -> str:
    lines = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"^\d+\.\s+", "", line)
        lines.append(line.replace("**", "").replace("`", ""))
    return "\n".join(lines)


def _truncate_text(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _first_meaningful_line(value: Any, limit: int = _SUMMARY_MAX_CHARS) -> str:
    for line in _strip_display_markdown(str(value or "")).splitlines():
        if line.strip():
            return _truncate_text(line, limit)
    return ""


def _unwrap_mcp_result(payload: dict[str, Any]) -> dict[str, Any]:
    """把 MCP JSON-RPC 信封（``{"jsonrpc","id","result":{...}}``）摊平成结果体。

    摊平后 ``result.content[].text`` 里的文本作为 ``text`` 字段暴露，
    通用摘要分支即可抽出一句话——否则所有远程 MCP 工具都永远没有摘要
    （2026-11-15 实测：屏幕快照/截屏的 ``summary`` 一直是空串）。
    """
    if "jsonrpc" not in payload or not isinstance(payload.get("result"), dict):
        return payload
    result = dict(payload["result"])
    texts: list[str] = []
    for item in result.get("content") or []:
        if isinstance(item, dict):
            value = item.get("text")
            if isinstance(value, str) and value.strip():
                texts.append(value.strip())
    if texts and not result.get("text"):
        result["text"] = "\n".join(texts)
    return result


def _parse_payload(tool_result: Any) -> dict[str, Any] | None:
    if isinstance(tool_result, dict):
        return _unwrap_mcp_result(tool_result)
    if isinstance(tool_result, str):
        text = tool_result.strip()
        # MCP 工具结果常被 SSE 包装（`event: message` + 一条或多条 `data: {...}`）：
        # 逐行尝试解析，取第一条能解成 dict 的 data 行。此前只认以 `{` 开头的字符串，
        # 整类远程工具的 payload 恒为空、摘要恒为「」（2026-11-15 浏览器实测）。
        if "data:" in text and not text.startswith("{"):
            for line in text.splitlines():
                candidate = line.strip()
                if not candidate.startswith("data:"):
                    continue
                payload_text = candidate.split("data:", 1)[1].strip()
                if not payload_text.startswith("{"):
                    continue
                try:
                    payload = json.loads(payload_text)
                except Exception:  # noqa: BLE001 - 该行不是完整 JSON，继续下一条
                    continue
                if isinstance(payload, dict):
                    return _unwrap_mcp_result(payload)
            return None
        if text.startswith("{"):
            try:
                payload = json.loads(text)
            except Exception:  # noqa: BLE001 - 非 JSON 结果没有结构化字段
                return None
            if isinstance(payload, dict):
                return _unwrap_mcp_result(payload)
    return None


def _tail_output(
    stdout: Any, stderr: Any, *, stdout_truncated: bool = False, stderr_truncated: bool = False
) -> tuple[str, int, bool]:
    """合并 stdout/stderr → 末尾预览（行数与字符双重上限）。"""
    parts = [str(stdout or "").strip(), str(stderr or "").strip()]
    combined = "\n".join(part for part in parts if part).strip()
    if not combined:
        return "", 0, bool(stdout_truncated or stderr_truncated)
    lines = combined.splitlines()
    total_lines = len(lines)
    preview = "\n".join(lines[-_OUTPUT_PREVIEW_MAX_LINES:])
    truncated = (
        bool(stdout_truncated or stderr_truncated)
        or total_lines > _OUTPUT_PREVIEW_MAX_LINES
        or len(preview) > _OUTPUT_PREVIEW_MAX_CHARS
    )
    if len(preview) > _OUTPUT_PREVIEW_MAX_CHARS:
        preview = preview[-_OUTPUT_PREVIEW_MAX_CHARS:]
    return preview, total_lines, truncated


def _display_fields(**values: Any) -> dict[str, Any]:
    """去掉空值，避免前端拿到一堆无意义的空字段。"""
    result: dict[str, Any] = {}
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, bool) and value is False:
            continue
        if isinstance(value, int) and not isinstance(value, bool) and value == 0 and key in {
            "output_lines"
        }:
            continue
        result[key] = value
    return result


def build_tool_call_display_payload(tool_name: str, tool_args: Any) -> dict[str, Any]:
    """工具**开始执行**时的可视化载荷（命令/代码/目录），用于 running 卡片。"""
    args = tool_args if isinstance(tool_args, dict) else {}
    kind = _tool_kind(tool_name)
    if kind == "terminal":
        command = _truncate_text(_redact_command(args.get("command")), _COMMAND_PREVIEW_MAX_CHARS)
        return _display_fields(
            tool_kind="terminal",
            command=command,
            cwd=str(args.get("working_dir") or "").strip(),
            shell=str(args.get("shell") or "").strip(),
            summary=_truncate_text(command.splitlines()[0] if command else "", _SUMMARY_MAX_CHARS),
        )
    if kind == "sandbox":
        code = _truncate_text(_redact_command(args.get("code")), _COMMAND_PREVIEW_MAX_CHARS)
        return _display_fields(
            tool_kind="sandbox",
            command=code,
            summary=_first_meaningful_line(code) or "",
        )
    return _display_fields(tool_kind=kind) if kind != "tool" else {}


def build_tool_display_payload(
    tool_name: str,
    tool_result: Any,
    *,
    tool_args: Any = None,
    duration_ms: int = 0,
) -> dict[str, Any]:
    """工具**执行结束**时的可视化载荷：命令、退出码、有界输出预览与一句结果摘要。

    ``tool_args`` 用于兜底：部分工具的返回体不含 command（如错误/超时分支），
    但 running 卡片已经展示过命令，终态不能把命令弄丢（前端按 event_id 用最后
    一条载荷覆盖前一条）。
    """
    args = tool_args if isinstance(tool_args, dict) else {}
    payload = _parse_payload(tool_result) or {}
    kind = _tool_kind(tool_name)
    ok = payload.get("ok")
    error = str(payload.get("error") or "").strip()
    exit_code = payload.get("exit_code")
    command = str(
        payload.get("command")
        or args.get("command")
        or payload.get("code")
        or args.get("code")
        or ""
    )
    code = str(payload.get("code") or args.get("code") or "")
    cwd = str(payload.get("working_dir") or payload.get("cwd") or args.get("working_dir") or "")
    shell = str(payload.get("shell") or args.get("shell") or "")

    # 后台任务「启动成功」：任何工具（不只终端类）返回 background+task_id 都走后台渲染
    # （任务 ID + 输出预览 + 停止按钮）。若按工具名过滤，视频拆解/批量渲染这类长任务的
    # 启动卡片会丢掉 task_id —— 用户既看不到进度，也无法在卡片上停止任务。
    if payload.get("background") and str(payload.get("status") or "") == "running":
        return _display_fields(
            tool_kind="terminal",
            background=True,
            task_id=str(payload.get("task_id") or ""),
            command=_truncate_text(_redact_command(command), _COMMAND_PREVIEW_MAX_CHARS),
            cwd=_truncate_text(cwd, 300),
            shell=_truncate_text(shell, 40),
            summary="后台任务已启动",
        )

    if kind in {"terminal", "sandbox"}:
        stdout = payload.get("stdout") or payload.get("output") or ""
        stderr = payload.get("stderr") or ""
        preview, output_lines, truncated = _tail_output(
            stdout,
            stderr,
            stdout_truncated=bool(payload.get("stdout_truncated")),
            stderr_truncated=bool(payload.get("stderr_truncated")),
        )
        if kind == "terminal":
            if payload.get("timed_out"):
                summary = "命令执行超时"
            elif ok is False or exit_code not in (None, 0):
                detail = error or (f"退出码 {exit_code}" if exit_code is not None else "")
                summary = f"命令执行失败：{detail}" if detail else "命令执行失败"
            else:
                summary = "命令执行完成"
        else:
            if ok is False or exit_code not in (None, 0):
                detail = error or (f"退出码 {exit_code}" if exit_code is not None else "")
                summary = f"代码执行失败：{detail}" if detail else "代码执行失败"
            else:
                summary = "代码执行完成"
        return _display_fields(
            tool_kind=kind,
            command=_truncate_text(_redact_command(command), _COMMAND_PREVIEW_MAX_CHARS),
            cwd=_truncate_text(cwd, 300),
            shell=_truncate_text(shell, 40),
            exit_code=exit_code if isinstance(exit_code, int) else None,
            output_preview=preview,
            output_lines=output_lines,
            output_truncated=True if truncated else None,
            summary=_truncate_text(summary, _SUMMARY_MAX_CHARS),
        )

    if kind == "screen":
        # 屏幕类工具的返回是 MCP content 文本（含光标位置、屏幕尺寸、缩放比例）。
        # 用户只想知道「看了没、看到多大一块」，不必把坐标念给他听。
        # 注意：尺寸直接在**原始结果文本**上匹配，不依赖 JSON 解析成功——
        # MCP 结果可能是被截断的 SSE 包装串，解析会失败，但尺寸文本仍在
        # （2026-11-15 实测：解析出空 payload 时摘要恒为「看了一眼屏幕」）。
        raw_text = f"{tool_result or ''}\n{payload.get('text') or ''}"
        size = next((m for m in (_p.search(raw_text) for _p in _SCREEN_SIZE_PATTERNS) if m), None)
        if size:
            summary = f"截了一张 {size.group(1)}×{size.group(2)} 的屏幕"
        elif ok is False and error:
            summary = f"截屏失败：{error}"
        else:
            summary = "看了一眼屏幕"
        return _display_fields(tool_kind=kind, summary=_truncate_text(summary, _SUMMARY_MAX_CHARS))

    if kind == "search":
        results = payload.get("results") or payload.get("items") or payload.get("data")
        summary = ""
        if isinstance(results, list) and results:
            summary = f"找到 {len(results)} 条结果"
        elif ok is False and error:
            summary = f"检索失败：{error}"
        elif ok is True:
            summary = "检索完成"
        return _display_fields(tool_kind=kind, summary=_truncate_text(summary, _SUMMARY_MAX_CHARS))

    if kind == "file":
        summary = ""
        if ok is False and error:
            summary = f"操作失败：{error}"
        elif ok is True:
            # 文件类工具通常自带可读结果（如「已写入 weather.txt」），优先用它；
            # 没有时才回退到泛化的「操作完成」，让叙述有具体内容。
            detail = _first_meaningful_line(
                payload.get("summary") or payload.get("message") or payload.get("text")
            )
            summary = detail or "操作完成"
        return _display_fields(tool_kind=kind, summary=_truncate_text(summary, _SUMMARY_MAX_CHARS))

    if ok is False and error:
        summary = f"失败：{error}"
    else:
        summary = ""
        for key in ("summary", "message", "text", "output", "result", "content", "answer"):
            summary = _first_meaningful_line(payload.get(key))
            if summary:
                break
        # 天气/列表型工具通常返回 {"forecasts": [...], "data": [...]}，
        # 没有 summary/message；至少给一句「返回 N 条结果」，别让叙述卡在空摘要。
        if not summary:
            for key in ("forecasts", "data", "items", "list"):
                value = payload.get(key)
                if isinstance(value, list) and value:
                    summary = f"返回 {len(value)} 条结果"
                    break
    return _display_fields(tool_kind=kind, summary=_truncate_text(summary, _SUMMARY_MAX_CHARS))


def normalize_plan_steps(todos: Any) -> list[dict[str, Any]]:
    """待办列表 → 用户进度步骤（[] 表示无有效步骤）。

    取消项保留为 cancelled 态：用户停止后需要看到「哪些没做」；此前直接丢弃
    会让卡片只剩已完成项，看起来像全部做完（2026-11-23 用户截图反馈）。
    """
    steps: list[dict[str, Any]] = []
    if not isinstance(todos, list):
        return steps
    for item in todos:
        if isinstance(item, dict):
            text = str(
                item.get("title") or item.get("content") or item.get("description") or ""
            ).strip()
            canonical_status = normalize_todo_status(item.get("status"))
            status = _TODO_STATUS_MAP[canonical_status]
        else:
            text = str(item or "").strip()
            status = ProgressStatus.PENDING.value
        if text:
            steps.append({"text": text, "status": status})
    return steps


def _truncate_narration_text(value: Any, limit: int = 120) -> str:
    """思考/记忆叙述只保留一句可读文本：去 Markdown 代码块、折叠空白、截断。"""
    text = str(value or "")
    if not text:
        return ""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`[^`]*`", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[: max(int(limit), 1)].strip()


def extract_memory_items(memory_text: Any, *, limit: int = 2, item_limit: int = 80) -> list[str]:
    """把注入用的 user_memory 文本拆成 1~2 条可展示的记忆摘要。

    用户面只展示「我记得你...」的具体内容，不展示整段系统注入文本；
    截图/日志里也不能出现身份证/手机号等原文，统一走 ``redacted_preview``。
    """
    text = str(memory_text or "").strip()
    if not text:
        return []
    try:
        from internal.service.memory.sensitivity import redacted_preview
    except Exception:
        def redacted_preview(value: str, limit: int = 80) -> str:
            return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]

    items: list[str] = []
    # 摘要块可能是多行，也可能是用「。」「；」拼成的一段；两种都拆。
    # **保持注入文本的原始顺序**：调用方已按相关性排序，不能因为某条带
    # bullet 就把它提前（历史缺陷：低相关 bullet 会挤掉真正命中的偏好）。
    skip_goal_section = False
    chunks = re.split(r"[\n\r。；;]+", text)
    for raw in chunks:
        line = str(raw or "").strip()
        if not line:
            continue
        # 「## 用户长期目标」是目标上下文，不是用户记忆；它仍会注入模型，
        # 但不应出现在「我记得你…」的过程叙述里（2026-10-24 实测：周报查询
        # 会把「小红书 1 万粉」当成第二条记忆展示）。
        if line.startswith("##"):
            skip_goal_section = "用户长期目标" in line
            continue
        if skip_goal_section:
            continue
        line = line.lstrip("-•* \t").strip()
        if len(line) < 6:
            continue
        # 摘要常见的标题/占位行不是「用户偏好」，不要拿它们冒充记忆。
        if line.startswith(("【", "==", "#", "更新时间", "更新：", "用户记忆摘要")):
            continue
        if line.startswith("暂无"):
            continue
        # Digest 的「近期事件」占位符是**系统给模型的操作提示**，不是用户偏好；
        # 实测它被当成「我记得...」展示给全新账号，必须过滤。
        if "近期活动按时间记录" in line or "需要回顾时直接问" in line:
            continue
        # Digest 末尾的机密记忆提示同样是系统说明，不是用户记忆。
        # 实测该行经前端模板拼装后可能丢掉行首 `>`，只按前缀过滤会让全新账号
        # 显示「我记得你之前提到过：机密记忆（身份证/手机号/银行卡…）」——
        # 既像隐私泄漏又像幻觉，因此按内容无条件过滤。
        if "机密记忆" in line or "不进入摘要" in line:
            continue
        preview = redacted_preview(line, item_limit).strip()
        if not preview or preview in items:
            continue
        items.append(preview)
        if len(items) >= limit:
            break
    return items


def build_narration_cue(
    reasoning_parts: Optional[list[str]],
    text_parts: Optional[list[str]],
    *,
    limit: int = 160,
) -> str:
    """从模型前言/推理摘要里提取一句可展示的「思考线索」。

    优先级：模型对用户说的前言（通常就是「让我先查一下…」）> 推理摘要。
    推理摘要只在含中文时使用（避免把英文 CoT 原样甩给用户）；JSON/代码块直接跳过。

    **承诺型反问必须剔除**（2026-12-04 实测缺陷）：模型常说「问题后半段被截断了，
    我先跟你确认具体要查什么」然后**继续调用工具并直接给出答案**——它并没有真的
    停下来问用户。这句话被当作过程叙述展示后，用户会以为界面在等他确认，而实际
    任务已经跑完，过程与结论自相矛盾。这里只保留「我要做什么」的执行型线索。
    """
    for parts, require_cjk in ((text_parts, False), (reasoning_parts, True)):
        if not parts:
            continue
        raw = _truncate_narration_text("".join(str(part or "") for part in parts), 500)
        if not raw:
            continue
        if raw.lstrip().startswith(("{", "[")):
            continue
        if require_cjk and not _CJK_RE.search(raw):
            continue
        sentences = [item.strip() for item in re.split(r"(?<=[。！？!?])\s*", raw) if item.strip()]
        # 从后往前挑：跳过「反问我方是否继续」的句子，取最近一句真正的执行线索。
        picked: list[str] = []
        for sentence in reversed(sentences):
            if _CUE_ASK_PROMISE_RE.search(sentence):
                continue
            picked.insert(0, sentence)
            if len(picked) >= 2:
                break
        cue = " ".join(picked).strip() or ""
        if not cue:
            # 整段都是反问承诺句：宁可不出过程叙述，也不给用户错误预期。
            continue
        cue = _truncate_narration_text(cue, limit)
        if cue:
            return cue
    return ""


def _derive_narration(
    *,
    stage: str,
    status: str,
    tool_label: str = "",
    summary: str = "",
    steps: Optional[list[dict[str, Any]]] = None,
    memory_items: Optional[list[str]] = None,
    agents: Optional[list[dict[str, Any]]] = None,
    agent_name: str = "",
    text: str = "",
    user_action: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """按阶段派生一条**结构化**叙述（前端负责按语言模板口语化）。

    为什么结构化而不是后端直接拼中文：用户面有 zh-CN / en-US 两套文案，
    后端拼死中文会让英文界面出现中文；这里只给事实字段，前端用 i18n 组织
    「我想了一下 / 我记得你 / 我用了...」。
    """
    stage_value = str(stage or "")
    status_value = str(status or "")
    if stage_value == ProgressStage.THOUGHT.value:
        return {
            "kind": "thought",
            "status": status_value,
            "text": _truncate_narration_text(text, 160),
        }
    if stage_value == ProgressStage.MEMORY.value:
        items = [str(item).strip() for item in (memory_items or []) if str(item).strip()]
        if not items:
            return None
        return {"kind": "memory", "status": status_value, "memory_items": items[:2]}
    if stage_value == ProgressStage.PLAN.value:
        step_texts = [
            _truncate_narration_text(step.get("text"), 80)
            for step in (steps or [])
            if isinstance(step, dict) and _truncate_narration_text(step.get("text"), 80)
        ]
        if not step_texts:
            return None
        return {"kind": "plan", "status": status_value, "steps": step_texts[:6]}
    if stage_value == ProgressStage.DISPATCH.value:
        names = [
            str(agent.get("name") or "").strip()
            for agent in (agents or [])
            if isinstance(agent, dict) and str(agent.get("name") or "").strip()
        ]
        return {
            "kind": "dispatch",
            "status": status_value,
            "agent_count": len(agents or []),
            "agent_names": names[:6],
        }
    if stage_value == ProgressStage.AGENT.value:
        if not agent_name:
            return None
        return {"kind": "agent", "status": status_value, "agent_name": agent_name}
    if stage_value in {ProgressStage.TOOL.value, ProgressStage.SUBAGENT.value}:
        if isinstance(user_action, dict):
            action_type = str(user_action.get("type") or "").strip()
            if action_type == "clarify":
                return {
                    "kind": "ask",
                    "status": status_value,
                    "ask_kind": "clarify",
                    "question": _truncate_narration_text(user_action.get("question"), 160),
                    "options": [
                        _truncate_narration_text(item, 60)
                        for item in (user_action.get("options") or [])
                        if str(item or "").strip()
                    ][:4],
                }
            if action_type == "platform_login":
                return {
                    "kind": "ask",
                    "status": status_value,
                    "ask_kind": "action",
                }
        return {
            "kind": "tool",
            "status": status_value,
            "tool_label": tool_label or "",
            "summary": _truncate_narration_text(summary, 120),
        }
    return None


def build_progress_thought(
    *,
    task_id: UUID,
    stage: ProgressStage | str,
    status: ProgressStatus | str,
    event_id: Optional[UUID] = None,
    tool_name: str = "",
    tool: Any = None,
    tool_label: str = "",
    agent_id: str = "",
    agent_name: str = "",
    steps: Optional[list[dict[str, Any]]] = None,
    agents: Optional[list[dict[str, Any]]] = None,
    memory_items: Optional[list[str]] = None,
    narration: Optional[dict[str, Any]] = None,
    reason: str = "",
    text: str = "",
    duration_ms: int = 0,
    user_action: Optional[dict[str, Any]] = None,
    workbench: Optional[dict[str, Any]] = None,
    disk_card: Optional[dict[str, Any]] = None,
    summary: str = "",
    detail: str = "",
    tool_kind: str = "",
    command: str = "",
    cwd: str = "",
    shell: str = "",
    exit_code: Optional[int] = None,
    output_preview: str = "",
    output_lines: int = 0,
    output_truncated: bool = False,
    parallel_group: str = "",
    parallel_index: int = 0,
    parallel_total: int = 0,
    partial: bool = False,
    background: bool = False,
    background_task_id: str = "",
) -> AgentThought:
    """构造 ``agent_progress`` 事件（用户面进度的唯一构造入口）。

    ``user_action``：工具声明「需要用户当场做一个动作」（如平台登录扫码、授权目录）。
    载荷里带上后，前端把它渲染成**对话内可点击的卡片**，而不是让用户自己去找入口——
    这是「入口放在用户注意力所在处」的统一机制（见 docs/prd/modules/01-agent-tool-pool.md）。

    ``workbench``：工具声明「本次产物有一个可视化作业面」（如出片草稿）。
    载荷里带上后，前端打开**右侧工作台**对应作业面（长时/大面积作业的展示位，
    与 user_action 同一条「工具声明 → 前端渲染」机制）。

    ``disk_card``：工具声明「本次磁盘作业的可视化面板」（清理 / 软件搬家 / 磁盘整理）。
    载荷里带上后，前端渲染成**带现状数据与可选动作的卡片**（分类体积、候选程序、
    碎片率 + 「清理选中项 / 搬到 D: / 开始优化」按钮），用户一眼看清现状再决定怎么操作。
    """
    thought_id = event_id or uuid.uuid4()
    progress: dict[str, Any] = {
        "stage": str(getattr(stage, "value", stage)),
        "status": str(getattr(status, "value", status)),
        # 稳定分组键：running 与终态共享同一 event_id，前端据此合并为一行/一张卡片。
        # 载荷内自带该键（而非只依赖事件 id），使**落库后刷新**也能合并
        # （DB 行 id 与事件 id 不同，历史回放只能靠载荷内字段归组）。
        "event_id": str(thought_id),
    }
    label = str(tool_label or "").strip() or (
        resolve_tool_label(tool_name, tool) if tool_name else ""
    )
    if label:
        progress["tool_label"] = label
    if agent_id:
        progress["agent_id"] = str(agent_id)
    if agent_name:
        progress["agent_name"] = str(agent_name)
    if steps:
        progress["steps"] = steps
    if agents:
        progress["agents"] = agents
    if reason:
        progress["reason"] = str(reason)
    if text:
        progress["text"] = str(text)
    if duration_ms:
        progress["duration_ms"] = int(duration_ms)
    if summary:
        progress["summary"] = str(summary)
    if detail:
        progress["detail"] = str(detail)
    if tool_kind:
        progress["tool_kind"] = str(tool_kind)
    if command:
        progress["command"] = str(command)
    if cwd:
        progress["cwd"] = str(cwd)
    if shell:
        progress["shell"] = str(shell)
    if exit_code is not None:
        progress["exit_code"] = int(exit_code)
    if output_preview:
        progress["output_preview"] = str(output_preview)
    if output_lines > 0:
        progress["output_lines"] = int(output_lines)
    if output_truncated:
        progress["output_truncated"] = True
    # 同一批工具（同一个 AI 消息里的多个 tool_calls）：串行执行也标出「同批 i/N」，
    # 让用户知道后面还有几步；真正并行执行由后续异步调度器复用同一字段。
    if parallel_group and parallel_total > 1:
        progress["parallel_group"] = str(parallel_group)
        progress["parallel_index"] = int(parallel_index)
        progress["parallel_total"] = int(parallel_total)
    # 增量帧（长命令 stdout/stderr 的中间态）：只走实时通道，不落库（见
    # conversation_service.save_agent_thoughts 的 partial 跳过）；前端按 event_id 合并。
    if partial:
        progress["partial"] = True
    # 后台任务：卡片据此显示「后台任务」徽标与停止按钮，task_id 供查询/终止
    if background:
        progress["background"] = True
    if background_task_id:
        progress["task_id"] = str(background_task_id)
    if isinstance(user_action, dict) and str(user_action.get("type") or "").strip():
        progress["user_action"] = user_action
    if isinstance(workbench, dict) and str(workbench.get("type") or "").strip():
        progress["workbench"] = workbench
    if isinstance(disk_card, dict) and str(disk_card.get("kind") or "").strip():
        progress["disk_card"] = disk_card

    # 用户面「活人感」叙述：思考/记忆/计划/执行/汇报 的结构化叙述。
    # 前端按 zh/en 文案模板组织成第一人称口语，不把 JSON/工具参数直接甩给用户。
    stage_value = str(getattr(stage, "value", stage))
    status_value = str(getattr(status, "value", status))
    narration_payload = narration if isinstance(narration, dict) and narration else _derive_narration(
        stage=stage_value,
        status=status_value,
        tool_label=label,
        summary=summary,
        steps=steps,
        memory_items=memory_items,
        agents=agents,
        agent_name=agent_name,
        text=text,
        user_action=user_action,
    )
    if narration_payload:
        # 叙述是模型生成的用户可见短句：统一去掉模型/供应商品牌，保持黑盒。
        # 不处理工具 summary（终端命令摘要等是用户自己的输入，不能改写）。
        from internal.core.backend_privacy import sanitize_narration

        progress["narration"] = sanitize_narration(narration_payload, tool_name=tool_name)

    progress = apply_work_log_contract(
        progress,
        turn_id=str(task_id) if task_id else "",
        row_id=str(thought_id),
    )

    return AgentThought(
        id=thought_id,
        task_id=task_id,
        event=QueueEvent.AGENT_PROGRESS,
        tool=tool_name,
        tool_input={PROGRESS_FIELD: progress},
        latency=0,
    )


def build_plan_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    status: ProgressStatus | str = ProgressStatus.SUCCESS,
    steps: Optional[list[dict[str, Any]]] = None,
) -> AgentThought:
    """任务拆解（步骤清单）进度。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.PLAN,
        status=status,
        steps=steps,
    )


def resolve_plan_event_id(task_id: UUID) -> UUID:
    """任务拆解卡的事件 id（同一 task 的所有 plan 更新共享它）。

    路由计划快照、todo 工具结果镜像、收尾快照三处共用：若各用独立 id，前端会把
    每次更新渲染成一张新卡；共享后始终一张、内容原地替换（合并语义见
    ``ui/src/views/shared/chat-progress.ts`` 的 event_id 归组）。
    """
    return uuid.uuid5(uuid.NAMESPACE_URL, f"plan:{task_id}")


def parse_todo_tool_result(result: Any) -> list[dict[str, Any]]:
    """todo 工具结果 → 待办项列表（单一解析权威，两条执行路径共用）。

    结果形如 ``{"ok": true, "todos": [{id, content, status}], "summary": {...}}``
    （JSON 字符串或 dict）。为什么按**结果**而不是调用参数镜像：merge 语义下参数
    只含增量项，按参数渲染会丢失清单里的其它项，结果才是合并后的权威全量。
    解析失败 / ``ok=false`` / 无 todos 时返回 []。
    """
    payload = result
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return []
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            return []
    if not isinstance(payload, dict):
        return []
    if payload.get("ok") is False:
        return []
    todos = payload.get("todos")
    if not isinstance(todos, list):
        return []
    return [item for item in todos if isinstance(item, dict)]


def build_plan_progress_from_todo_result(
    *,
    task_id: UUID,
    result: Any,
) -> Optional[AgentThought]:
    """todo 工具结果 → 任务拆解卡进度（与路由快照共享同一 event_id，原地更新）。

    返回 None 表示无有效待办（解析失败 / 全为取消项）——调用方**不得**发布空事件：
    空载荷会清空共享同一 event_id 的已有卡片。
    """
    steps = normalize_plan_steps(parse_todo_tool_result(result))
    if not steps:
        return None
    return build_plan_progress_thought(
        task_id=task_id,
        event_id=resolve_plan_event_id(task_id),
        status=ProgressStatus.SUCCESS,
        steps=steps,
    )


def finalize_todo_items(todos: Any) -> list[dict[str, Any]]:
    """收尾快照：error / cancelled 保留，其余待办一律标记为已完成。

    与深度路径既有「待办事项最终快照」同一语义（两条路径共用，避免各写一套）：
    任务正常收尾即计划完成；模型普遍只写一次清单、不逐项回写状态，若不收尾，
    卡片会永远停在「待执行」（2026-10-12 缺陷）。
    """
    if not isinstance(todos, list):
        return []
    finalized: list[dict[str, Any]] = []
    for item in todos:
        if not isinstance(item, dict):
            continue
        canonical_status = normalize_todo_status(item.get("status"))
        status = canonical_status if canonical_status in {"error", "cancelled"} else "completed"
        finalized.append({**item, "status": status})
    return finalized


def build_plan_final_snapshot(*, task_id: UUID, todos: Any) -> Optional[AgentThought]:
    """任务收尾 → 任务拆解卡最终快照（与 todo 结果镜像共享同一 event_id，原地更新）。

    返回 None 表示无有效待办，调用方不发布事件（空载荷会清空已有卡片）。
    """
    steps = normalize_plan_steps(finalize_todo_items(todos))
    if not steps:
        return None
    return build_plan_progress_thought(
        task_id=task_id,
        event_id=resolve_plan_event_id(task_id),
        status=ProgressStatus.SUCCESS,
        steps=steps,
    )


def cancel_todo_items(todos: Any) -> list[dict[str, Any]]:
    """用户停止时的待办收尾：已完成/失败/已取消保留原状态，其余（排队中/执行中）→ 已取消。

    与 ``finalize_todo_items`` 的区别：正常收尾把未完成条目当「已完成」（模型普遍
    不回写状态），但**用户主动停止**时把未做的标成「已完成」是错的——用户会以为
    那些步骤真的做完了。停止场景必须显式标「已取消」。
    """
    if not isinstance(todos, list):
        return []
    finalized: list[dict[str, Any]] = []
    for item in todos:
        if not isinstance(item, dict):
            continue
        status = normalize_todo_status(item.get("status"))
        if status in {"completed", "error", "cancelled"}:
            next_status = status
        else:
            next_status = "cancelled"
        finalized.append({**item, "status": next_status})
    return finalized


def build_plan_stopped_snapshot(*, task_id: UUID, todos: Any) -> Optional[AgentThought]:
    """用户停止 → 任务拆解卡收口快照：未完成条目标记「已取消」。

    历史缺陷（2026-11-23 用户截图）：点终止后主会话已停，但任务清单卡仍停在
    「等待中」，看起来像还在工作。停止路径此前只停执行、不发布收口快照。
    """
    steps = normalize_plan_steps(cancel_todo_items(todos))
    if not steps:
        return None
    return build_plan_progress_thought(
        task_id=task_id,
        event_id=resolve_plan_event_id(task_id),
        status=ProgressStatus.SUCCESS,
        steps=steps,
    )


def build_dispatch_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    agents: list[dict[str, Any]],
) -> AgentThought:
    """多智能体派发进度（agents 为 roster：``[{"id": ..., "name": ...}]``）。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.DISPATCH,
        status=ProgressStatus.SUCCESS,
        agents=agents,
    )


def build_agent_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    agent_id: str,
    agent_name: str = "",
    status: ProgressStatus | str = ProgressStatus.RUNNING,
    text: str = "",
) -> AgentThought:
    """单个智能体的生命周期进度（卡片状态）。"""
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.AGENT,
        status=status,
        agent_id=agent_id,
        agent_name=agent_name,
        text=text,
    )


def resolve_thought_event_id(task_id: UUID, *, iteration: int = 0) -> UUID:
    """叙述事件 id：按「任务 + 迭代」唯一。

    为什么带 iteration（2026-11-25 用户反馈「汇报被覆盖、缺少进度感」）：
    旧实现整轮共用 task_id 一个 id，同一轮里的每次 LLM 迭代（想一下→汇报一句→
    再干活）都会原地覆盖同一条，用户只看得到最后一句——「干一段、汇报一句、
    再干一段」的历史全丢。现在：
    - 同一迭代内 partial(running) → success / 异步摘要补全：同 id 原地更新；
    - 跨迭代：不同 id，各占一条（时间线保留完整工作记录）。
    """
    return uuid.uuid5(uuid.NAMESPACE_URL, f"thought:{task_id}:{int(iteration)}")


def build_thought_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    status: ProgressStatus | str = ProgressStatus.RUNNING,
    text: str = "",
    partial: bool = False,
    tool_label: str = "",
    revision: int = 0,
    source: str = "",
) -> AgentThought:
    """本轮思考/汇报叙述（第一人称口语由前端模板组织）。

    ``partial=True`` 用于「我正在想…」的瞬时帧：只服务实时 SSE，不落库；
    流结束后的 success 帧带模型前言/推理摘要，会落库供刷新后回放。
    ``tool_label``：没有模型前言/推理时，用首个待执行工具生成
    「我准备用…」模板句（0 额外调用）。``revision``：异步摘要的单调版本号，
    前端只接受更高版本，避免先发后至的旧摘要覆盖新摘要。
    """
    status_value = str(getattr(status, "value", status))
    narration = {
        "kind": "thought",
        "status": status_value,
        "text": _truncate_narration_text(text, 160),
    }
    if tool_label:
        narration["tool_label"] = str(tool_label)
    if revision:
        narration["revision"] = int(revision)
    if source:
        narration["source"] = str(source)
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id or resolve_thought_event_id(task_id),
        stage=ProgressStage.THOUGHT,
        status=status,
        text=_truncate_narration_text(text, 160),
        narration=narration,
        partial=partial,
    )


def build_memory_progress_thought(
    *,
    task_id: UUID,
    event_id: Optional[UUID] = None,
    status: ProgressStatus | str = ProgressStatus.SUCCESS,
    memory_text: str = "",
    long_term_memory: str = "",
) -> Optional[AgentThought]:
    """记忆召回进度 + 具体「我记得你…」条目；**没有可展示内容时返回 None**。

    ``memory_text`` 是注入模型的 user_memory 原文；这里只抽取 1~2 条可读摘要
    （已脱敏/截断）供前端展示，绝不把整段系统注入文本或 PII 原文带到用户面。

    2026-11-15（NILL 实测缺陷）：此前「没有条目也发一条空白 success 帧」，
    召回判定门判 `none`（问「现在几点了」）时前端仍渲染「已回忆相关信息」，
    用户看到的是「它说回忆了，答的却牛头不对马嘴」。**无内容即无事件**：
    判据收敛在本函数内，所有调用方（function_call_agent / react_agent /
    direct_answer_executor）无需各自判断。
    """
    items = extract_memory_items(memory_text)
    if not items and long_term_memory:
        items = extract_memory_items(long_term_memory, limit=1)
    if not items:
        return None
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.MEMORY,
        status=status,
        memory_items=items,
    )


def build_tool_progress_thought(
    *,
    task_id: UUID,
    event_id: UUID,
    tool_name: str,
    tool: Any = None,
    status: ProgressStatus | str,
    reason: str = "",
    duration_ms: int = 0,
    user_action: Optional[dict[str, Any]] = None,
    workbench: Optional[dict[str, Any]] = None,
    disk_card: Optional[dict[str, Any]] = None,
    display: Optional[dict[str, Any]] = None,
    parallel_group: str = "",
    parallel_index: int = 0,
    parallel_total: int = 0,
    partial: bool = False,
    background: bool = False,
    background_task_id: str = "",
) -> AgentThought:
    """单步工具执行进度（running/success/error，同一 event_id 原地更新）。

    ``display``：``build_tool_call_display_payload`` / ``build_tool_display_payload``
    产出的可视化字段（命令、目录、退出码、输出预览、摘要），由本函数平铺进载荷。
    ``partial``：增量帧（长命令 stdout/stderr 中间态），前端实时合并、后端不落库。
    """
    display = display or {}
    return build_progress_thought(
        task_id=task_id,
        event_id=event_id,
        stage=ProgressStage.TOOL,
        status=status,
        tool_name=tool_name,
        tool=tool,
        reason=reason,
        duration_ms=duration_ms,
        user_action=user_action,
        workbench=workbench,
        disk_card=disk_card,
        summary=str(display.get("summary") or ""),
        detail=str(display.get("detail") or ""),
        tool_kind=str(display.get("tool_kind") or ""),
        command=str(display.get("command") or ""),
        cwd=str(display.get("cwd") or ""),
        shell=str(display.get("shell") or ""),
        exit_code=display.get("exit_code") if isinstance(display.get("exit_code"), int) else None,
        output_preview=str(display.get("output_preview") or ""),
        output_lines=int(display.get("output_lines") or 0),
        output_truncated=bool(display.get("output_truncated")),
        parallel_group=parallel_group,
        parallel_index=parallel_index,
        parallel_total=parallel_total,
        partial=partial,
        background=bool(display.get("background")),
        background_task_id=str(display.get("task_id") or ""),
    )


def build_deep_step_progress_thought(
    *,
    task_id: UUID,
    step_id: UUID,
    step_type: str,
    status: str,
    tool: str = "",
    tool_obj: Any = None,
    tool_input: Optional[dict[str, Any]] = None,
) -> Optional[AgentThought]:
    """深度思考时间线步骤 → 用户进度镜像。

    返回 None 表示该步骤不进入用户面（路由决策/反思归档/产物收集等内部步骤）。
    """
    step_type_value = str(step_type or "")
    status_value = _DEEP_STEP_STATUS_MAP.get(str(status or ""), ProgressStatus.RUNNING.value)
    tool_name = str(tool or "")
    todos = (tool_input or {}).get("todos") if isinstance(tool_input, dict) else None

    # 任务拆解（todo 工具调用与最终快照都归入 plan 检查清单；共享同一 event_id 原地更新）
    if tool_name == "todo" or step_type_value == "plan":
        # todo 的 start 步骤只带调用参数（merge 语义下是增量项），不作卡片数据源：
        # 成功步骤才携带结果全量（见 DeepTimelineMiddleware.wrap_tool_call）
        if tool_name == "todo" and str(status or "") == "start":
            return None
        steps = normalize_plan_steps(todos)
        if not steps:
            # 空步骤不发布：plan 卡共享稳定 event_id，空载荷会把已有卡片清空
            # （如深度路由决策步骤、todo 调用被拒或结果解析失败）
            return None
        return build_plan_progress_thought(
            task_id=task_id,
            event_id=resolve_plan_event_id(task_id),
            status=status_value,
            steps=steps,
        )

    # 与用户任务无关的内部步骤：路由决策、反思归档、产物收集
    if tool_name == "state_backend" or step_type_value in {"reflection", "artifact"}:
        return None

    stage = (
        ProgressStage.SUBAGENT if step_type_value == "subagent" else ProgressStage.TOOL
    )
    return build_progress_thought(
        task_id=task_id,
        event_id=step_id,
        stage=stage,
        status=status_value,
        tool_name=tool_name,
        tool=tool_obj,
    )


def stamp_agent_progress(
    thought: AgentThought,
    *,
    agent_id: str,
    agent_name: str = "",
) -> AgentThought:
    """给子智能体的进度事件打上归属（多智能体卡片实时明细）。"""
    if str(getattr(thought.event, "value", thought.event) or "") != QueueEvent.AGENT_PROGRESS.value:
        return thought
    payload = dict(thought.tool_input or {})
    progress = dict(payload.get(PROGRESS_FIELD) or {})
    progress["agent_id"] = str(agent_id)
    if agent_name:
        progress["agent_name"] = str(agent_name)
    payload[PROGRESS_FIELD] = progress
    return thought.model_copy(update={"tool_input": payload})


def is_progress_thought(thought: AgentThought) -> bool:
    """判断事件是否为用户进度事件。"""
    return str(getattr(thought.event, "value", thought.event) or "") == QueueEvent.AGENT_PROGRESS.value


# 用户可交互事件（非技术细节）：多智能体路径过滤子代理原始事件时必须放行，
# 否则审批卡片/记忆确认在子代理内被静默丢弃（历史缺陷：沙箱工具触发审批时
# 卡片不弹，用户只看到「确认机制不可用，已阻止执行」）。
_USER_INTERACTIVE_EVENTS: frozenset[str] = frozenset({
    QueueEvent.TOOL_CONFIRMATION_REQUIRED.value,
    QueueEvent.MEMORY_CONFIRMATION_REQUIRED.value,
})


def is_user_interactive_thought(thought: AgentThought) -> bool:
    """判断事件是否需要到达用户界面（审批/记忆确认等交互卡片）。"""
    event = str(getattr(thought.event, "value", thought.event) or "")
    return event in _USER_INTERACTIVE_EVENTS
