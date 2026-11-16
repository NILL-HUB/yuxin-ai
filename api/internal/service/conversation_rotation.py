"""会话自动轮换的纯逻辑（单会话长期使用的 B 方案）。

为什么需要：极简面板不暴露「新对话」，用户可能几个月只用一个会话。
存储层必须能自动换一条，同时对用户保持「一条连续对话」的体验。

本模块只做**判定与文本交接**，不读写数据库：
- ``should_rotate_conversation``：轮数 / 空闲二选一触发；
- ``build_handoff_summary``：把上一条会话的最新摘要截断为有界交接文本。
真正的建会话与指针切换在 ``AssistantAgentService``。
"""
from __future__ import annotations

from datetime import datetime


def should_rotate_conversation(
    *,
    message_seq: int,
    last_message_at: datetime | None,
    now: datetime,
    max_turns: int,
    idle_hours: int,
) -> bool:
    """是否应把当前会话轮换为新会话。

    - ``max_turns``：会话轮数达到阈值（0=关闭）；
    - ``idle_hours``：最后一条消息距今超过 N 小时（0=关闭，且无消息时间不触发）。
    """
    if max_turns and int(message_seq or 0) >= int(max_turns):
        return True
    if idle_hours and last_message_at is not None:
        idle = (now - last_message_at).total_seconds() / 3600
        if idle >= float(idle_hours):
            return True
    return False


def build_handoff_summary(previous_summary: str, *, max_chars: int = 1600) -> str:
    """生成轮换交接摘要：只保留上一篇摘要的尾部（最新内容），长度有界。

    摘要本身是「从旧到新」的增量总结，尾部承载最新结论；从头部截断会丢掉
    最近决策，故用尾部截断。
    """
    text = str(previous_summary or "").strip()
    if not text:
        return ""
    if max_chars > 0 and len(text) > max_chars:
        return text[-max_chars:]
    return text
