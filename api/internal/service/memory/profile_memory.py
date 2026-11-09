"""画像类型判定（单一权威）。

为什么需要它
------------
「这条记忆是不是用户画像」在三个地方各判一套，导致行为不一致：

- 视图过滤（Neo4j）：只看 ``node_labels ∈ {User, Trait, Preference}``，
  而 identity/preference 写入时落 ``:Episode`` 标签 → 被过滤；
- 向量过滤（PG）：看 ``memory_type ∈ {preference, habit, identity, goal, capability}``
  → 与图分支口径不同，出现「PG 能召回、图不能」；
- 衰减豁免（RetentionPolicy）：看 ``explicit_category``，只有「显式陈述」才有值
  → 摘要写入的 identity/preference 不享受豁免，被当普通情景衰减。

本模块把判定收敛为一处：优先级 ``memory_type`` > ``explicit_category`` > ``labels``。
新增画像类型时只改 ``PROFILE_MEMORY_TYPES``，视图/衰减/画像三处自动一致。
"""

from __future__ import annotations

# 画像类型全集：与 ``PREDEFINED_VIEWS["profile"].pg_memory_types`` 同源。
PROFILE_MEMORY_TYPES = frozenset(
    {"identity", "preference", "habit", "goal", "capability", "aversion"}
)

# Neo4j 画像节点标签（显式陈述会被 ProfileGraphService 提升为这些标签）。
PROFILE_NODE_LABELS = frozenset({"User", "Trait", "Preference"})


def is_profile_memory(
    *,
    memory_type: str | None = None,
    explicit_category: str | None = None,
    labels: list[str] | set[str] | None = None,
) -> bool:
    """一条记忆是否属于「用户画像」。

    判定优先级：``memory_type`` > ``explicit_category`` > ``labels``。
    三处调用方（视图过滤 / RetentionPolicy / ProfileAsOfService）必须共用本函数，
    禁止再各自写一套类型集合。
    """
    mt = str(memory_type or "").strip().lower()
    if mt:
        return mt in PROFILE_MEMORY_TYPES
    ec = str(explicit_category or "").strip().lower()
    if ec:
        return ec in PROFILE_MEMORY_TYPES
    return bool(set(labels or []) & PROFILE_NODE_LABELS)
