"""上下文账本：每轮记录各层实际占用与治理动作，便于事后定位爆点。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from internal.core.context.budget import ContextBudget


@dataclass
class ContextLedger:
    model: str = ""
    context_window: int = 0
    effective_window: int = 0
    budget: dict[str, int] = field(default_factory=dict)
    actual: dict[str, int] = field(default_factory=dict)
    actions: dict[str, Any] = field(default_factory=dict)
    token_source: str = "estimate"

    @classmethod
    def build(
        cls,
        budget: ContextBudget,
        *,
        model: str = "",
        actual: dict[str, int] | None = None,
        actions: dict[str, Any] | None = None,
        token_source: str = "estimate",
    ) -> "ContextLedger":
        return cls(
            model=model,
            context_window=budget.context_window,
            effective_window=budget.effective_window,
            budget=budget.as_dict(),
            actual=dict(actual or {}),
            actions=dict(actions or {}),
            token_source=token_source,
        )

    @property
    def used_tokens(self) -> int:
        return sum(max(int(value or 0), 0) for value in self.actual.values())

    @property
    def usage_ratio(self) -> float:
        if self.effective_window <= 0:
            return 0.0
        return self.used_tokens / self.effective_window

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "context_window": self.context_window,
            "effective_window": self.effective_window,
            "budget": self.budget,
            "actual": self.actual,
            "actions": self.actions,
            "token_source": self.token_source,
            "used_tokens": self.used_tokens,
            "usage_ratio": round(self.usage_ratio, 4),
        }
