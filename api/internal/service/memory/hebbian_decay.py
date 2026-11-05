"""赫布权重衰减器（HebbianDecay）。

根据时间衰减、共现增强、干扰惩罚动态计算边的综合权重，并据此决定存储层级
（HOT / WARM / COLD）。支撑记忆系统的自然遗忘与层级迁移机制。

公式:
    weight = base_weight * exp(-effective_lambda * Δt) + alpha * cooccurrence_count
             - beta * interference_count
    其中 Δt 为自 last_accessed_at 起的天数。

衰减豁免（记忆写入优化）:
    effective_lambda = lambda_decay * exemption_factor
    - preference/identity/aversion：强豁免（×0.1，近不遗忘）
    - habit/goal/capability：中等豁免（×0.5，缓慢遗忘）
    - meta_instruction 或无类别：不豁免（×1.0，按原速率遗忘）

降级策略:
    - Neo4j 不可用时，batch_update_weights 返回全 0 计数并记 warning 日志
    - 单条边计算异常时跳过该边，不影响其他边

设计参考:
    docs/prd/memory-system/02-storage-and-retrieval.md §5.2
    docs/prd/memory-system/execution/03-track-b-storage-retrieval.md B1
    docs/prd/memory-write-optimization-design.md §5 衰减豁免
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timezone
from typing import Optional

from internal.config.memory_settings import settings
from internal.model.memory_models import ExplicitCategory, MemoryEdge, StorageTier

logger = logging.getLogger(__name__)


# 衰减豁免系数映射表
_DECAY_EXEMPTION_MAP: dict[str, float] = {
    # 强豁免：近不遗忘
    ExplicitCategory.PREFERENCE.value: 0.1,
    ExplicitCategory.IDENTITY.value: 0.1,
    ExplicitCategory.AVERSION.value: 0.1,
    # 中等豁免：缓慢遗忘
    ExplicitCategory.HABIT.value: 0.5,
    ExplicitCategory.GOAL.value: 0.5,
    ExplicitCategory.CAPABILITY.value: 0.5,
    # 不豁免：按原速率
    ExplicitCategory.META_INSTRUCTION.value: 1.0,
}

# tier 强弱序：一个节点有多条入射边时取最强的那条（hot > warm > cold）。
TIER_RANK: dict[str, int] = {"hot": 2, "warm": 1, "cold": 0}


class HebbianDecay:
    """赫布权重衰减器。

    不使用 ``@inject``：无注入依赖，配置从 ``settings.decay`` 读取，
    Neo4j 驱动在 ``batch_update_weights`` 时由调用方传入。
    """

    def __init__(self, config=None) -> None:
        """初始化衰减器。

        Args:
            config: DecayConfig 实例，为 None 时使用 settings.decay
        """
        if config is not None:
            self._config = config
        else:
            # 使用 memory_settings 中的 DecayConfig
            self._config = settings.decay

    # =========================================================
    # 权重计算与层级判定
    # =========================================================

    def compute_weight(
        self,
        edge: MemoryEdge,
        now: Optional[datetime] = None,
        explicit_category: Optional[str] = None,
    ) -> float:
        """计算边的当前综合权重（含衰减豁免）。

        公式: weight = base_weight * exp(-effective_lambda * Δt)
                       + alpha * cooccurrence_count
                       - beta * interference_count

        衰减豁免:
            effective_lambda = lambda_decay * exemption_factor
            - preference/identity/aversion：×0.1（强豁免）
            - habit/goal/capability：×0.5（中等豁免）
            - meta_instruction 或无类别：×1.0（不豁免）

        Args:
            edge: 记忆边（含 base_weight、last_accessed_at、cooccurrence_count）
            now: 当前时间，None 时使用 UTC 当前时刻
            explicit_category: 显式陈述类别（preference/habit/identity/aversion/
                goal/meta_instruction/capability），None 时从 edge.properties 读取，
                用于衰减豁免计算

        Returns:
            裁剪到 [0.0, 1.0] 区间的综合权重
        """
        if now is None:
            now = datetime.now(timezone.utc)

        # 确保 last_accessed_at 带时区
        last_accessed = edge.last_accessed_at
        if last_accessed.tzinfo is None:
            last_accessed = last_accessed.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        # Δt 天数
        delta_seconds = (now - last_accessed).total_seconds()
        delta_days = max(delta_seconds / 86400.0, 0.0)

        # 衰减豁免：effective_lambda = lambda_decay * exemption_factor
        lambda_decay = self._config.lambda_decay
        # 优先使用显式传入的 explicit_category，其次从 edge.properties 读取
        category = explicit_category or (
            edge.properties.get("explicit_category") if edge.properties else None
        )
        exemption_factor = self._get_exemption_factor(category)
        effective_lambda = lambda_decay * exemption_factor
        decay_factor = math.exp(-effective_lambda * delta_days)

        # base_weight 默认从 edge.weight 读取
        base_weight = float(edge.weight or 1.0)

        # 共现增强
        alpha = self._config.alpha_cooccurrence
        cooccurrence = float(getattr(edge, "cooccurrence_count", 0) or 0)

        # 干扰惩罚（interference_count 未在 MemoryEdge 中显式定义，用 access_count 近似）
        beta = self._config.beta_interference
        # MemoryEdge 没有 interference_count 字段，使用 0 作为默认
        interference = 0.0

        weight = (
            base_weight * decay_factor
            + alpha * cooccurrence
            - beta * interference
        )

        # 裁剪到 [0.0, 1.0]
        return max(0.0, min(1.0, weight))

    @staticmethod
    def _get_exemption_factor(category: Optional[str]) -> float:
        """获取衰减豁免系数。

        Args:
            category: 显式陈述类别字符串

        Returns:
            豁免系数 [0.1, 1.0]，未知类别返回 1.0（不豁免）
        """
        if not category:
            return 1.0
        return _DECAY_EXEMPTION_MAP.get(category, 1.0)

    def determine_tier(self, weight: float) -> StorageTier:
        """根据权重判定存储层级。

        规则:
            - weight > hot_threshold  → HOT
            - weight > warm_threshold → WARM
            - 其他                     → COLD
        """
        hot_threshold = self._config.hot_threshold
        warm_threshold = self._config.warm_threshold
        if weight > hot_threshold:
            return StorageTier.HOT
        if weight > warm_threshold:
            return StorageTier.WARM
        return StorageTier.COLD

    def compute_node_tier(
        self,
        explicit_category: Optional[str],
        last_accessed: Optional[datetime],
        created_at: Optional[datetime] = None,
        now: Optional[datetime] = None,
        salience_score: Optional[float] = None,
    ) -> StorageTier:
        """按「节点自身最后使用时间」计算保留层级（与边无关）。

        为什么需要它：边只覆盖有关联的记忆。实测 qatest 29 条 Episode 里 24 条
        **没有任何边**（实体抽取为空 / 关系未克隆），这些记忆永远不进
        ``batch_update_weights``，于是永不衰减——「遗忘」只对少数记忆生效。
        节点自身的时间衰减补上这一块，并天然覆盖「最近被召回但边很旧」的情况。

        衰减沿用与边一致的公式与豁免，并叠加杏仁核显著性：
        ``λ_eff = λ * exemption * (1 - relief * salience)``。
        高显著事件（情绪强/目标相关/结果影响大）衰减更慢，符合「重要的事记得久」；
        relief 由 ``DecayConfig.salience_decay_relief`` 控制，缺失/非法按 0 处理。

        ``last_accessed`` 缺失时回退 ``created_at``；两者都缺失按「刚访问」处理
        （宽容放行，不因数据缺字段而误删可召回性）。
        """
        if now is None:
            now = datetime.now(UTC)
        reference = last_accessed or created_at
        if reference is None:
            reference = now
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        delta_days = max((now - reference).total_seconds() / 86400.0, 0.0)
        exemption = self._get_exemption_factor(explicit_category)
        try:
            salience = float(salience_score or 0.0)
        except (TypeError, ValueError):
            salience = 0.0
        salience = max(0.0, min(1.0, salience))
        relief = max(
            0.0,
            min(
                1.0,
                float(getattr(self._config, "salience_decay_relief", 0.0) or 0.0),
            ),
        )
        effective_lambda = self._config.lambda_decay * exemption * (1.0 - relief * salience)
        weight = math.exp(-effective_lambda * delta_days)
        return self.determine_tier(weight)

    def apply_node_tiers(self, driver, node_tiers: dict[str, str]) -> dict[str, str]:
        """把节点 → tier 映射写入图（只写 Episode/Diary），返回实际命中的子集。"""
        if not node_tiers:
            return {}

        node_updates = [
            {"node_id": node_id, "tier": tier}
            for node_id, tier in node_tiers.items()
        ]
        node_cypher = """
        UNWIND $node_updates AS u
        MATCH (n:Episode {node_id: u.node_id})
        SET n.storage_tier = u.tier
        RETURN n.node_id AS node_id
        UNION ALL
        UNWIND $node_updates AS u
        MATCH (n:Diary {node_id: u.node_id})
        SET n.storage_tier = u.tier
        RETURN n.node_id AS node_id
        """
        applied: dict[str, str] = {}
        with driver.session() as session:
            for record in session.run(node_cypher, {"node_updates": node_updates}):
                node_id = record.get("node_id")
                if node_id in node_tiers:
                    applied[node_id] = node_tiers[node_id]
        return applied

    # =========================================================
    # 批量更新
    # =========================================================

    def batch_update_weights(
        self,
        edges: list[MemoryEdge],
        neo4j_driver=None,
        batch_size: int = 500,
    ) -> dict:
        """批量更新 Neo4j 边权重和节点 tier。

        按 batch_size 分组，对每批执行 UNWIND Cypher 批量 SET。

        **节点 tier 取「最强入射边」**：一个 Episode 通常有多条 CONTAINS 边，
        历史实现按边逐条 SET 节点 tier，最终结果取决于哪条边最后写入
        （非确定性，且一条陈旧实体边就能把高关联 Episode 打进冷层）。现在先按
        节点聚合出 hot > warm > cold 的最强层级，再一次性写回，结果与边顺序无关。

        Args:
            edges: 待更新的边列表
            neo4j_driver: Neo4j 驱动，None 时尝试从 current_app 获取
            batch_size: 每批处理数量

        Returns:
            ``{"tier_counts": {"hot": n, "warm": m, "cold": k},
               "node_tiers": {node_id: tier}}``
            —— ``tier_counts`` 按**节点**计数（不再是边），``node_tiers`` 供
            调用方把层级镜像到 PG 读模型（user_memory.metadata.storage_tier）。
        """
        tier_counts: dict[str, int] = {
            StorageTier.HOT.value: 0,
            StorageTier.WARM.value: 0,
            StorageTier.COLD.value: 0,
        }
        node_tiers: dict[str, str] = {}

        if not edges:
            return {"tier_counts": tier_counts, "node_tiers": node_tiers}

        # 获取驱动
        if neo4j_driver is None:
            neo4j_driver = self._get_driver()

        if neo4j_driver is None:
            logger.warning("batch_update_weights: Neo4j 不可用，跳过批量更新")
            return {"tier_counts": tier_counts, "node_tiers": node_tiers}

        now = datetime.now(UTC)

        # 分批处理
        for start_idx in range(0, len(edges), batch_size):
            batch = edges[start_idx : start_idx + batch_size]
            updates = []

            for edge in batch:
                try:
                    weight = self.compute_weight(edge, now)
                    tier = self.determine_tier(weight)
                    updates.append(
                        {
                            "edge_id": str(edge.edge_id),
                            "source_id": str(edge.source_id),
                            "target_id": str(edge.target_id),
                            "weight": weight,
                            "tier": tier.value,
                            "now": now.isoformat(),
                        }
                    )
                except Exception:
                    logger.warning(
                        "batch_update_weights: 边权重计算失败 edge_id=%s",
                        edge.edge_id,
                        exc_info=True,
                    )
                    continue

            if not updates:
                continue

            try:
                self._batch_cypher_update(neo4j_driver, updates, node_tiers)
            except Exception:
                logger.warning(
                    "batch_update_weights: Cypher 批量更新失败（batch %d-%d）",
                    start_idx,
                    start_idx + len(batch),
                    exc_info=True,
                )

        for tier in node_tiers.values():
            if tier in tier_counts:
                tier_counts[tier] += 1

        return {"tier_counts": tier_counts, "node_tiers": node_tiers}

    # =========================================================
    # 内部方法
    # =========================================================

    def manual_decay(
        self,
        memory_id: str,
        decay_factor: float = 0.5,
        owner_key: Optional[str] = None,
    ) -> Optional[float]:
        """手动降低单条记忆的权重（D4 decay_memory 端点使用）。

        归属校验必须在**服务层 + Cypher 内**完成：只在路由判断等于把越权面
        留在任何其他调用方手里。``owner_key`` 为空时保持历史行为（内部任务），
        HTTP 入口必须传入当前账号的主体键。

        Args:
            memory_id: 记忆节点 ID
            decay_factor: 衰减因子（0.0-1.0），值越大衰减越严重
            owner_key: 记忆主体键（``MemoryOwnerKey.to_key()``）；非空时按主体
                谓词匹配，命中 0 个节点返回 None（路由据此回 404）

        Returns:
            衰减后的新权重；节点不存在 / 不属于该主体 / 失败时返回 None
        """
        driver = self._get_driver()
        if driver is None:
            logger.warning("manual_decay: Neo4j 不可用")
            return None

        owner_clause = ""
        owner_binds: dict = {}
        if owner_key:
            from internal.entity.memory_owner_entity import MemoryOwnerKey

            owner = MemoryOwnerKey.parse(owner_key)
            owner_clause = f"AND {owner.neo4j_filter_condition('n')} "
            owner_binds = dict(owner.neo4j_props())

        try:
            decay_factor = max(0.0, min(1.0, decay_factor))
            with driver.session() as session:
                # 读取当前权重（归属 + active 同时约束）
                record = session.run(
                    f"""
                    MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity)
                      AND (n.node_id = $memory_id OR n.id = $memory_id)
                      AND coalesce(n.is_active, true)
                      {owner_clause}
                    RETURN n.weight AS weight
                    """,
                    memory_id=memory_id,
                    **owner_binds,
                ).single()

                if record is None:
                    return None

                # `weight` 在历史节点上普遍缺失（写入链路此前只写 tier/storage_tier，
                # 从不写 weight）——Neo4j 返回的是**值为 None 的键**，`record.get`
                # 的默认值不会生效，于是 `None * (1 - factor)` 抛 TypeError 并被
                # 外层 except 吞掉，手动降权对绝大多数记忆**恒失败**（返回 0.0）。
                # 缺失语义即"满分未衰减"，兜底 1.0。
                raw_weight = record.get("weight")
                current_weight = 1.0 if raw_weight is None else float(raw_weight)
                new_weight = current_weight * (1.0 - decay_factor)
                new_weight = max(0.0, min(1.0, new_weight))

                # 写入新权重
                #
                # 时间戳写 `last_accessed`（写入链路与图谱/详情读取的**唯一**
                # 属性名）；历史上这里写的是 `last_accessed_at`，全库 0 个节点
                # 有该属性——即这次写入从未被任何读取方看到。
                session.run(
                    f"""
                    MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity)
                      AND (n.node_id = $memory_id OR n.id = $memory_id)
                      AND coalesce(n.is_active, true)
                      {owner_clause}
                    SET n.weight = $new_weight,
                        n.last_accessed = datetime()
                    """,
                    memory_id=memory_id,
                    new_weight=new_weight,
                    **owner_binds,
                ).consume()

            return new_weight
        except Exception:
            logger.error("manual_decay: 执行失败 memory=%s", memory_id, exc_info=True)
            return None

    def _batch_cypher_update(
        self,
        driver,
        updates: list[dict],
        node_tiers: Optional[dict[str, str]] = None,
    ) -> dict[str, str]:
        """执行 Cypher 批量 SET，返回节点 → 最强 tier 的映射。

        边与节点分开写：
        - 边：weight / storage_tier / last_accessed_at；
        - 节点：只对 Episode/Diary 写 tier（Entity 跨记忆共享，单条边衰减不得
          把实体整体打进冷层），且按节点聚合「最强入射边」后再写。
        """
        aggregated: dict[str, str] = {}
        for update in updates:
            tier = update.get("tier")
            if tier not in TIER_RANK:
                continue
            for node_id in (update.get("source_id"), update.get("target_id")):
                if not node_id:
                    continue
                current = aggregated.get(node_id)
                if current is None or TIER_RANK[tier] > TIER_RANK[current]:
                    aggregated[node_id] = tier

        edge_cypher = """
        UNWIND $edge_updates AS u
        MATCH (s {node_id: u.source_id})-[r]->(t {node_id: u.target_id})
        WHERE r.edge_id = u.edge_id
        SET r.weight = u.weight,
            r.storage_tier = u.tier,
            r.last_accessed_at = u.now
        """

        applied: dict[str, str] = {}
        with driver.session() as session:
            session.run(edge_cypher, {"edge_updates": updates}).consume()

        applied = self.apply_node_tiers(driver, aggregated)

        if node_tiers is not None:
            for node_id, tier in applied.items():
                current = node_tiers.get(node_id)
                if current is None or TIER_RANK[tier] > TIER_RANK[current]:
                    node_tiers[node_id] = tier
        return applied

    def _get_driver(self):
        """获取 Neo4j 驱动，不可用时返回 None。"""
        try:
            from internal.context import current_app

            driver = current_app.extensions.get("neo4j")
            if driver is not None:
                return driver
        except RuntimeError:
            pass
        try:
            from internal.extension.neo4j_extension import get_driver

            return get_driver()
        except Exception:
            logger.warning("_get_driver: 获取 Neo4j 驱动失败", exc_info=True)
            return None
