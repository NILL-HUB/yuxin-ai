"""工具批内调度判定（唯一权威）。

模型一轮可能返回多个 ``tool_calls``。哪些能并行、哪些必须串行，不能散落在
``FunctionCallAgent`` 的 if 里，也不能简单套 ZCode 的“concurrentSafe=false → 全局串行”
（那会把独立写操作也串起来，削弱工具池价值）。

本模块只做判定，不执行：

- 读操作：与任何调用都可并行；
- 写操作：只有 **同一资源键** 的写操作互相冲突（同文件/同 entry/同 kb/同设备/同浏览器…）；
- 未知写操作：统一落到 ``unknown:write``（彼此串行，但不阻塞读与已识别资源）；
- 明确不能并行的工具（审批/状态/终端/媒体生成/技能/子代理…）返回 ``serial_reason``，
  由调用方整批回退现有串行主循环。

判定优先级：工具 metadata / MCP annotations > 内置家族映射。新增工具优先补家族映射，
不要在调用点写特判。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Iterable

DEFAULT_MAX_PARALLEL = 4

# 纯 Agent 状态工具：不占外部资源锁（否则 wait_subagent 会与子代理写操作互相等待）
_STATE_ONLY_TOOL_NAMES = frozenset(
    {
        "request_clarification",
        "request_more_tools",
        "todo",
        "remember_approval",
        "spawn_subagent",
        "send_to_subagent",
        "wait_subagent",
        "list_subagents",
        "os_workspace_scope",
    }
)

# 命中任一 token 视为只读（按 snake_case 边界匹配，避免 create/update 误命中）
_READ_ONLY_TOKEN_RE = re.compile(
    r"(?:^|_)(search|lookup|list|read|get|recall|probe|inspect|status|weather|"
    r"translate|transcribe|analy\w*|summary|info|rate|works)(?:_|$)",
    re.IGNORECASE,
)

# 分支/家族明确的只读 provider（搜索、检索、天气、汇率、时间等）
_READ_ONLY_PROVIDERS = frozenset(
    {
        "providers.arxiv",
        "providers.duckduckgo",
        "providers.exchangerate",
        "providers.gaode",
        "providers.github",
        "providers.google",
        "providers.ipinfo",
        "providers.media_fetch_tools",
        "providers.newsapi",
        "providers.openweathermap",
        "providers.serpapi",
        "providers.tavily",
        "providers.time",
        "providers.web_tools",
        "providers.wikipedia",
        "providers.wolframalpha",
        "providers.x_search",
    }
)

# 必须整批回退串行（审批/状态/设备/媒体/技能/子代理）；仍然计算 scope 供跨 Agent 锁使用
_SERIAL_MODULE_HINTS = (
    "providers.host_os",
    "providers.browser_automation",
    "providers.computer_control",
    "providers.code_execution_tool",
    "providers.file_center",
    "providers.subagent_tools",
    "providers.todo_tool",
    "providers.approval_tools",
    "providers.vision_tools",
    "providers.audio_tools",
    "providers.video_render_tools",
    "providers.video_edit_tools",
    "providers.talking_video_tools",
    "providers.bailian_video_tools",
    # 通用生成工具（图片/视频），取代已下线的 atlascloud_* / qwen_image_* /
    # siliconflow_kolors_* / stability_* 专用工具（方案 C，2026-12-02）
    "providers.generation",
    "providers.qrcode",
    "internal.core.skills",
    "prompt_only_loader",
    "skill_tool_factory",
)
_SERIAL_TOOL_NAMES = frozenset(
    {
        # request_clarification **必须**留在这里：并行批次路径（_run_scheduled_tools）
        # 没有「澄清即结束本轮」的特判，只有串行主循环会把 clarification_pending 写回
        # state 并 break。一旦移出集合，澄清会和其他工具并行执行且本轮不结束，模型可
        # 再调一次 → 用户一轮内看到两张澄清卡。守卫见
        # test/internal/core/agent/test_tool_scheduling.py
        "request_clarification",
        "request_more_tools",
        "todo",
        "remember_approval",
        "spawn_subagent",
        "send_to_subagent",
        "wait_subagent",
        "list_subagents",
        "browser_action",
        "computer_action",
        "execute_code",
        "host_background_job",
        "os_file_task",
        "os_snapshot",
        "os_workspace_scope",
        "render_video",
        "create_talking_video",
        "bailian_video_generate",
    }
)

_DOCUMENT_TOOLS = frozenset({"read_document", "edit_document", "export_document"})
_KNOWLEDGE_WRITE_TOOLS = frozenset({"create_knowledge_base", "upload_to_knowledge_base"})
_SCHEDULE_WRITE_TOOLS = frozenset({"create_scheduled_task", "update_scheduled_task"})
_ACCOUNT_WRITE_PREFIXES = ("account_",)
_PLATFORM_WRITE_PREFIXES = ("platform_",)
_MEDIA_TOOL_PREFIXES = (
    "image_generate",
    "video_generate",
    "video_",
    "render_video",
    "create_talking_video",
    "bailian_video_",
    "tts_speak",
    "qrcode_",
)


@dataclass(frozen=True)
class ScheduleHint:
    """单次工具调用的调度判定。"""

    tool: str
    read_only: bool
    concurrent_safe: bool
    scope_key: str
    reason: str = ""
    # 非空 = 该调用所属批次必须整批回退串行（审批/状态/设备/媒体等）
    serial_reason: str = ""


def _tool_module(tool: Any) -> str:
    try:
        return str(tool.__class__.__module__ or "")
    except Exception:
        return ""


def _metadata(tool: Any) -> dict:
    metadata = getattr(tool, "metadata", None)
    return metadata if isinstance(metadata, dict) else {}


def _source_prefix(metadata: dict) -> str:
    tool_id = str(metadata.get("tool_id") or "")
    return tool_id.split(":", 1)[0] if ":" in tool_id else ""


def _mcp_annotations(metadata: dict) -> dict:
    annotations = metadata.get("annotations")
    return annotations if isinstance(annotations, dict) else {}


def _normalize_path(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


def _pick_arg(args: dict, *keys: str) -> str:
    for key in keys:
        value = args.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return ""


def _scope_from_metadata(metadata: dict, args: dict) -> str:
    scope = str(metadata.get("side_effect_scope") or "").strip()
    if not scope:
        return ""
    key_field = str(metadata.get("side_effect_key_field") or "").strip()
    key = _pick_arg(args, key_field) if key_field else ""
    return f"{scope}:{key}" if key else scope


def _document_scope(name: str, args: dict) -> str:
    entry = _pick_arg(args, "entry_id", "document_id", "file_id")
    if entry:
        return f"entry:{entry}"
    path = _normalize_path(_pick_arg(args, "path", "output_path", "file_path"))
    if path:
        return f"file:{path}"
    return f"{name}:unknown"


def _knowledge_scope(name: str, args: dict) -> str:
    if name == "create_knowledge_base":
        return "kb:create"
    kb_id = _pick_arg(args, "knowledge_base_id", "kb_id", "dataset_id", "knowledge_base")
    return f"kb:{kb_id or 'unknown'}"


def _schedule_scope(name: str, args: dict) -> str:
    if name == "create_scheduled_task":
        return "schedule:create"
    task_id = _pick_arg(args, "task_id", "schedule_id", "id")
    return f"schedule:{task_id or 'unknown'}"


def _device_scope(name: str, args: dict) -> str:
    if name == "browser_action":
        key = _pick_arg(args, "conversation_id", "device_id", "session_id")
        return f"browser:{key or 'default'}"
    if name == "computer_action":
        key = _pick_arg(args, "device_id", "conversation_id")
        return f"device:{key or 'default'}"
    key = _pick_arg(args, "device_id", "host_id")
    return f"device:{key or 'default'}"


def _family_scope(name: str, module: str, args: dict) -> tuple[bool, str, str]:
    """返回 (是否只读, scope_key, reason)。"""
    lowered = name.lower()

    if name in _DOCUMENT_TOOLS:
        if name == "read_document" or "read_document" in lowered:
            return True, "", "document_read"
        return False, _document_scope(name, args), "document_write"
    if name in _KNOWLEDGE_WRITE_TOOLS:
        return False, _knowledge_scope(name, args), "knowledge_write"
    if name.startswith("list_knowledge_base_documents"):
        return True, "", "knowledge_read"
    if name in _SCHEDULE_WRITE_TOOLS:
        return False, _schedule_scope(name, args), "schedule_write"
    if name.startswith(_ACCOUNT_WRITE_PREFIXES):
        if _READ_ONLY_TOKEN_RE.search(lowered):
            return True, "", "account_read"
        return False, "account:self", "account_write"
    if name.startswith(_PLATFORM_WRITE_PREFIXES):
        if _READ_ONLY_TOKEN_RE.search(lowered):
            return True, "", "platform_read"
        platform = _pick_arg(args, "platform", "channel") or "default"
        return False, f"platform:{platform}", "platform_write"
    if name.startswith("ledger"):
        return False, "account:self", "ledger_write"
    if name.startswith("url_shortener"):
        return False, "service:urlshortener", "service_write"
    if name in {"purge_recycle_bin_item"}:
        return False, "account:self", "recycle_write"
    if name.startswith("list_recycle_bin_items"):
        return True, "", "recycle_read"
    if name.startswith("os_") or "providers.host_os" in module:
        return False, _device_scope(name, args), "device_write"
    if name == "browser_action" or "providers.browser_automation" in module:
        return False, _device_scope(name, args), "browser_write"
    if name == "computer_action" or "providers.computer_control" in module:
        return False, _device_scope(name, args), "device_write"
    if name.startswith(_MEDIA_TOOL_PREFIXES) or any(
        hint in module
        for hint in (
            "providers.video_render_tools",
            "providers.video_edit_tools",
            "providers.talking_video_tools",
            "providers.bailian_video_tools",
            "providers.generation",
        )
    ):
        # 媒体生成各自产出独立文件：批内已因 serial_reason 串行，跨 Agent 不再加锁，
        # 否则会误伤「多 Agent 并行出多个视频」的合法场景。
        return False, "", "media_write"

    if _READ_ONLY_TOKEN_RE.search(lowered):
        return True, "", "read_only_name"
    if any(hint in module for hint in _READ_ONLY_PROVIDERS):
        return True, "", "read_only_provider"
    return False, "unknown:write", "unknown_write"


def _serial_reason(name: str, module: str, metadata: dict) -> str:
    if name in _SERIAL_TOOL_NAMES:
        return "state_or_device_tool"
    if name.startswith(("os_", "desktop_")) or name in {
        "browser_action",
        "computer_action",
    }:
        return "device_tool"
    if name.startswith(_MEDIA_TOOL_PREFIXES):
        return "media_generation"
    if any(hint in module for hint in _SERIAL_MODULE_HINTS):
        return "serial_module"
    if _source_prefix(metadata) == "skill":
        return "skill_tool"
    return ""


def resolve_schedule_hint(tool: Any, tool_name: str, args: Any) -> ScheduleHint:
    """解析单次调用的调度判定（纯函数）。"""
    name = str(tool_name or getattr(tool, "name", "") or "").strip()
    module = _tool_module(tool)
    metadata = _metadata(tool)
    annotations = _mcp_annotations(metadata)
    call_args = args if isinstance(args, dict) else {}

    # 1) 工具显式声明优先（MCP annotations / metadata）
    read_only = bool(metadata.get("read_only") is True or metadata.get("parallel_safe") is True)
    if annotations.get("readOnlyHint") is True:
        read_only = True
    if annotations.get("destructiveHint") is True:
        read_only = False
    concurrent_safe = metadata.get("concurrent_safe") is not False

    if read_only:
        scope_key = ""
        reason = "declared_read_only"
    else:
        scope_key = _scope_from_metadata(metadata, call_args)
        if not scope_key:
            read_only, scope_key, reason = _family_scope(name, module, call_args)
        else:
            reason = "declared_scope"

    # 2) MCP/API/CLI 写操作按服务分组（同服务串行、不同服务可并行）
    if not read_only and scope_key in ("", "unknown:write"):
        source = _source_prefix(metadata)
        if source in {"mcp", "api"}:
            tool_id = str(metadata.get("tool_id") or "")
            provider = tool_id.split(":")[1] if len(tool_id.split(":")) > 1 else ""
            scope_key = f"{source}:{provider or 'unknown'}"

    serial_reason = _serial_reason(name, module, metadata)
    if name in _STATE_ONLY_TOOL_NAMES or _source_prefix(metadata) == "skill":
        # Agent 状态/技能装载不共享外部资源：不加锁，避免与子代理/工具执行互锁
        scope_key = ""
    # 未知写工具无法判断副作用边界：不参与调度（整批回退串行主循环）。
    # MCP/API/CLI 已按服务分组，属于可解释的写 scope。
    if (
        not read_only
        and scope_key == "unknown:write"
        and _source_prefix(metadata) not in {"mcp", "api"}
    ):
        serial_reason = serial_reason or "unknown_write"

    return ScheduleHint(
        tool=name,
        read_only=read_only,
        concurrent_safe=concurrent_safe,
        scope_key=scope_key,
        reason=reason,
        serial_reason=serial_reason,
    )


def batch_fallback_reason(hints: Iterable[ScheduleHint]) -> str:
    """整批是否必须回退串行（任一调用不可调度即回退）。"""
    for hint in hints:
        if hint.serial_reason:
            return hint.serial_reason
    return ""


def build_rounds(
    hints: list[ScheduleHint], *, max_parallel: int = DEFAULT_MAX_PARALLEL
) -> list[list[int]]:
    """把调用按资源冲突分轮；返回每轮的原始下标。

    规则：读与任何调用不冲突；写只与同 scope_key 的写冲突；``concurrent_safe=False``
    的调用独占一轮（显式线程不安全）。
    """
    limit = max(1, int(max_parallel))
    rounds: list[list[int]] = []
    exclusive_round: set[int] = set()
    for index, hint in enumerate(hints):
        if not hint.concurrent_safe:
            rounds.append([index])
            exclusive_round.add(len(rounds) - 1)
            continue
        placed = False
        for round_index, bucket in enumerate(rounds):
            if round_index in exclusive_round or len(bucket) >= limit:
                continue
            if any(_conflicts(hint, hints[other]) for other in bucket):
                continue
            bucket.append(index)
            placed = True
            break
        if not placed:
            rounds.append([index])
    return rounds


def _conflicts(left: ScheduleHint, right: ScheduleHint) -> bool:
    if left.read_only or right.read_only:
        return False
    if not left.scope_key or not right.scope_key:
        return False
    return left.scope_key == right.scope_key


def has_scope_conflict(hints: list[ScheduleHint]) -> bool:
    """批内是否存在同资源写冲突（用于指标/解释）。"""
    for index, hint in enumerate(hints):
        for other in hints[index + 1 :]:
            if _conflicts(hint, other):
                return True
    return False
