"""上下文预算：从模型窗口派生分层配额（单一权威）。

比例来自 admin ``global_control_config.context_budget``（30s 缓存）；
任何比例缺失/非法都回退内置默认。预算只描述「最多能用多少」，
实际选择与降级在 ``ContextOrchestrator``。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_RATIOS = {
    "system_ratio": 10,
    "task_state_ratio": 6,
    "persona_ratio": 8,
    "summary_ratio": 14,
    "recent_ratio": 42,
    "tools_ratio": 12,
    "headroom_ratio": 8,
}
DEFAULT_COMPACT_BUFFER_TOKENS = 13_000
MAX_OUTPUT_RESERVE_TOKENS = 21_000


def _config() -> dict[str, Any]:
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        return GlobalControlConfigService.get_context_budget()
    except Exception:
        return {}


def _positive_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


@dataclass(frozen=True)
class ContextBudget:
    context_window: int
    effective_window: int
    system: int
    task_state: int
    persona: int
    summary: int
    recent: int
    tools: int
    headroom: int
    compact_buffer_tokens: int = DEFAULT_COMPACT_BUFFER_TOKENS
    configured: dict[str, Any] = field(default_factory=dict)

    @property
    def history_budget(self) -> int:
        """近期原文 + 分段摘要的总预算（TokenBufferMemory 的裁剪口径）。"""
        return max(self.recent + self.summary, 512)

    def as_dict(self) -> dict[str, int]:
        return {
            "system": self.system,
            "task_state": self.task_state,
            "persona": self.persona,
            "summary": self.summary,
            "recent": self.recent,
            "tools": self.tools,
            "headroom": self.headroom,
        }

    @classmethod
    def from_model(
        cls,
        model_instance: Any = None,
        language_model_service: Any = None,
        *,
        config: dict[str, Any] | None = None,
    ) -> "ContextBudget":
        cfg = dict(config if config is not None else _config())
        context_window = 0
        max_output = 0
        if model_instance is not None:
            metadata = getattr(model_instance, "metadata", None) or {}
            if isinstance(metadata, dict):
                context_window = int(metadata.get("context_window") or 0)
                max_output = int(metadata.get("max_output_tokens") or 0)
            context_window = context_window or int(
                getattr(model_instance, "context_window", 0) or 0
            )
            max_output = max_output or int(
                getattr(model_instance, "max_output_tokens", 0)
                or getattr(model_instance, "max_tokens", 0)
                or 0
            )
        if not context_window and language_model_service is not None:
            try:
                model_cfg = language_model_service.get_assistant_agent_model_config() or {}
                context_window = int(
                    model_cfg.get("context_window")
                    or model_cfg.get("max_tokens")
                    or 0
                )
                max_output = max_output or int(model_cfg.get("max_output_tokens") or 0)
            except Exception:
                context_window = 0
        context_window = context_window or 8192

        output_reserve = (
            min(max_output, MAX_OUTPUT_RESERVE_TOKENS)
            if max_output
            else min(MAX_OUTPUT_RESERVE_TOKENS, max(1024, context_window // 4))
        )
        effective = max(context_window - output_reserve, context_window // 2)

        ratios = {
            key: _positive_int(cfg.get(key), default)
            for key, default in DEFAULT_RATIOS.items()
        }
        total_ratio = sum(ratios.values()) or 100
        # 允许运营把比例调大；总和超过 100 时按比例缩放，保证不越过有效窗口。
        scale = effective / total_ratio if total_ratio > 100 else effective / 100
        values = {key: max(int(ratio * scale), 0) for key, ratio in ratios.items()}

        return cls(
            context_window=context_window,
            effective_window=effective,
            system=values["system_ratio"],
            task_state=values["task_state_ratio"],
            persona=values["persona_ratio"],
            summary=values["summary_ratio"],
            recent=values["recent_ratio"],
            tools=values["tools_ratio"],
            headroom=values["headroom_ratio"],
            compact_buffer_tokens=_positive_int(
                cfg.get("compact_buffer_tokens"), DEFAULT_COMPACT_BUFFER_TOKENS
            ),
            configured=cfg,
        )


def trim_messages_to_budget(messages: list[Any], max_tokens: int):
    """按统一估算口径裁剪消息（保留最近轮次）；失败原样返回。

    用于意图识别/介绍等**独立的轻量 prompt**：它们不参与会话上下文构建，
    但也不应各自挑选 token_counter，统一走本函数。
    """
    if not messages or max_tokens <= 0:
        return messages
    try:
        from langchain_core.messages import trim_messages

        from internal.core.memory.token_estimate import estimate_messages_tokens

        return trim_messages(
            messages=messages,
            max_tokens=max_tokens,
            token_counter=estimate_messages_tokens,
            strategy="last",
            start_on="human",
            end_on="ai",
        )
    except Exception:
        return messages
