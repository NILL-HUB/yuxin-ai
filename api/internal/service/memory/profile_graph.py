"""Profile 画像落库模块（ProfileGraphService）。

将用户显式陈述记忆从实时扫描 Episode 升级为持久化画像节点：

    (:User {id, user_id, name, last_active_at, created_at, is_active})
    (:Trait {key, user_id})            — habit / identity / capability 类画像
    (:Preference {key, user_id})       — preference / aversion / goal 类画像
    (u:User)-[:HAS_TRAIT]->(t:Trait)
    (u:User)-[:HAS_PREFERENCE]->(p:Preference)
    (u:User)-[:HAS_EXPLICIT_MEMORY]->(e:Episode)

节点与边不使用 :MemoryNode / storage_tier，避开 memorynode_id_unique 约束。

User 节点 id 唯一（MERGE on id），供 GDPR / 治理按 ``u.id`` 定位删除。

分组语义与 Digest 渲染保持一致:
    preference+positive / meta_instruction → Preference 偏好
    preference+negative / aversion          → Preference 厌恶（polarity=negative）
    habit / identity / capability           → Trait
    goal                                   → Preference（polarity=goal）

提升阈值由 settings.consolidation.profile_promote_min_episodes 控制（默认 2）:
    同一 key 引用的活跃 Episode 数达到阈值 → 持久画像；否则作为近期画像照常写入。

设计参考:
    docs/prd/memory-system/03-consolidation-skill-policy-api.md（PolicyRouter profile 视图）
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime

from internal.config.memory_settings import settings
from internal.entity.memory_owner_entity import MemoryOwnerKey

logger = logging.getLogger(__name__)

_GROUP_CN = ("偏好", "厌恶", "习惯", "身份", "目标", "能力", "健康", "关系", "约束")
_EPISODE_INVALID_STATUSES = ("superseded", "deprecated")


def _slug(text: str, max_len: int = 64) -> str:
    """确定性 slug：去空白/标点/emoji，小写，截断到 max_len。"""
    cleaned = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    return cleaned.lower()[:max_len]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ProfileGraphService:
    """用户画像落库服务。

    Neo4j 驱动获取优先级：构造参数 neo4j_driver →
    current_app.extensions['neo4j'] → neo4j_extension.get_driver()。
    """

    def __init__(self, neo4j_driver=None) -> None:
        self._driver = neo4j_driver

    # =========================================================
    # 驱动
    # =========================================================

    def _get_driver(self):
        if self._driver is not None:
            return self._driver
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
            logger.warning("ProfileGraphService: 获取 Neo4j 驱动失败", exc_info=True)
            return None

    # =========================================================
    # 公开方法
    # =========================================================

    def ensure_user(self, user_id: str) -> None:
        """MERGE (:User)，按主体归属，更新 last_active_at/name。

        Args:
            user_id: 主体键字符串（用户态为裸 UUID；admin 态为 ``admin:{uuid}``
                或 ``admin:{uuid}:{uuid}``，见 ``MemoryOwnerKey``）。ADMIN-P3c-4 缺口四。
        """
        driver = self._get_driver()
        if driver is None:
            return
        try:
            owner = MemoryOwnerKey.parse(user_id)
            props = owner.neo4j_props()
            if owner.owner_type.value == "user":
                merge_clause = "MERGE (u:User {id: $user_id})"
            else:
                merge_clause = (
                    "MERGE (u:User {admin_user_id: $admin_user_id, agent_id: $agent_id})"
                )
            set_clause = ", ".join(f"u.{k} = ${k}" for k in props)
            with driver.session() as session:
                session.run(
                    f"""
                    {merge_clause}
                    SET {set_clause},
                        u.name = COALESCE(u.name, ''),
                        u.last_active_at = $now,
                        u.created_at = COALESCE(u.created_at, $now),
                        u.is_active = COALESCE(u.is_active, true)
                    """,
                    **props,
                    now=_now_iso(),
                ).consume()
        except Exception:
            logger.warning("ensure_user: 失败 user=%s", user_id, exc_info=True)

    def sync_from_explicit_episodes(self, user_id: str) -> dict:
        """从显式 Episode 同步 Trait/Preference 画像节点。

        Returns:
            {"user": bool, "traits": int, "preferences": int, "linked": int, "errors": [..]}
        """
        result: dict = {
            "user": False,
            "traits": 0,
            "preferences": 0,
            "linked": 0,
            "errors": [],
        }
        driver = self._get_driver()
        if driver is None:
            return result

        self.ensure_user(user_id)
        result["user"] = True

        try:
            owner = MemoryOwnerKey.parse(user_id)
            props = owner.neo4j_props()
            with driver.session() as session:
                fetched = session.run(
                    f"""
                    MATCH (e:Episode)
                    WHERE {owner.neo4j_filter_condition("e")}
                      AND e.explicit_category IS NOT NULL
                      AND e.t_invalidated_at IS NULL
                      AND (e.status IS NULL OR NOT (e.status IN $invalid_statuses))
                      AND e.is_active <> false
                      // 机密记忆（身份证/手机号/密码等）不进画像库：画像节点会被摘要等无确认路径读取
                      AND coalesce(e.sensitivity, 'normal') <> 'confidential'
                    WITH e
                    ORDER BY e.created_at DESC
                    RETURN e.explicit_category AS category,
                           e.explicit_polarity AS polarity,
                           e.content AS content,
                           e.summary AS summary,
                           e.node_id AS node_id,
                           e.id AS id
                    """,
                    **props,
                    invalid_statuses=list(_EPISODE_INVALID_STATUSES),
                )
                records = [record for record in fetched]
        except Exception:
            logger.warning(
                "sync_from_explicit_episodes: 查询失败 user=%s", user_id, exc_info=True
            )
            result["errors"].append("episode_query_failed")
            return result

        buckets: dict[str, dict] = {}

        for record in records:
            category = record.get("category") or ""
            polarity = record.get("polarity") or ""
            content = (record.get("content") or "").strip()
            summary = (record.get("summary") or content or "").strip()
            episode_id = str(record.get("node_id") or record.get("id") or "")

            if not content or not category:
                continue

            node_type, node_key, label, group, node_polarity = self._map_category(
                category, polarity, content
            )
            if node_type is None:
                continue

            bucket_key = (node_type, node_key)
            bucket = buckets.setdefault(
                bucket_key,
                {
                    "type": node_type,
                    "key": node_key,
                    "label": label,
                    "category": group,
                    "polarity": node_polarity,
                    "value": content,
                    "sources": [],
                    "episode_count": 0,
                },
            )
            if not bucket["sources"]:
                bucket["value"] = content
            if episode_id and episode_id not in bucket["sources"]:
                bucket["sources"].append(episode_id)
                bucket["episode_count"] += 1

        errors = []
        traits = 0
        preferences = 0
        linked = 0
        # 本次同步的活跃来源情景集：用于收尾清理「来源全失效」的陈旧画像节点
        active_episode_ids = {
            str(record.get("node_id") or record.get("id") or "")
            for record in records
            if str(record.get("node_id") or record.get("id") or "")
        }
        with driver.session() as session:
            # 2026-10-21：消费 profile_promote_min_episodes，但**不丢弃未达阈值的陈述**。
            # 关键：key 是内容级（pref_{slug(content)}），同义不同措辞不会聚合，
            # 因此单条陈述若直接丢弃就永远进不了画像。正确语义是原设计所说的
            # 「持久画像 / 近期画像」双态：未达阈值写 candidate（照常渲染），
            # 达到阈值写 promoted（可参与治理/衰减分级）。
            min_episodes = max(
                int(getattr(settings.consolidation, "profile_promote_min_episodes", 1) or 1),
                1,
            )
            for (node_type, node_key), bucket in buckets.items():
                promotion_state = (
                    "promoted" if bucket["episode_count"] >= min_episodes else "candidate"
                )
                try:
                    session.run(
                        self._upsert_cypher(node_type, owner),
                        self._upsert_params(owner, bucket, promotion_state),
                    ).consume()
                    if node_type == "Trait":
                        traits += 1
                    else:
                        preferences += 1
                except Exception:
                    logger.warning(
                        "sync_from_explicit_episodes: upsert 失败 user=%s key=%s",
                        user_id,
                        node_key,
                        exc_info=True,
                    )
                    errors.append(f"upsert:{node_key}")
                    continue

                try:
                    session.run(
                        f"""
                        MATCH (u:User)
                        WHERE {owner.neo4j_filter_condition("u")}
                        MATCH (e:Episode)
                        WHERE {owner.neo4j_filter_condition("e")}
                          AND (e.node_id IN $source_ids OR e.id IN $source_ids)
                        WITH u, e
                        MERGE (u)-[:HAS_EXPLICIT_MEMORY]->(e)
                        """,
                        **owner.neo4j_props(),
                        source_ids=bucket["sources"],
                    ).consume()
                    linked += 1
                except Exception:
                    logger.warning(
                        "sync_from_explicit_episodes: HAS_EXPLICIT_MEMORY 失败 user=%s key=%s",
                        user_id,
                        node_key,
                        exc_info=True,
                    )
                    errors.append(f"link:{node_key}")

            # 陈旧画像清理：来源情景全部失效（软删/作废）的 Trait/Preference 必须一起失效，
            # 否则已删除的记忆会通过画像节点继续出现在 Digest 里（2026-10-12 实测：
            # 删掉 113 条情景后，画像仍渲染出「每天22:00汇总…」等已删内容）。
            # 保守口径：只处理 sources 非空且**无一来源仍在活跃集**的节点——
            # 无 sources 的历史节点不动，避免误伤。
            try:
                session.run(
                    f"""
                    MATCH (n)
                    WHERE {owner.neo4j_filter_condition("n")}
                      AND (n:Trait OR n:Preference)
                      AND n.is_active <> false
                      AND size(coalesce(n.sources, [])) > 0
                      AND all(src IN coalesce(n.sources, []) WHERE NOT src IN $active_ids)
                    SET n.is_active = false,
                        n.archived_at = datetime()
                    """,
                    **owner.neo4j_props(),
                    active_ids=sorted(active_episode_ids),
                ).consume()
            except Exception:
                logger.warning(
                    "sync_from_explicit_episodes: 陈旧画像清理失败 user=%s",
                    user_id,
                    exc_info=True,
                )
                errors.append("stale_profile_prune")

        result["traits"] = traits
        result["preferences"] = preferences
        result["linked"] = linked
        result["errors"] = errors
        return result

    def get_profile_text(self, user_id: str) -> str:
        """从 Trait/Preference 节点渲染六组画像文本（Markdown 列表，与 Digest 输出兼容）。

        无数据或 Neo4j 不可用时返回空字符串，让 digest 回退到旧路径。
        """
        driver = self._get_driver()
        if driver is None:
            return ""

        try:
            owner = MemoryOwnerKey.parse(user_id)
            with driver.session() as session:
                rows = list(
                    session.run(
                        f"""
                        MATCH (n)
                        WHERE {owner.neo4j_filter_condition("n")}
                          AND (n:Trait OR n:Preference)
                          AND n.is_active <> false
                        RETURN n.category AS category,
                               n.polarity AS polarity,
                               n.label AS label,
                               n.value AS value,
                               n.key AS key
                        """,
                        **owner.neo4j_props(),
                    )
                )
        except Exception:
            logger.warning(
                "get_profile_text: 查询失败 user=%s", user_id, exc_info=True
            )
            return ""

        groups: dict[str, list[str]] = {name: [] for name in _GROUP_CN}
        for row in rows:
            category = row.get("category") or ""
            text = row.get("label") or row.get("value") or ""
            if not text:
                continue
            group = self._group_of(category, row.get("polarity") or "")
            if group is not None:
                groups[group].append(text)

        lines = [
            f"- **{name}**：{'、'.join(items)}"
            for name, items in groups.items()
            if items
        ]
        return "\n".join(lines)

    def mark_user_inactive(self, user_id: str) -> None:
        """用户下线：User 置 is_active=false，并级联 Trait/Preference 置 is_active=false。"""
        driver = self._get_driver()
        if driver is None:
            return
        try:
            owner = MemoryOwnerKey.parse(user_id)
            props = owner.neo4j_props()
            if owner.owner_type.value == "user":
                match_clause = "MATCH (u:User {id: $user_id})"
            else:
                match_clause = (
                    "MATCH (u:User {admin_user_id: $admin_user_id, agent_id: $agent_id})"
                )
            with driver.session() as session:
                session.run(
                    f"""
                    {match_clause}
                    SET u.is_active = false
                    WITH u
                    OPTIONAL MATCH (u)-[:HAS_TRAIT|HAS_PREFERENCE]->(n)
                    SET n.is_active = false
                    """,
                    **props,
                ).consume()
        except Exception:
            logger.warning(
                "mark_user_inactive: 失败 user=%s", user_id, exc_info=True
            )

    # =========================================================
    # 内部辅助
    # =========================================================

    def _map_category(self, category: str, polarity: str, content: str):
        """把 Episode 的 explicit_category/polarity 映射为 Trait/Preference 描述。

        2026-12-01 补三类（health/relationship/constraint）：此前它们没有映射，
        落进末尾的 `return None, ...` → **静默不进画像**，即使 explicit_category
        已正确写入。这类「新增分类但漏映射表」的缺陷没有任何报错，只能实测发现。
        """
        cleaned = _slug(content)
        if category == "preference" and polarity == "negative":
            return "Preference", f"aversion_{cleaned}", content, "厌恶", "negative"
        if category == "aversion":
            return "Preference", f"aversion_{cleaned}", content, "厌恶", "negative"
        if category == "preference":
            return "Preference", f"pref_{cleaned}", content, "偏好", "positive"
        if category == "habit":
            return "Trait", f"habit_{cleaned}", content, "习惯", "neutral"
        if category == "identity":
            return "Trait", f"identity_{cleaned}", content, "身份", "neutral"
        if category == "capability":
            return "Trait", f"capability_{cleaned}", content, "能力", "neutral"
        if category == "health":
            # 身体事实，落 Trait（不是偏好）；极性保留以便表达「已痊愈/仍有症状」
            return "Trait", f"health_{cleaned}", content, "健康", polarity or "neutral"
        if category == "relationship":
            return "Trait", f"relation_{cleaned}", content, "关系", "neutral"
        if category == "constraint":
            # 业务硬约束与偏好同落 Preference 节点（都影响「该怎么做」），
            # 但 category 记为「约束」，让上游能区分「可商量」与「不可商量」
            return "Preference", f"constraint_{cleaned}", content, "约束", "neutral"
        if category == "goal":
            return "Preference", f"goal_{cleaned}", content, "目标", "goal"
        if category == "meta_instruction":
            return "Preference", f"pref_{cleaned}", content, "偏好", "positive"
        return None, None, None, None, None

    def _upsert_cypher(self, node_type: str, owner: MemoryOwnerKey) -> str:
        rel = "HAS_TRAIT" if node_type == "Trait" else "HAS_PREFERENCE"
        owner_pattern = ", ".join(f"{name}: ${name}" for name in owner.neo4j_props())
        return f"""
        MERGE (n:{node_type} {{key: $key, {owner_pattern}}})
        SET n.label = $label,
            n.category = $category,
            n.polarity = $polarity,
            n.value = $value,
            n.sources = $sources,
            n.episode_count = $episode_count,
            n.promotion_state = $promotion_state,
            n.last_updated_at = $now,
            n.created_at = COALESCE(n.created_at, $now),
            n.is_active = true,
            n.node_id = COALESCE(n.node_id, $node_id)
        WITH n
        MATCH (u:User)
        WHERE {owner.neo4j_filter_condition("u")}
        MERGE (u)-[:{rel}]->(n)
        """

    def _upsert_params(
        self, owner: MemoryOwnerKey, bucket: dict, promotion_state: str = "candidate"
    ) -> dict:
        now = _now_iso()
        return {
            **owner.neo4j_props(),
            "key": bucket["key"],
            "label": bucket["label"],
            "category": bucket["category"],
            "polarity": bucket["polarity"],
            "value": bucket["value"],
            "sources": list(bucket["sources"])[:20],
            "episode_count": bucket["episode_count"],
            "promotion_state": promotion_state,
            "now": now,
            "node_id": f"{bucket['type']}:{owner.to_key()}:{bucket['key']}",
        }

    def _group_of(self, category: str, polarity: str):
        if category in _GROUP_CN:
            return category
        if category == "preference":
            return "厌恶" if polarity == "negative" else "偏好"
        if category == "aversion":
            return "厌恶"
        if category == "habit":
            return "习惯"
        if category == "identity":
            return "身份"
        if category == "goal":
            return "目标"
        if category == "capability":
            return "能力"
        if category == "meta_instruction":
            return "偏好"
        return None
