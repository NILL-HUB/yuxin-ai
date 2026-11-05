"""记忆保留策略（RetentionPolicy）——遗忘曲线的单一权威。

2026-11-05 审计发现两套时钟：
- `HebbianDecay`（节点/边）约 92 天到 cold；
- `MemoryRetriever._time_decay` 用 7 天半衰期。
同一记忆在「是否被召回」与「是否被删除」上按两套曲线走。

本模块把「年龄 + 类别豁免 + 显著性 + 永久标记 → 连续 retention_score / tier」
收敛为一个对象。所有需要判断「这条记忆还剩多少」的地方（层级扫描、召回排序、
摘要/画像加权）都消费它，禁止再写第二套 exp 公式。

注意：tier 只是**存储策略**（hot/warm/cold），不是「记得/不记得」的硬开关；
cold 仍可被显式深回忆读取。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timezone
from typing import Optional

from internal.config.memory_settings import settings
from internal.model.memory_models import ExplicitCategory, StorageTier

# 类别豁免：与 HebbianDecay 共用同一张表（避免两处口径漂移）。
CATEGORY_EXEMPTION: dict[str, float] = {
    ExplicitCategory.PREFERENCE.value: 0.1,
    ExplicitCategory.IDENTITY.value: 0.1,
    ExplicitCategory.AVERSION.value: 0.1,
    ExplicitCategory.HABIT.value: 0.5,
    ExplicitCategory.GOAL.value: 0.5,
    ExplicitCategory.CAPABILITY.value: 0.5,
    ExplicitCategory.META_INSTRUCTION.value: 1.0,
}

PERMANENT_RETENTIONS = {"permanent"}
MILESTONE_IMPORTANCE = "milestone"


@dataclass(frozen=True)
class RetentionState:
    """一条记忆在某一时刻的保留状态。"""

    score: float          # 连续保留分 [0,1]；1=刚发生/永久
    tier: StorageTier     # 存储层级（仅存储策略）
    lambda_eff: float     # 生效衰减系数
    age_days: float
    exemption: float
    permanent: bool


class RetentionPolicy:
    """连续遗忘曲线。无状态，可被各处复用。"""

    def __init__(self, config=None) -> None:
        self._config = config or settings.decay

    def evaluate(
        self,
        *,
        explicit_category: Optional[str] = None,
        salience_score: Optional[float] = None,
        last_accessed: Optional[datetime] = None,
        created_at: Optional[datetime] = None,
        retention: Optional[str] = None,
        importance: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> RetentionState:
        """计算连续保留分与存储层级。"""
        if now is None:
            now = datetime.now(UTC)
        now = _aware(now)

        # 永久层（里程碑 / monthly 摘要）：不衰减，永不冷。
        if str(retention or "").lower() in PERMANENT_RETENTIONS or (
            str(importance or "").lower() == MILESTONE_IMPORTANCE
        ):
            return RetentionState(
                score=1.0,
                tier=StorageTier.HOT,
                lambda_eff=0.0,
                age_days=0.0,
                exemption=1.0,
                permanent=True,
            )

        reference = _aware(last_accessed or created_at or now)
        age_days = max((now - reference).total_seconds() / 86400.0, 0.0)
        exemption = CATEGORY_EXEMPTION.get(str(explicit_category or ""), 1.0)
        salience = _clamp(salience_score)
        relief = _clamp(getattr(self._config, "salience_decay_relief", 0.0))
        lambda_eff = float(self._config.lambda_decay) * exemption * (1.0 - relief * salience)
        score = math.exp(-lambda_eff * age_days)
        tier = self.tier_for_score(score)
        return RetentionState(
            score=score,
            tier=tier,
            lambda_eff=lambda_eff,
            age_days=age_days,
            exemption=exemption,
            permanent=False,
        )

    def score(
        self,
        *,
        explicit_category: Optional[str] = None,
        salience_score: Optional[float] = None,
        last_accessed: Optional[datetime] = None,
        created_at: Optional[datetime] = None,
        retention: Optional[str] = None,
        importance: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> float:
        """只取连续分数（召回排序用）。"""
        return self.evaluate(
            explicit_category=explicit_category,
            salience_score=salience_score,
            last_accessed=last_accessed,
            created_at=created_at,
            retention=retention,
            importance=importance,
            now=now,
        ).score

    def tier_for_score(self, score: float) -> StorageTier:
        if score > float(self._config.hot_threshold):
            return StorageTier.HOT
        if score > float(self._config.warm_threshold):
            return StorageTier.WARM
        return StorageTier.COLD


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _clamp(value: Optional[float]) -> float:
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))
