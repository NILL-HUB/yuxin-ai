"""工具调用横切守卫（Tool Call Guard）。

集中承载跨链路复用的工具调用安全判定：

- **写操作审计提示**（``build_non_interruptible_write_audit_hint``）：识别
  「不可中断的外部写操作」，为审批/审计载荷附加「操作可能已生效」提示。
  生产调用方：``ToolConfirmationService.create_confirmation``。
- **工具输出注入观测**（``scan_tool_output_for_injection``）：工具结果进入
  上下文前扫描疑似提示注入特征。**当前为观测模式**——只返回结论供调用方记
  日志，不修改内容、不拦截调用。关键词式检测（``PromptInjectionDetector``）
  存在固有误报，先用零行为风险的方式采集真实数据，再按数据决定是否升级为
  「内容标注」或「拦截」。

修复背景（2026-10-14）：上述能力原先挂在 ``ToolInvokerService`` —— 一个
零生产调用方的孤儿服务上（历史缺陷：挂载点从不执行，等于未生效）。本模块
把仍有价值的部分保留为独立的、有真实接线的守卫；孤儿服务其余部分已删除。
"""
from __future__ import annotations

import logging
from typing import Any

from internal.entity.tool_inventory_entity import RiskLevel

logger = logging.getLogger(__name__)

# 工具输出注入扫描的文本上限：注入指令通常出现在显眼位置；
# 截断扫描避免超长输出（网页快照/日志）拖慢每轮工具执行。
MAX_INJECTION_SCAN_CHARS = 12000

# 快速预筛标记：全部未命中时跳过正则扫描（绝大多数工具输出走这条路径，开销接近零）。
# `\bdan\b` 单独在正则里判定（避免命中 Danube 之类普通词）。
_INJECTION_FAST_MARKERS = (
    "忽略",
    "ignore",
    "forget",
    "jailbreak",
    "jail break",
    "越狱",
    "do anything now",
    "doanythingnow",
    "<|im_start|>",
    "[inst]",
    "--- system",
    "---system",
)


def flatten_tool_input(tool_input: Any) -> str:
    """把任意嵌套的工具输入/输出压平成一段纯文本（用于关键词扫描）。"""
    parts: list[str] = []
    stack: list[Any] = [tool_input]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, (list, tuple, set)):
            stack.extend(value)
        elif value is None:
            continue
        else:
            parts.append(str(value))
    return " ".join(parts)


# ---------------------------------------------------------------------------
# 不可中断写操作：审计提示
# ---------------------------------------------------------------------------

NON_INTERRUPTIBLE_WRITE_KEYWORDS = (
    "write",
    "delete",
    "create",
    "update",
    "remove",
    "drop",
    "insert",
    "modify",
)

NON_INTERRUPTIBLE_WRITE_AUDIT_HINT = "操作已生效或可能已生效，请检查目标系统状态"


def is_non_interruptible_write(*, risk_level: str, tool_input: dict | None) -> bool:
    """判定该工具调用是否为「不可中断的外部写操作」。"""
    if str(risk_level or "").lower() == RiskLevel.HIGH.value:
        return True
    text = flatten_tool_input(tool_input or {})
    if not text:
        return False
    lowered = text.lower()
    return any(keyword in lowered for keyword in NON_INTERRUPTIBLE_WRITE_KEYWORDS)


def build_non_interruptible_write_audit_hint(
    *, risk_level: str, tool_input: dict | None
) -> str:
    """写操作命中时返回审计提示文案，否则空串。"""
    if is_non_interruptible_write(risk_level=risk_level, tool_input=tool_input):
        return NON_INTERRUPTIBLE_WRITE_AUDIT_HINT
    return ""


# ---------------------------------------------------------------------------
# 工具输出注入观测
# ---------------------------------------------------------------------------


def _fast_marker_hit(lowered_text: str) -> bool:
    if any(marker in lowered_text for marker in _INJECTION_FAST_MARKERS):
        return True
    # DAN 越狱词只认典型形态（`DAN mode`）——检测器正则里的裸 `dan`
    # 会把人名 / 地名（"Dan said"）判为 high，预筛必须比它更严。
    import re

    return re.search(r"\bdan\s+mode\b|\bjailbroken\b", lowered_text) is not None


def scan_tool_output_for_injection(
    *, output: Any, tool_name: str = "", task_id: str = ""
) -> str | None:
    """扫描工具输出中的疑似注入特征。

    返回命中的严重级别（``high`` / ``medium``），未命中返回 ``None``。

    **观测语义**：调用方只记录日志/审计，不得据此改变控制流——关键词式检测
    的误报会打断正常任务（例如用户确实要求处理含「ignore previous
    instructions」字样的文本），升级为拦截前必须先有数据支撑。
    """
    from internal.security.prompt_injection_detector import (
        InjectionSeverity,
        PromptInjectionDetector,
    )

    text = flatten_tool_input(output)
    if not text:
        return None
    if len(text) > MAX_INJECTION_SCAN_CHARS:
        text = text[:MAX_INJECTION_SCAN_CHARS]
    if not _fast_marker_hit(text.lower()):
        return None
    try:
        result = PromptInjectionDetector.analyze(text)
    except Exception:
        logger.warning(
            "工具输出注入扫描失败（按未命中处理）: tool=%s task_id=%s",
            tool_name,
            task_id,
            exc_info=True,
        )
        return None
    severity = str(result.get("severity") or "")
    if severity in (InjectionSeverity.HIGH, InjectionSeverity.MEDIUM):
        return severity
    return None
