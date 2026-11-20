"""工具结果长度上限（单一权威）。

背景（2026-11-20 实测事故）：管理端 Agent 定时巡检调用 `audit.list` 一次返回
1863 条审计明细（约 5MB JSON），ToolMessage 原样拼进下一轮上下文 →
prompt 达到 1,251,340 tokens，超过模型 1,048,576 上限，整轮直接 400 失败。
主对话链（function_call_agent）同样无上限：任何"大结果工具"都能撑爆上下文。

规则：
- 单条工具结果 ≤ ``MAX_TOOL_RESULT_CHARS``（默认 60k 字符 ≈ 15–20k tokens）；
- 超限时保留头部（主要信息）+ 尾部（合计/分页字段常在末尾），中间以明确提示替代，
  让模型知道"结果被截断"，从而改用分页/过滤参数重查，而不是误以为数据不全。
"""

from __future__ import annotations

__all__ = ["MAX_TOOL_RESULT_CHARS", "clamp_tool_result"]

MAX_TOOL_RESULT_CHARS = 60_000
_HEAD_CHARS = 48_000
_TAIL_CHARS = 8_000


def clamp_tool_result(text: str, *, tool_name: str = "") -> str:
    """把过长的工具结果截断到上限，返回带截断说明的文本。"""
    raw = str(text or "")
    if len(raw) <= MAX_TOOL_RESULT_CHARS:
        return raw
    head = raw[:_HEAD_CHARS]
    tail = raw[-_TAIL_CHARS:]
    omitted = len(raw) - len(head) - len(tail)
    marker = (
        f"\n\n…[结果过长已截断：原始 {len(raw)} 字符，中间省略 {omitted} 字符。"
        f"如需完整数据请改用分页/过滤参数（limit、offset、时间范围等）重新查询]…\n\n"
    )
    name_hint = f"（工具：{tool_name}）" if tool_name else ""
    return head + marker + tail + (f"\n{name_hint}" if name_hint else "")
