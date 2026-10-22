"""主动式个性化权重（P2 修订）。

智能调节不再用「30 天固定计数」，而是**按周衰减加权**：
    - 越近的信号权重越高，半衰期默认 7 天（一周前权重 0.5，两周前 0.25）；
    - 月窗口只用于提供平滑样本，不再让一个月前的行为压过最近一周。

这一层是单一权威：活跃时段推断、档位升降、信任账本统计都复用它。
"""

from __future__ import annotations

DEFAULT_HALF_LIFE_DAYS = 7.0


def decay_weight(days_ago: float, half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> float:
    """指数衰减权重：半衰期 7 天 → 7 天前 0.5、14 天前 0.25。"""
    if half_life_days <= 0:
        return 1.0
    return 0.5 ** (max(float(days_ago), 0.0) / float(half_life_days))
