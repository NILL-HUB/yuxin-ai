"""权威账本写入器（LedgerWriter）。

根据显著性评分决定的写入路径（FULL / SUMMARY / DIARY），将记忆事件以不同
粒度写入 Neo4j 时序知识图谱（TKG）与 PostgreSQL pgvector 向量库。

写入路径:
    - FULL:    完整路径。Episode 节点（要点，hot 层）+ 原文留档 raw_content
                + 全量实体/关系 + 向量（向量内容为要点）
    - SUMMARY: 摘要路径。Episode 节点（摘要，hot 层）+ 前 5 实体/关系 + 向量
    - DIARY:   日记路径。Diary 节点（当天活动一行摘要）+ PG 行，不抽实体、
               不写向量，不参与常规召回，按留存期清理

降级策略:
    - Neo4j 不可用：跳过图写入，仅返回降级标记，向量写入仍可继续
    - pgvector 不可用：跳过向量写入，图写入不受影响

设计参考:
    docs/prd/memory-system/01-data-models-and-write-path.md
    docs/prd/memory-system/02-storage-and-retrieval.md
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from uuid import UUID, uuid4
from typing import Optional
import json

from dataclasses import dataclass
from injector import inject

from internal.context import current_app

from pkg.sqlalchemy import SQLAlchemy
from internal.entity.memory_owner_entity import MemoryOwnerKey, MemoryOwnerKeyError
from internal.model.knowledge import UserMemory
from internal.model.memory_models import ExplicitDetectionResult, MemoryEvent
from internal.service.memory.entity_extractor import (
    is_meaningful_entity_name,
    normalize_entity_name,
)
from internal.service.memory.metrics import MetricsCollector, observe_latency


logger = logging.getLogger(__name__)


def _event_created_from(event, default: str = "memory_system") -> str:
    """来源归一：把事件 metadata 的 source_kind 映射到 user_memory.created_from。

    旧数据/缺省事件仍回退 memory_system，避免读路径按来源过滤时丢历史行。
    """
    try:
        return str((getattr(event, "metadata", None) or {}).get("source_kind") or default)
    except Exception:
        return default


# 投影 metadata 白名单重建时必须透传的字段：多模态原图与来源/时效。
# 2026-11-28 实测断链：FULL/SUMMARY/DIARY 三条写入路径的 payload 都是手写白名单，
# image_urls/image_captions 被静默丢弃 → 命中记忆后拿不到原图（caption 虽进了正文）。
_MEDIA_METADATA_KEYS = (
    "source_kind",
    "fact_confidence",
    "image_urls",
    "image_captions",
    "audio_urls",
    "audio_transcripts",
    "video_urls",
    "video_descriptions",
    "media_asset_ids",
    "message_id",
    "valid_from",
)


def _media_metadata(event) -> dict:
    """从事件 metadata 提取需要跨层透传的多模态/来源字段（仅在有值时）。"""
    meta = getattr(event, "metadata", None) or {}
    out = {}
    for key in _MEDIA_METADATA_KEYS:
        value = meta.get(key)
        if value:
            out[key] = value
    return out


def _is_noise_entity(entity: dict) -> bool:
    """实体是否属于"角色/指代噪音"（对话角色、通用指代、括号注解形态）。

    与 `_merge_entity_node` 的守卫共用同一判定（`is_meaningful_entity_name`）：
    调用方先用它跳过，避免预期内的拒绝走异常路径刷 warning 堆栈；守卫仍在
    节点创建处兜底，保证任何旁路都写不出噪音实体。
    """
    return not is_meaningful_entity_name(normalize_entity_name(entity.get("name", "")))




def _owner_props(owner: Optional[MemoryOwnerKey], fallback_user_id: str) -> dict:
    """Neo4j 归属属性字典（主体级分离）。

    - 有主体键：走 ``MemoryOwnerKey.neo4j_props()``——用户态产出
      ``{"user_id": "<裸 uuid>"}``（与历史硬编码逐字节一致），admin 态产出
      ``{"admin_user_id": ..., "agent_id": ...}``（管理员级写哨兵）。
    - 无主体键（历史调用方 / ``event.user_id`` 非 UUID 的脏值）：回落到
      历史 ``user_id`` 字面量，**保持行为零变化**（不因解析失败而改写归属）。
    """
    if owner is not None:
        return owner.neo4j_props()
    return {"user_id": fallback_user_id}


def _owner_pattern(props: dict) -> str:
    """把归属属性拼成 Cypher 模式片段（``a: $a, b: $b``）。

    用于 MERGE / MATCH 的模式内——归属必须在**模式内**，否则不同主体的同名
    节点会被合并（跨主体污染）。
    """
    return ", ".join(f"{name}: ${name}" for name in props)


def _json_dumps(payload: dict) -> str:
    """将 payload 序列化为 JSON 字符串（供 metadata_ jsonb 列写入）。"""
    try:
        return json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        logger.warning("_json_dumps: payload 序列化失败，使用空对象", exc_info=True)
        return "{}"


# 关系类型白名单：只允许字母数字下划线，防 Cypher 注入
_RELATION_TYPE_RE = re.compile(r"^[A-Za-z0-9_]+$")

# LLM 抽出的关系谓词常为中文（"喜欢""住在"…），直接拼接 Cypher 会被 _RELATION_TYPE_RE
# 拒绝 → 整条关系边丢失（Episode 仍写入，但"谁喜欢什么"这类关系不上图，relations 视图少料）。
# 归一化：已知谓词映射为稳定英文边类型，未知的一律 RELATED_TO（保留语义可查性）。
_RELATION_TYPE_ALIASES: dict[str, str] = {
    "喜欢": "LIKES", "爱": "LIKES", "爱吃": "LIKES", "喜欢吃": "LIKES", "偏好": "PREFERS",
    "讨厌": "DISLIKES", "不喜欢": "DISLIKES", "害怕": "FEARS",
    "住在": "LIVES_IN", "居住": "LIVES_IN", "居住于": "LIVES_IN", "所在地": "LIVES_IN",
    "工作": "WORKS_AT", "就职于": "WORKS_AT", "任职于": "WORKS_AT",
    "认识": "KNOWS", "朋友": "KNOWS", "同事": "WORKS_WITH", "家人": "FAMILY_OF",
    "拥有": "OWNS", "养": "OWNS", "有": "HAS", "掌握": "KNOWS_HOW_TO", "擅长": "GOOD_AT",
    "想要": "WANTS", "计划": "PLANS", "目标": "AIMS_FOR", "属于": "BELONGS_TO",
}


def normalize_relation_type(raw: str) -> str:
    """把关系谓词归一化为合法边类型（仅 [A-Za-z0-9_]）。

    命中别名表 → 映射值；已是合法英文类型 → 原样大写；其余 → RELATED_TO。
    """
    text = str(raw or "").strip()
    if text and _RELATION_TYPE_RE.match(text):
        return text.upper()
    if text in _RELATION_TYPE_ALIASES:
        return _RELATION_TYPE_ALIASES[text]
    for key, mapped in _RELATION_TYPE_ALIASES.items():
        if key in text:
            return mapped
    return "RELATED_TO"


# Agent curated 记忆的 memory_type → 画像显式类别。
# 只有带 explicit_category 的 Episode 会被 ProfileGraphService 纳入画像；
# episode 不在映射内——Agent 的普通记录不应被当成「用户陈述」污染画像。
_CURATED_EXPLICIT_CATEGORY = {
    "preference": "preference",
    "aversion": "aversion",
    "habit": "habit",
    "identity": "identity",
    "goal": "goal",
    "capability": "capability",
}


def resolve_curated_explicit_category(
    memory_type: Optional[str], metadata: Optional[dict] = None
) -> Optional[str]:
    """解析 curated 记忆的显式类别（metadata 显式值优先于 memory_type 映射）。"""
    override = str((metadata or {}).get("explicit_category") or "").strip()
    if override:
        return override
    return _CURATED_EXPLICIT_CATEGORY.get(str(memory_type or "").strip())


def touch_memory_access(
    driver,
    owner_key: str,
    node_ids: list[str],
) -> int:
    """批量回写访问反馈（节点计数 + Episode/Diary 出边强化）。

    供检索层在返回最终结果后调用；只更新属于该主体且命中的节点。
    调用方负责吞异常——访问反馈失败绝不能影响召回。

    **为什么必须同时刷新边**：赫布衰减按边的 ``last_accessed_at`` 计算权重，
    而历史上检索只回写节点、从不刷新边——于是每条边都从创建时刻起**单调衰减**，
    与是否被使用无关，最终全库降级为 cold、BM25 通道静默失效。这里把
    「召回即强化」补到边上，让用过的记忆在下一轮巩固里保持 hot/warm（用进废退）。

    Returns:
        实际命中的节点数；驱动不可用时返回 0。
    """
    ids = [str(i) for i in (node_ids or []) if i]
    if not ids or driver is None:
        return 0
    owner = MemoryOwnerKey.parse(owner_key)
    now = datetime.now(UTC).isoformat()
    # 节点 node_id 有 MemoryNode 索引（neo4j_extension），不要再用 `OR n.id` ——
    # OR 会让计划器放弃索引，退化为全图扫描。
    node_cypher = f"""
    MATCH (n:MemoryNode)
    WHERE n.node_id IN $node_ids
      AND {owner.neo4j_filter_condition("n")}
    SET n.access_count = coalesce(n.access_count, 0) + 1,
        n.last_accessed = $now
    RETURN count(n) AS touched
    """
    # 只强化 Episode/Diary 的出边：Entity 的出边跨记忆共享，单次召回的实体
    # 不能把「引用该实体的所有记忆」整体续命（那会变成事实上的永不遗忘）。
    edge_cypher = f"""
    MATCH (s:Episode)-[r]->()
    WHERE s.node_id IN $node_ids
      AND {owner.neo4j_filter_condition("s")}
      AND coalesce(r.is_active, true) <> false
    SET r.last_accessed_at = $now,
        r.access_count = coalesce(r.access_count, 0) + 1
    RETURN count(r) AS touched
    UNION ALL
    MATCH (s:Diary)-[r]->()
    WHERE s.node_id IN $node_ids
      AND {owner.neo4j_filter_condition("s")}
      AND coalesce(r.is_active, true) <> false
    SET r.last_accessed_at = $now,
        r.access_count = coalesce(r.access_count, 0) + 1
    RETURN count(r) AS touched
    """
    with driver.session() as session:
        record = session.run(
            node_cypher,
            node_ids=ids,
            now=now,
            **owner.neo4j_props(),
        ).single()
        session.run(
            edge_cypher,
            node_ids=ids,
            now=now,
            **owner.neo4j_props(),
        ).consume()
    if not record:
        return 0
    return int(record.get("touched", 0) or 0)


@inject
@dataclass
class LedgerWriter:
    """权威账本写入总控。

    依赖注入:
        db: SQLAlchemy 实例（同步 session），用于 user_memory 表（pgvector）写入
        Neo4j 驱动通过 ``current_app.extensions['neo4j']`` 或 ``get_driver()`` 获取，
        不在构造函数注入，便于在驱动不可用时优雅降级。
    """

    db: SQLAlchemy

    # =========================================================
    # 三条写入路径
    # =========================================================

    def write_full_path(
        self,
        event: MemoryEvent,
        entities: list[dict],
        relations: list[dict],
        embedding: list[float],
        explicit_detection: Optional[ExplicitDetectionResult] = None,
        owner_key: Optional[MemoryOwnerKey] = None,
        summary: Optional[str] = None,
        salience_score: Optional[float] = None,
        importance: str = "normal",
        retention: str = "normal",
        salience_source: Optional[str] = None,
    ) -> dict:
        """完整写入路径：**要点**（summary）+ 原文留档 + 实体、关系与向量。

        Args:
            event: 原始记忆事件
            entities: 实体列表，每项 ``{"name", "type", "summary"}``
            relations: 关系列表，每项 ``{"subject", "relation", "object"}``
            embedding: 事件内容的嵌入向量（1536 维）
            explicit_detection: 显式陈述检测结果（可选），携带 explicit_* 属性
                与 subject 实体种子。非空时：
                - 将 explicit_category/polarity/subject 写入 Episode 节点属性
                - 将 subject 作为实体种子注入 entities 列表头部
                - 根据 predicate/object 补充三元组关系
            owner_key: 可选主体键（P3c-1）。为空时按历史语义用 ``event.user_id``
                作 ``user_id``（用户态行为零变化）；admin 主体传入
                ``MemoryOwnerKey.for_admin(...)`` 以写 ``admin_user_id`` [+ ``agent_id``]
            summary: 提炼后的要点（2026-10-20）。召回与向量都用它；原文写入
                ``raw_content`` 属性仅供审计/追溯，不参与召回。
            salience_score: 杏仁核显著性评分（0-1），写入节点与投影供召回加权。

        Returns:
            ``{episode_node_id, entity_count, edge_count, vector_id}``；
            若 Neo4j 不可用，``episode_node_id`` 为 None 且 ``error="neo4j_unavailable"``。
        """
        with observe_latency(lambda s: MetricsCollector.record_write(s)):
            return self._write_full_path_impl(
                event,
                entities,
                relations,
                embedding,
                explicit_detection,
                owner_key,
                summary,
                salience_score,
                importance,
                retention,
                salience_source,
            )

    def _write_full_path_impl(
        self,
        event: MemoryEvent,
        entities: list[dict],
        relations: list[dict],
        embedding: list[float],
        explicit_detection: Optional[ExplicitDetectionResult] = None,
        owner_key: Optional[MemoryOwnerKey] = None,
        summary: Optional[str] = None,
        salience_score: Optional[float] = None,
        importance: str = "normal",
        retention: str = "normal",
        salience_source: Optional[str] = None,
    ) -> dict:
        """write_full_path 的原始实现。"""
        # 敏感度分级：机密记忆（身份证/手机号/银行卡/密码/验证码/密钥）**照常存储**，
        # 但召回默认不注入，需用户在对话中明确确认后才读取（sensitivity 模块 + 
        # MemoryRetriever.retrieve_for_chat）。普通记忆的召回不需要任何确认。
        from internal.service.memory.sensitivity import classify as classify_sensitivity

        sensitivity, sensitivity_types = classify_sensitivity(event.content)
        now = datetime.now(UTC)
        driver = self._get_driver()

        # 显式陈述实体种子注入：将 subject 作为实体种子插入 entities 头部
        merged_entities = list(entities or [])
        if explicit_detection and explicit_detection.is_explicit and explicit_detection.subject:
            seed_entity = {
                "name": explicit_detection.subject,
                "type": explicit_detection.category.value if explicit_detection.category else "explicit_subject",
                "summary": f"显式陈述主体：{explicit_detection.predicate or ''}",
            }
            # 避免重复
            existing_names = {e.get("name") for e in merged_entities if e.get("name")}
            if seed_entity["name"] not in existing_names:
                merged_entities.insert(0, seed_entity)

        # 显式陈述三元组关系补充：subject -> predicate -> object
        merged_relations = list(relations or [])
        if (
            explicit_detection
            and explicit_detection.is_explicit
            and explicit_detection.subject
            and explicit_detection.predicate
        ):
            # 若有 object，构建完整三元组；否则 subject -> predicate -> "user"
            obj_name = explicit_detection.object or "user"
            seed_relation = {
                "subject": explicit_detection.subject,
                "relation": explicit_detection.predicate.upper().replace(" ", "_"),
                "object": obj_name,
            }
            merged_relations.append(seed_relation)

        episode_node_id: Optional[str] = None
        entity_count = 0
        edge_count = 0

        if driver is None:
            logger.warning(
                "write_full_path: Neo4j 不可用，降级跳过图写入 event_id=%s",
                event.event_id,
            )
        else:
            try:
                # 1. 创建 Episode 节点（**要点**为内容，原文进 raw_content 留档）
                points = summary or event.content[:200]
                episode_extra_props = {
                    "raw_content": event.content,
                    "importance": importance,
                    "retention": retention,
                }
                if salience_score is not None:
                    episode_extra_props["salience_score"] = float(salience_score)
                if salience_source:
                    episode_extra_props["salience_source"] = salience_source
                episode_node_id = self._create_episode_node(
                    driver, event, now, owner=owner_key,
                    content_override=points,
                    explicit_detection=explicit_detection,
                    sensitivity=sensitivity,
                    sensitivity_types=sensitivity_types,
                    extra_props=episode_extra_props,
                )

                # 2. 合并实体并建立 Episode -> Entity 的 CONTAINS 边
                entity_id_map: dict[str, str] = {}
                for ent in merged_entities:
                    if _is_noise_entity(ent):
                        continue
                    try:
                        eid = self._merge_entity_node(
                            driver, ent, now, owner=owner_key,
                            fallback_user_id=event.user_id,
                        )
                    except Exception:
                        logger.warning(
                            "write_full_path: 合并实体失败 name=%s",
                            ent.get("name"),
                            exc_info=True,
                        )
                        continue
                    name = ent.get("name", "")
                    if name and eid:
                        entity_id_map[name] = eid
                        entity_count += 1
                        try:
                            self._create_edge(
                                driver,
                                source_id=episode_node_id,
                                target_id=eid,
                                relation_type="CONTAINS",
                                t_valid_at=now,
                            )
                            edge_count += 1
                        except Exception:
                            logger.warning(
                                "write_full_path: CONTAINS 边创建失败 episode=%s entity=%s",
                                episode_node_id,
                                eid,
                                exc_info=True,
                            )

                # 3. 处理三元组关系：subject -> object
                for rel in merged_relations:
                    subj_name = rel.get("subject")
                    obj_name = rel.get("object")
                    rel_type = rel.get("relation")
                    if not subj_name or not obj_name or not rel_type:
                        continue

                    subj_id = entity_id_map.get(subj_name)
                    obj_id = entity_id_map.get(obj_name)
                    # 若实体未在 entities 列表中，则补建（噪音名同样跳过，
                    # 否则"关系里出现过的角色词"会绕过实体列表的过滤）
                    if not subj_id and not _is_noise_entity({"name": subj_name}):
                        try:
                            subj_id = self._merge_entity_node(
                                driver,
                                {"name": subj_name, "type": "unknown", "summary": ""},
                                now,
                                owner=owner_key,
                                fallback_user_id=event.user_id,
                            )
                            entity_id_map[subj_name] = subj_id
                            entity_count += 1
                        except Exception:
                            logger.warning(
                                "write_full_path: 补建主体实体失败 name=%s",
                                subj_name,
                                exc_info=True,
                            )
                            continue
                    if not obj_id and not _is_noise_entity({"name": obj_name}):
                        try:
                            obj_id = self._merge_entity_node(
                                driver,
                                {"name": obj_name, "type": "unknown", "summary": ""},
                                now,
                                owner=owner_key,
                                fallback_user_id=event.user_id,
                            )
                            entity_id_map[obj_name] = obj_id
                            entity_count += 1
                        except Exception:
                            logger.warning(
                                "write_full_path: 补建客体实体失败 name=%s",
                                obj_name,
                                exc_info=True,
                            )
                            continue

                    try:
                        self._create_edge(
                            driver,
                            source_id=subj_id,
                            target_id=obj_id,
                            relation_type=rel_type,
                            t_valid_at=now,
                        )
                        edge_count += 1
                    except Exception:
                        logger.warning(
                            "write_full_path: 关系边创建失败 %s-%s->%s",
                            subj_name,
                            rel_type,
                            obj_name,
                            exc_info=True,
                        )
            except Exception:
                logger.exception(
                    "write_full_path: 图写入整体异常 event_id=%s", event.event_id
                )
                episode_node_id = episode_node_id or None

        # 4. 写入 pgvector 向量（携带 explicit_* 属性）
        #    键值互补不变式：仅当 Episode 图节点创建成功后才写投影行。
        #    图写入失败/不可用时跳过向量写入（vector_id=None + 补偿标记），
        #    绝不用随机 id 兜底——那正是 A 类悬空投影孤儿的根源。
        vector_id = None
        if episode_node_id:
            vector_payload = {
                # 召回与相似度都基于**要点**；原文另存（不参与检索）
                "content": summary or event.content[:200],
                "raw_content": event.content,
                "event_type": "episode",
                "tier": "hot",
                "timestamp": now.isoformat(),
                "user_id": event.user_id,
                "node_id": episode_node_id,
                "session_id": event.session_id,
                "source": event.source.value if event.source else None,
                "event_id": str(event.event_id),
                "created_from": _event_created_from(event),
                "sensitivity": sensitivity,
                "sensitivity_types": list(sensitivity_types or []),
                "importance": importance,
                "retention": retention,
                # 多模态/来源字段不能丢：命中记忆后要能回显原图、按来源置信加权
                **_media_metadata(event),
            }
            if salience_score is not None:
                vector_payload["salience_score"] = float(salience_score)
            if salience_source:
                vector_payload["salience_source"] = salience_source
            if explicit_detection and explicit_detection.is_explicit:
                vector_payload["explicit_category"] = (
                    explicit_detection.category.value if explicit_detection.category else None
                )
                vector_payload["explicit_polarity"] = explicit_detection.polarity.value
                vector_payload["explicit_subject"] = explicit_detection.subject
            vector_id = self._upsert_vector(
                point_id=episode_node_id,
                vector=embedding,
                payload=vector_payload,
                owner_key=owner_key,
            )
        else:
            # 图写入失败或 Neo4j 不可用：记补偿标记，供对账/B 类补齐
            logger.warning(
                "write_full_path: Episode 图节点未创建（Neo4j 不可用或异常），"
                "跳过 pgvector 投影写入 event_id=%s 待补偿",
                event.event_id,
            )
            vector_id = None

        result = {
            "memory_id": episode_node_id,
            "episode_node_id": episode_node_id,
            "entity_count": entity_count,
            "edge_count": edge_count,
            "vector_id": vector_id,
            "write_compensated": episode_node_id is None,
        }
        if driver is None:
            result["error"] = "neo4j_unavailable"
        return result

    def write_summary_path(
        self,
        event: MemoryEvent,
        summary: str,
        entities: list[dict],
        relations: list[dict],
        embedding: list[float],
        owner_key: Optional[MemoryOwnerKey] = None,
        salience_score: Optional[float] = None,
        importance: str = "normal",
        retention: str = "normal",
        salience_source: Optional[str] = None,
    ) -> dict:
        """摘要写入路径：仅写入摘要内容与前 5 个实体/关系。

        Args:
            event: 原始记忆事件
            summary: LLM 生成的摘要文本
            entities: 实体列表（仅处理前 5 个）
            relations: 关系列表（仅处理前 5 个）
            embedding: 摘要内容的嵌入向量
            owner_key: 可选主体键（P3c-1）；为空时按历史语义用 ``event.user_id``
            salience_score: 显著性评分（0-1），写入节点与投影供召回加权

        Returns:
            写入结果摘要字典
        """
        with observe_latency(lambda s: MetricsCollector.record_write(s)):
            return self._write_summary_path_impl(
                event,
                summary,
                entities,
                relations,
                embedding,
                owner_key,
                salience_score,
                importance,
                retention,
                salience_source,
            )

    def _write_summary_path_impl(
        self,
        event: MemoryEvent,
        summary: str,
        entities: list[dict],
        relations: list[dict],
        embedding: list[float],
        owner_key: Optional[MemoryOwnerKey] = None,
        salience_score: Optional[float] = None,
        importance: str = "normal",
        retention: str = "normal",
        salience_source: Optional[str] = None,
    ) -> dict:
        """write_summary_path 的原始实现。"""
        now = datetime.now(UTC)
        driver = self._get_driver()

        episode_node_id: Optional[str] = None
        entity_count = 0
        edge_count = 0

        if driver is None:
            logger.warning(
                "write_summary_path: Neo4j 不可用，降级跳过图写入 event_id=%s",
                event.event_id,
            )
        else:
            try:
                # 1. 创建 Episode 节点（摘要内容，hot 层）
                summary_extra_props = {
                    "importance": importance,
                    "retention": retention,
                    # 原文留档（2026-11-07）：SUMMARY 路径的 content 是「提优后的
                    # 可检索表述」，原文放 raw_content 仅供审计/追溯，不参与召回、
                    # 不进向量。提优不得失真，原文必须可回查。
                    "raw_content": event.content,
                }
                if salience_score is not None:
                    summary_extra_props["salience_score"] = float(salience_score)
                if salience_source:
                    summary_extra_props["salience_source"] = salience_source
                episode_node_id = self._create_episode_node(
                    driver,
                    event,
                    now,
                    owner=owner_key,
                    content_override=summary,
                    extra_props=summary_extra_props,
                )

                # 2. 仅处理前 5 个实体与关系
                top_entities = (entities or [])[:5]
                top_relations = (relations or [])[:5]

                entity_id_map: dict[str, str] = {}
                for ent in top_entities:
                    if _is_noise_entity(ent):
                        continue
                    try:
                        eid = self._merge_entity_node(
                            driver, ent, now, owner=owner_key,
                            fallback_user_id=event.user_id,
                        )
                    except Exception:
                        logger.warning(
                            "write_summary_path: 合并实体失败 name=%s",
                            ent.get("name"),
                            exc_info=True,
                        )
                        continue
                    name = ent.get("name", "")
                    if name and eid:
                        entity_id_map[name] = eid
                        entity_count += 1
                        try:
                            self._create_edge(
                                driver,
                                source_id=episode_node_id,
                                target_id=eid,
                                relation_type="CONTAINS",
                                t_valid_at=now,
                            )
                            edge_count += 1
                        except Exception:
                            logger.warning(
                                "write_summary_path: CONTAINS 边创建失败 episode=%s entity=%s",
                                episode_node_id,
                                eid,
                                exc_info=True,
                            )

                for rel in top_relations:
                    subj_name = rel.get("subject")
                    obj_name = rel.get("object")
                    rel_type = rel.get("relation")
                    if not subj_name or not obj_name or not rel_type:
                        continue

                    subj_id = entity_id_map.get(subj_name)
                    obj_id = entity_id_map.get(obj_name)
                    if not subj_id or not obj_id:
                        # 摘要路径不补建缺失实体，保持轻量
                        continue

                    try:
                        self._create_edge(
                            driver,
                            source_id=subj_id,
                            target_id=obj_id,
                            relation_type=rel_type,
                            t_valid_at=now,
                        )
                        edge_count += 1
                    except Exception:
                        logger.warning(
                            "write_summary_path: 关系边创建失败 %s-%s->%s",
                            subj_name,
                            rel_type,
                            obj_name,
                            exc_info=True,
                        )
            except Exception:
                logger.exception(
                    "write_summary_path: 图写入整体异常 event_id=%s", event.event_id
                )

        # 3. 写入 pgvector 向量（warm 标记）
        #    键值互补不变式：仅当 Episode 图节点创建成功后才写投影行。
        vector_id = None
        from internal.service.memory.sensitivity import classify as classify_sensitivity

        sensitivity, sensitivity_types = classify_sensitivity(summary or event.content)
        if episode_node_id:
            vector_id = self._upsert_vector(
                point_id=episode_node_id,
                vector=embedding,
                payload={
                    "content": summary,
                    # 图节点写 memory_type='episode'，PG 必须同名（见 _create_episode_node 注释）
                    "event_type": "episode",
                    "tier": "warm",
                    "timestamp": now.isoformat(),
                    "user_id": event.user_id,
                    "node_id": episode_node_id,
                    "session_id": event.session_id,
                    "source": event.source.value if event.source else None,
                    "event_id": str(event.event_id),
                    "created_from": _event_created_from(event),
                    "sensitivity": sensitivity,
                    "sensitivity_types": list(sensitivity_types or []),
                    **(
                        {"salience_score": float(salience_score)}
                        if salience_score is not None
                        else {}
                    ),
                    "importance": importance,
                    "retention": retention,
                    **(
                        {"salience_source": salience_source}
                        if salience_source
                        else {}
                    ),
                    **_media_metadata(event),
                },
                owner_key=owner_key,
            )
        else:
            # 图写入失败或 Neo4j 不可用：记补偿标记，供对账/B 类补齐
            logger.warning(
                "write_summary_path: Episode 图节点未创建（Neo4j 不可用或异常），"
                "跳过 pgvector 投影写入 event_id=%s 待补偿",
                event.event_id,
            )
            vector_id = None

        result = {
            "memory_id": episode_node_id,
            "episode_node_id": episode_node_id,
            "entity_count": entity_count,
            "edge_count": edge_count,
            "vector_id": vector_id,
            "write_compensated": episode_node_id is None,
        }
        if driver is None:
            result["error"] = "neo4j_unavailable"
        return result

    def write_diary_path(
        self,
        *,
        event: MemoryEvent,
        content: str,
        owner_key: Optional[MemoryOwnerKey] = None,
        digest_kind: str = "raw",
        period_start: Optional[str] = None,
        period_end: Optional[str] = None,
        source_ids: Optional[list[str]] = None,
        retention: str = "normal",
        day: Optional[str] = None,
        salience_score: Optional[float] = None,
        embedding: Optional[list[float]] = None,
    ) -> dict:
        """日记路径（2026-10-19）：记录「今天用户干了什么」。

        与 Episode 的区别（这也是用户要求的双维度）：
        - 不抽取实体/关系（无 LLM）→ 成本低；
        - 图节点用独立标签 ``Diary``（``memory_type='diary'``），`episodes` 视图
          只认 ``Episode``，因此**不会被常规事实视图命中**；只能由
          「近期日记补召」（`retriever._append_diary_recall`，时间窗内）与时间线读取；
        - 只按时间读（`day` / `period_start`），按 ``digest_kind`` 分层保留：
          raw 流水、daily/weekly/monthly 摘要；monthly 用 ``retention='permanent'``。

        ``embedding``（2026-11-10 起）：为「当天说的、换说法追问也要能召回」补上
        向量。此前日记明确不生成向量，导致用户当天说的事第二天换说法问就召不回
        （实测三条口语 probe 全 miss）。向量写入复用 ``upsert_memory_projection``
        的幂等投影，与其它记忆同一套分表逻辑。

        PG 与图使用**同一类型名** `diary`（历史缺陷：同一条记录两套类型）。
        """
        with observe_latency(lambda s: MetricsCollector.record_write(s)):
            result = self._write_diary_path_impl(
                event,
                content,
                owner_key,
                digest_kind=digest_kind,
                period_start=period_start,
                period_end=period_end,
                source_ids=source_ids,
                retention=retention,
                day=day,
                salience_score=salience_score,
            )
            # 向量投影（2026-11-10）：日记行已落库后再写向量，复用幂等投影
            # （按 embedding_node_id 查重 → 复用已有 user_memory 行，只补向量分表）。
            # 放在公开方法里而不是 impl 内：impl 只负责落库（PG + 图节点），
            # 投影编排归编排——这样也可以在不连库的情况下测到「有 embedding 就写」。
            # 失败只记日志：日记本身已可用（时间线/字面召回），不能因向量失败回滚它。
            if embedding:
                try:
                    self.upsert_memory_projection(
                        point_id=str(result.get("memory_id") or ""),
                        content=content,
                        memory_type="diary",
                        vector=embedding,
                        owner_key=owner_key or MemoryOwnerKey.for_user(event.user_id),
                        metadata={
                            "day": result.get("day") or day,
                            "digest_kind": result.get("digest_kind") or digest_kind,
                            "period_start": result.get("period_start") or period_start,
                            "period_end": result.get("period_end") or period_end,
                            "created_from": _event_created_from(event),
                            "owner": (owner_key or MemoryOwnerKey.for_user(event.user_id)).to_key(),
                            **_media_metadata(event),
                        },
                    )
                except Exception:
                    logger.warning(
                        "write_diary_path: 日记向量写入失败（日记本身已落库）", exc_info=True
                    )
            return result

    def _write_diary_path_impl(
        self,
        event: MemoryEvent,
        content: str,
        owner_key: Optional[MemoryOwnerKey] = None,
        *,
        digest_kind: str = "raw",
        period_start: Optional[str] = None,
        period_end: Optional[str] = None,
        source_ids: Optional[list[str]] = None,
        retention: str = "normal",
        day: Optional[str] = None,
        salience_score: Optional[float] = None,
    ) -> dict:
        now = datetime.now(UTC)
        day = day or now.strftime("%Y-%m-%d")
        period_start = period_start or day
        period_end = period_end or day
        node_id: Optional[str] = None
        driver = self._get_driver()
        if driver is None:
            logger.warning("write_diary_path: Neo4j 不可用，仅落 PG 日记 event_id=%s", event.event_id)
        else:
            try:
                node_id = self._create_episode_node(
                    driver,
                    event,
                    now,
                    owner=owner_key,
                    content_override=content,
                    node_label="Diary",
                    memory_type="diary",
                    extra_props={
                        "day": day,
                        "digest_kind": digest_kind,
                        "period_start": period_start,
                        "period_end": period_end,
                        "source_ids": list(source_ids or []),
                        "retention": retention,
                        **(
                            {"salience_score": float(salience_score)}
                            if salience_score is not None
                            else {}
                        ),
                    },
                )
            except Exception:
                logger.warning("write_diary_path: 创建 Diary 节点失败，仅落 PG", exc_info=True)

        memory_id = str(uuid4())
        try:
            owner_key_obj = owner_key or MemoryOwnerKey.for_user(event.user_id)
            payload = {
                "event_type": "diary",
                "tier": "hot",
                "timestamp": now.isoformat(),
                "day": day,
                "digest_kind": digest_kind,
                "period_start": period_start,
                "period_end": period_end,
                "source_ids": list(source_ids or []),
                "retention": retention,
                **(
                    {"salience_score": float(salience_score)}
                    if salience_score is not None
                    else {}
                ),
                "content": content,
                "node_id": node_id or "",
                "session_id": event.session_id,
                "source": event.source.value if event.source else None,
                "event_id": str(event.event_id),
                "created_from": _event_created_from(event),
                "owner": owner_key_obj.to_key(),
                **_media_metadata(event),
            }
            row = UserMemory(
                id=memory_id,
                owner_account_id=owner_key_obj.owner_account_id,
                **{
                    k: v
                    for k, v in owner_key_obj.pg_kwargs().items()
                    if k != "owner_account_id"
                },
                memory_type="diary",
                content=content,
                embedding_node_id=node_id or "",
                scope="user_memory",
                created_from=_event_created_from(event),
                metadata_=payload,
            )
            self.db.session.add(row)
            self.db.session.flush()
            # **必须显式提交**：调用方（对话后的后台线程）用 app_session_scope()，
            # 该上下文只负责归还 session、**不会替你提交事务**——只 flush 的话
            # 会话退出时整个事务被回滚，表现为"日记写了但库里没有"（2026-10-19 实测）。
            self.db.session.commit()
        except Exception:
            logger.warning("write_diary_path: PG 日记落库失败", exc_info=True)
            self.db.session.rollback()
            raise

        # 两路径统一口径：memory_id 一律是**图节点 id**（UUID）；projection_id
        # 才是 user_memory 行 id（历史调用方若依赖行 id 可继续读它）。
        return {
            "memory_id": node_id or memory_id,
            "diary_node_id": node_id,
            "projection_id": memory_id,
            "day": day,
            "digest_kind": digest_kind,
            "period_start": period_start,
            "period_end": period_end,
        }

    def reconsolidate_cold_nodes(self, owner_key: str, node_ids: list[str]) -> int:
        """冷层命中后「再巩固」：升回热层并强化显著性。

        人脑回忆不是只读：被线索重新提取的记忆会重新变得可及。这里把 cold 节点
        升到 hot、刷新访问时间、做一次小幅显著性提升（上限 1.0），并同步 PG
        投影的 storage_tier，保证后续常规召回可命中。

        失败只记日志，不影响召回。
        """
        ids = [str(i) for i in (node_ids or []) if i]
        if not ids:
            return 0
        driver = self._get_driver()
        if driver is None:
            return 0
        owner = MemoryOwnerKey.parse(owner_key)
        now = datetime.now(UTC).isoformat()
        cypher = f"""
        MATCH (n)
        WHERE n.node_id IN $node_ids
          AND (n:Episode OR n:Diary)
          AND {owner.neo4j_filter_condition("n")}
          AND coalesce(n.storage_tier, 'hot') = 'cold'
        SET n.storage_tier = 'hot',
            n.last_accessed = $now,
            n.access_count = coalesce(n.access_count, 0) + 1,
            n.reconsolidated_at = $now,
            n.salience_score = CASE
                WHEN n.salience_score IS NULL THEN 0.5
                WHEN n.salience_score + 0.1 > 1.0 THEN 1.0
                ELSE n.salience_score + 0.1
            END
        RETURN count(n) AS promoted
        """
        promoted = 0
        try:
            with driver.session() as session:
                record = session.run(
                    cypher,
                    node_ids=ids,
                    now=now,
                    **owner.neo4j_props(),
                ).single()
                promoted = int((record or {}).get("promoted") or 0)
        except Exception:
            logger.warning("reconsolidate_cold_nodes: 图更新失败", exc_info=True)
            return 0

        if promoted:
            try:
                from sqlalchemy import text

                self.db.session.execute(
                    text(
                        "UPDATE user_memory "
                        "SET metadata = jsonb_set("
                        "coalesce(metadata, '{}'::jsonb), "
                        "'{storage_tier}', to_jsonb(CAST('hot' AS text)), true) "
                        "WHERE embedding_node_id = ANY(:ids)"
                    ),
                    {"ids": ids},
                )
                self.db.session.commit()
            except Exception:
                self.db.session.rollback()
                logger.warning("reconsolidate_cold_nodes: PG 镜像失败", exc_info=True)
        return promoted

    # =========================================================
    # Neo4j 内部方法

    def _create_episode_node(
        self,
        driver,
        event: MemoryEvent,
        now: datetime,
        owner: Optional[MemoryOwnerKey] = None,
        content_override: Optional[str] = None,
        explicit_detection: Optional[ExplicitDetectionResult] = None,
        sensitivity: str = "normal",
        sensitivity_types: Optional[list[str]] = None,
        node_label: str = "Episode",
        memory_type: str = "episode",
        extra_props: Optional[dict] = None,
    ) -> str:
        """创建 Episode **或 Diary** 节点并返回其 node_id。

        Args:
            driver: Neo4j 驱动
            event: 记忆事件
            now: 当前时间戳
            owner: 可选主体键；为空时按历史语义写 ``user_id = event.user_id``
            content_override: 非空时用其替代 ``event.content``（摘要路径用）
            explicit_detection: 显式陈述检测结果（可选），非空且 is_explicit 时
                将 explicit_category/polarity/subject 写入节点属性
            node_label / memory_type: 日记路径传 ``Diary`` / ``diary``——**图与 PG
                的类型必须同名**（历史缺陷：摘要路径 PG 写 episode_summary、图恒写
                episode，同一记录两套身份，召回结果取决于走哪条通道）
            extra_props: 追加属性（日记的 ``day`` 等）

        Returns:
            新建 Episode 节点的 node_id（uuid4 字符串）
        """
        node_id = str(uuid4())
        content = content_override if content_override is not None else event.content
        # summary 取 content 前 300 字符。
        #
        # 2026-12-01 从 200 提到 300：摘要提示词允许「对象多时超过 5 条」
        # （如一口气说清五口人的情况，约 200–280 字）。若仍截断到 200，
        # 最后一个对象的信息会被静默切掉——用户明明说了却记不住。
        # 这里只影响图节点的 summary 展示字段，content 完整保留。
        summary = content[:300] if content else ""

        # 显式陈述属性
        explicit_category = None
        explicit_polarity = None
        explicit_subject = None
        if explicit_detection and explicit_detection.is_explicit:
            explicit_category = (
                explicit_detection.category.value if explicit_detection.category else None
            )
            explicit_polarity = explicit_detection.polarity.value
            explicit_subject = explicit_detection.subject

        # 标签/类型来自代码内常量（非用户输入），仍做白名单校验防止误传
        if node_label not in {"Episode", "Diary"} or memory_type not in {"episode", "diary"}:
            raise ValueError(f"非法的记忆节点类型: {node_label}/{memory_type}")
        cypher = f"""
        CREATE (e:{node_label}:MemoryNode {{
            node_id: $node_id,
            id: $node_id,
            content: $content,
            summary: $summary,
            source: $source,
            tier: 'hot',
            storage_tier: 'hot',
            weight: 1.0,
            memory_type: $memory_type,
            created_at: $now,
            updated_at: $now,
            last_accessed: $now,
            access_count: 0,
            is_active: true,
            session_id: $session_id,
            explicit_category: $explicit_category,
            explicit_polarity: $explicit_polarity,
            explicit_subject: $explicit_subject,
            sensitivity: $sensitivity,
            sensitivity_types: $sensitivity_types
        }})
        SET e += $owner_props
        SET e += $extra_props
        RETURN e.node_id AS node_id
        """
        params = {
            "node_id": node_id,
            "content": content,
            "summary": summary,
            "source": event.source.value if event.source else None,
            "now": now.isoformat(),
            "owner_props": _owner_props(owner, event.user_id),
            "session_id": event.session_id,
            "explicit_category": explicit_category,
            "explicit_polarity": explicit_polarity,
            "explicit_subject": explicit_subject,
            "sensitivity": sensitivity,
            "sensitivity_types": list(sensitivity_types or []),
            "memory_type": memory_type,
            "extra_props": dict(extra_props or {}),
        }

        with driver.session() as session:
            result = session.run(cypher, params)
            record = result.single()

        if record is None:
            logger.warning("_create_episode_node: 未返回记录，使用本地 node_id")
            return node_id
        return record["node_id"] or node_id

    def _merge_entity_node(
        self,
        driver,
        entity: dict,
        now: datetime,
        owner: Optional[MemoryOwnerKey] = None,
        fallback_user_id: str = "",
    ) -> str:
        """合并（MERGE）实体节点，返回其 node_id。

        已存在则更新 ``last_accessed`` 与 ``access_count``，否则新建。

        Args:
            driver: Neo4j 驱动
            entity: ``{"name", "type", "summary"}``
            now: 当前时间戳
            owner: 可选主体键；为空时按历史语义用 ``fallback_user_id`` 作 ``user_id``
            fallback_user_id: 无主体键时的历史 ``user_id`` 字面量

        Returns:
            实体节点的 node_id

        Raises:
            ValueError: 实体名为空，或名字是**对话角色/指代噪音**（如 `user`、
                `Assistant`、`我（Assistant）`）。

                为什么在节点创建处再挡一次：抽取器出口已做归一与去噪，但实体
                节点还有一条旁路——关系补建（三元组引用了未出现在实体列表里的
                主体/客体时按名字补建节点）。把守卫放在**唯一必经点**（此处）
                才能保证任何路径都不会写出噪音实体；判定仍复用抽取器的同一
                实现，不另立标准。
        """
        name = normalize_entity_name(entity.get("name", ""))
        if not name:
            raise ValueError("entity.name 不能为空")
        if not is_meaningful_entity_name(name):
            raise ValueError(f"实体名无记忆价值，跳过写入: {name!r}")

        node_id = str(uuid4())
        props = _owner_props(owner, fallback_user_id)
        cypher = f"""
        MERGE (e:Entity:MemoryNode {{name: $name, {_owner_pattern(props)}}})
        ON CREATE SET e.node_id = $node_id,
                      e.id = $node_id,
                      e.type = $type,
                      e.summary = $summary,
                      e.tier = 'hot',
                      e.storage_tier = 'hot',
                      e.weight = 1.0,
                      e.memory_type = 'entity',
                      e.created_at = $now,
                      e.updated_at = $now,
                      e.last_accessed = $now,
                      e.access_count = 0,
                      e.is_active = true
        // ON MATCH 必须回填缺失字段：ON CREATE 只写一次，若首次抽取的
        // summary 为空 / type 缺失（LLM 抽取失败或只给了 name），该实体就会
        // 永久停留在空值——历史上 785 个实体节点里 34 个 summary 为空、
        // 34 个 type=unknown，全部是"永不修正"造成的。回填只在**当前值为空**
        // 时生效，不覆盖已有的有效信息。
        //
        // 写法约束（实测）：`CASE` 不能夹在逗号分隔的 SET 列表里（须单独成句并
        // 加括号）；条件里也不能用裸 `x NOT IN [列表]` —— Neo4j 解析器会在此处
        // 报 `Invalid input 'WHEN'`。故全部用显式 `=` / `<>` 比较。
        ON MATCH SET e.last_accessed = $now,
                     e.access_count = coalesce(e.access_count, 0) + 1,
                     e.weight = coalesce(e.weight, 1.0),
                     e.updated_at = $now
        ON MATCH SET e.summary = (
                       CASE WHEN coalesce(e.summary, '') = '' AND $summary <> '' THEN $summary
                            ELSE e.summary END)
        ON MATCH SET e.type = (
                       CASE WHEN (coalesce(e.type, '') = '' OR e.type = 'unknown')
                                 AND $type <> '' AND $type <> 'unknown' THEN $type
                            ELSE e.type END)
        RETURN e.node_id AS node_id
        """
        params = {
            "name": name,
            "node_id": node_id,
            "type": entity.get("type", "unknown"),
            "summary": entity.get("summary", ""),
            "now": now.isoformat(),
            **props,
        }

        with driver.session() as session:
            result = session.run(cypher, params)
            record = result.single()

        if record is None:
            return node_id
        return record["node_id"] or node_id

    def _create_edge(
        self,
        driver,
        source_id: str,
        target_id: str,
        relation_type: str,
        t_valid_at: datetime,
        properties: Optional[dict] = None,
    ) -> None:
        """创建关系边（四时间戳双时间模型）。

        Args:
            driver: Neo4j 驱动
            source_id: 起始节点 node_id
            target_id: 目标节点 node_id
            relation_type: 关系类型（仅允许 ``[A-Za-z0-9_]``，防注入）
            t_valid_at: 事实开始有效时间
            properties: 额外边属性（可选）
        """
        raw_relation_type = relation_type
        relation_type = normalize_relation_type(relation_type)
        if relation_type != raw_relation_type:
            logger.info("关系类型归一化: %r -> %r", raw_relation_type, relation_type)

        now = datetime.now(UTC)
        edge_id = str(uuid4())

        # relation_type 不能参数化，需拼接（已通过白名单校验防注入）
        cypher = f"""
        MATCH (s {{node_id: $source_id}}), (t {{node_id: $target_id}})
        CREATE (s)-[r:{relation_type} {{
            edge_id: $edge_id,
            weight: 1.0,
            t_valid_at: $t_valid_at,
            t_invalidated_at: null,
            t_transaction_start: $now,
            t_transaction_end: null,
            is_active: true,
            invalidated_by: null,
            created_at: $now,
            last_accessed_at: $now,
            access_count: 0,
            cooccurrence_count: 0
        }}]->(t)
        RETURN r
        """
        params = {
            "source_id": source_id,
            "target_id": target_id,
            "edge_id": edge_id,
            "t_valid_at": t_valid_at.isoformat(),
            "now": now.isoformat(),
        }
        if properties:
            params.update(properties)

        with driver.session() as session:
            session.run(cypher, params).consume()

    # =========================================================
    # pgvector 内部方法
    # =========================================================

    def upsert_memory_projection(
        self,
        *,
        point_id: str,
        content: str,
        memory_type: str,
        vector: list[float],
        owner_key: MemoryOwnerKey,
        metadata: Optional[dict] = None,
        forced_memory_id: Optional[str] = None,
    ) -> Optional[str]:
        """公开的投影写入入口（编辑重建 / 补偿复用同一套 ``_upsert_vector``）。

        与写入路径共用「embedding_node_id == 图节点 node_id」不变式，避免出现
        第二套 user_memory / 向量分表写逻辑。
        """
        payload = dict(metadata or {})
        payload.update(
            {
                "content": content,
                "event_type": memory_type,
                "memory_type": memory_type,
                "node_id": point_id,
            }
        )
        return self._upsert_vector(
            point_id=point_id,
            vector=vector,
            payload=payload,
            forced_memory_id=forced_memory_id,
            owner_key=owner_key,
        )

    def _upsert_vector(
        self,
        point_id: str,
        vector: list[float],
        payload: dict,
        forced_memory_id: Optional[str] = None,
        owner_key: Optional[MemoryOwnerKey] = None,
    ) -> Optional[str]:
        """将向量写入维度分表，元数据写入 user_memory 表。

        按维度分表架构：
            1. 元数据（content/memory_type/scope 等）写入 user_memory 表（不含 embedding）
            2. 向量写入 user_memory_embedding_{dim} 表（含 memory_id 引用）

        维度来源：系统默认 embedding 模型（priority 最高的 active 模型）。

        键值互补不变式：
            - point_id 必须等于 Neo4j 图节点的 node_id（非空）
            - 投影行按 embedding_node_id 幂等 upsert（同一 node_id 至多一行）
            - 先查已有投影行：命中则复用其 id 并更新；未命中则新建
              （agent_curated 传 forced_memory_id 以保持 id == 图节点 node_id）

        Args:
            point_id: 与 Neo4j 节点关联的 ID（写入 embedding_node_id）
            vector: 嵌入向量（维度由系统默认 embedding 模型决定）
            payload: 元数据字典，含 ``content`` / ``event_type`` / ``user_id`` 等
            forced_memory_id: 可选，强制新建行使用该 id（agent_curated 用，
                保证 user_memory.id == 图节点 node_id）
            owner_key: 可选主体键。为空时从 ``payload["user_id"]`` 按历史语义
                （``str(account.id)``）解析；agent_curated 路径显式传入
                ``MemoryOwnerKey.for_user(account_id)``，保证两条写入路径
                共用同一套主体映射（设计 §8）。

        Returns:
            成功写入的 user_memory.id（字符串），失败时返回 None。
        """
        if not vector:
            logger.warning("_upsert_vector: 向量为空，跳过写入 point_id=%s", point_id)
            return None

        content = payload.get("content", "") or ""
        user_id_raw = payload.get("user_id")

        # 主体解析：统一走 MemoryOwnerKey；无法解析即跳过写入
        # （与既有 UUID(str(...)) 失败 → 置空 → 降级跳过的行为一致）
        owner_key_obj = owner_key
        if owner_key_obj is None and user_id_raw is not None:
            try:
                owner_key_obj = MemoryOwnerKey.from_user_id(str(user_id_raw))
            except MemoryOwnerKeyError:
                logger.warning(
                    "_upsert_vector: user_id 非合法 UUID，owner_account_id 置空 user_id=%r",
                    user_id_raw,
                )
                owner_key_obj = None

        # 主体必须可解析；未解析即跳过（与既有「非 UUID user_id → 跳过」行为一致）。
        # 注意：admin 主体 owner_account_id 为 None 是**合法**的（P3c-1 起
        # owner_account_id 改可空，由 ck_*_owner_subject 保证按主体类型非空）。
        if owner_key_obj is None:
            logger.warning(
                "_upsert_vector: 主体无法解析，跳过 pgvector 写入 point_id=%s",
                point_id,
            )
            return None

        owner_account_id: Optional[UUID] = owner_key_obj.owner_account_id

        if not point_id:
            logger.warning(
                "_upsert_vector: point_id 为空（图节点未创建），跳过 pgvector 写入，"
                "避免产生悬空投影行"
            )
            return None

        # 解析系统默认维度并确保维度表已创建
        from internal.service.embedding_table_router import EmbeddingTableRouter
        router = EmbeddingTableRouter.get_instance()
        dimension = router.resolve_system_default_dimension()
        if not router.ensure_tables_for_dimension(dimension):
            logger.warning(
                "_upsert_vector: 维度 %d 表创建失败，跳过向量写入 point_id=%s",
                dimension, point_id,
            )
            return None
        table_name = router.get_user_memory_table_name(dimension)

        # 键值互补不变式：embedding_node_id == Neo4j 节点 node_id，
        # 每条投影行与图节点同生同灭。先按 point_id 查已存在的投影行，
        # 命中则复用其 user_memory.id（幂等 upsert），否则新建。
        from sqlalchemy import text as _text

        existing_memory_id = None
        try:
            existing = self.db.session.execute(
                _text(
                    "SELECT id FROM user_memory "
                    "WHERE embedding_node_id = :node_id LIMIT 1"
                ),
                {"node_id": point_id},
            ).first()
            if existing is not None:
                existing_memory_id = str(existing[0])
        except Exception:
            logger.warning(
                "_upsert_vector: 查询已有投影行失败 point_id=%s", point_id, exc_info=True
            )

        memory_id = existing_memory_id or forced_memory_id or str(uuid4())

        try:
            if existing_memory_id is not None:
                # 复用已存在的 user_memory 行：更新元数据与内容，投影与图保持一致。
                self.db.session.execute(
                    _text(
                        "UPDATE user_memory SET "
                        "  content = :content,"
                        "  memory_type = :memory_type,"
                        "  metadata = :metadata,"
                        "  embedding_node_id = :node_id,"
                        "  status = 'active',"
                        "  updated_at = CURRENT_TIMESTAMP(0) "
                        "WHERE id = :memory_id"
                    ),
                    {
                        "content": content,
                        "memory_type": payload.get("event_type", "episode"),
                        "metadata": _json_dumps(payload),
                        "memory_id": memory_id,
                        "node_id": point_id,
                    },
                )
            else:
                user_memory = UserMemory(
                    id=memory_id,
                    owner_account_id=owner_account_id,
                    **{
                        k: v
                        for k, v in owner_key_obj.pg_kwargs().items()
                        if k != "owner_account_id"
                    },
                    memory_type=payload.get("event_type", "episode"),
                    content=content,
                    embedding_node_id=point_id,
                    scope="user_memory",
                    created_from=payload.get(
                        "created_from", "memory_system"
                    ),
                    metadata_=payload,
                )
                self.db.session.add(user_memory)
            self.db.session.flush()

            # 旧维度分表残留清理：同一 node_id 若曾在其它维度建过向量行，
            # 先清掉再写当前维度，保证「一个投影行最多一条向量」。
            self._delete_stale_vector_rows(memory_id, exclude_table=table_name)

            # 写入向量到维度分表（归属列与主表同源，均取 owner_key_obj.pg_kwargs()，
            # 避免主表/分表两处语义分叉）
            owner_columns = owner_key_obj.pg_kwargs()
            self.db.session.execute(
                _text(f"""
                    INSERT INTO {table_name} (
                        memory_id, owner_account_id,
                        owner_type, owner_admin_user_id, owner_agent_id,
                        embedding, embedding_node_id
                    )
                    VALUES (
                        :memory_id, :owner_id,
                        :owner_type, :owner_admin_user_id, :owner_agent_id,
                        :embedding, :node_id
                    )
                    ON CONFLICT (memory_id) DO UPDATE SET
                        owner_type = EXCLUDED.owner_type,
                        owner_admin_user_id = EXCLUDED.owner_admin_user_id,
                        owner_agent_id = EXCLUDED.owner_agent_id,
                        embedding = EXCLUDED.embedding,
                        embedding_node_id = EXCLUDED.embedding_node_id,
                        updated_at = CURRENT_TIMESTAMP(0)
                """),
                {
                    "memory_id": memory_id,
                    "owner_id": str(owner_account_id) if owner_account_id is not None else None,
                    "owner_type": owner_columns["owner_type"],
                    "owner_admin_user_id": owner_columns["owner_admin_user_id"],
                    "owner_agent_id": owner_columns["owner_agent_id"],
                    "embedding": vector,
                    "node_id": point_id,
                },
            )
            self.db.session.commit()
            return memory_id
        except Exception:
            logger.warning(
                "_upsert_vector: pgvector 写入失败 point_id=%s", point_id, exc_info=True
            )
            self.db.session.rollback()
            return None

    def _delete_stale_vector_rows(self, memory_id: str, exclude_table: str) -> None:
        """清理同一 memory_id 在其它维度分表的残留向量行。

        键值互补不变式要求「一个投影行最多一条向量」。模型配置变更导致
        写入维度切换时，旧维度分表可能残留向量行；这里在写入当前维度前
        先清理，避免同一投影行命中多个维度表。

        Args:
            memory_id: user_memory.id（字符串）
            exclude_table: 本次要写入的目标分表（不清理）
        """
        try:
            from sqlalchemy import text as _text

            # 遍历所有 user_memory_embedding_% 维度分表（排除当前目标表）
            tables = self.db.session.execute(
                _text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' "
                    "AND tablename LIKE 'user_memory_embedding_%'"
                )
            ).all()
            for (table,) in tables:
                if table == exclude_table:
                    continue
                try:
                    self.db.session.execute(
                        _text(
                            f"DELETE FROM {table} WHERE memory_id = :memory_id"
                        ),
                        {"memory_id": memory_id},
                    )
                except Exception:
                    logger.warning(
                        "_delete_stale_vector_rows: 清理 %s 失败 memory_id=%s",
                        table, memory_id, exc_info=True,
                    )
        except Exception:
            logger.warning(
                "_delete_stale_vector_rows: 清理残留失败 memory_id=%s",
                memory_id, exc_info=True,
            )

    def _get_driver(self):
        """获取 Neo4j 驱动，不可用时返回 None 触发降级。

        优先从 ``current_app.extensions['neo4j']`` 获取（应用初始化时挂载），
        其次回退到 ``internal.extension.neo4j_extension.get_driver()`` 模块级单例。
        """
        try:
            driver = current_app.extensions.get("neo4j")
        except RuntimeError:
            # 在 Flask 应用上下文外调用
            driver = None
        if driver is None:
            try:
                from internal.extension.neo4j_extension import get_driver
                driver = get_driver()
            except Exception:
                logger.warning("_get_driver: get_driver() 调用异常", exc_info=True)
                driver = None
        return driver

    # =========================================================
    # 基因4: Agent-Curated Memory（§2.5）
    # =========================================================

    def _embed_content(self, content: str) -> list[float]:
        """内容向量（抽为独立方法便于测试替换；失败返回空列表）。"""
        try:
            from internal.service.embeddings_service import EmbeddingsService
            from app.http.app import injector

            return injector.get(EmbeddingsService).embeddings.embed_query(content) or []
        except Exception:
            logger.warning("write_agent_curated: 向量生成失败", exc_info=True)
            return []

    def write_agent_curated(
        self,
        *,
        owner_key: MemoryOwnerKey,
        content: str,
        memory_type: str = "preference",
        metadata: Optional[dict] = None,
    ) -> Optional[str]:
        """Agent 主动策展记忆写入（基因4, §2.5）。

        与系统自动写入（write_full_path 等）形成双路径：
        - 系统路径：对话后自动提取记忆，source="system"
        - Agent 路径：Agent 调用 memory_add 工具主动记录，source="agent_curated"

        键值互补写入契约（与系统路径一致）：
            1. 先创建 Neo4j Episode 节点（node_id = user_memory.id，:Episode 键的权威）
            2. 图节点创建成功后再写入 PG 投影行（embedding_node_id = node_id）
            3. 同步生成向量并写入维度分表（消除“后台补向量”从未落地的历史欠账）

        Args:
            owner_key: 记忆主体键（P3c-1）。用户主体 ``for_user(account_id)``；
                admin 主体 ``for_admin(admin_id[, agent_id])``
            content: 记忆内容文本
            memory_type: 记忆类型（preference/habit/identity/goal/capability/episode）
            metadata: 额外元数据（如 explicit_category, explicit_polarity）

        Returns:
            成功返回 memory_id 字符串，失败返回 None
        """
        if not content or owner_key is None:
            return None

        # 相对时间归一化（2026-11-24 I-001）：Agent 主动写入（memory_add/
        # memory_replace）此前直接落原文，「后天上午十点」永远没有绝对日期锚点。
        # 在去重与向量生成之前统一替换，保证存储内容、去重键与向量同一份文本。
        from internal.lib.relative_time import normalize_relative_time

        content = normalize_relative_time(str(content))

        # 去重：同一主体、同类型、同内容的活跃记忆只保留一条。
        # 实测缺陷：主动提醒反馈会把同一条「用户认为 X 类提醒有用」写 6 次，
        # 画像与摘要重复注入，用户会看到重复的「我记得…」。
        normalized_content = " ".join(str(content).split()).strip()
        if not normalized_content:
            return None
        try:
            from sqlalchemy import text as _sql_text

            where_fragment, bind_params = owner_key.pg_sql_predicate("user_memory")
            existing_id = self.db.session.execute(
                _sql_text(
                    "SELECT id FROM user_memory "
                    f"WHERE {where_fragment} AND memory_type = :memory_type "
                    "AND status = 'active' "
                    r"AND regexp_replace(content, '\s+', ' ', 'g') = :content LIMIT 1"
                ),
                {
                    **bind_params,
                    "memory_type": memory_type,
                    "content": normalized_content,
                },
            ).scalar()
            if existing_id is not None:
                logger.info("agent_curated 记忆已存在，跳过重复写入: %s", existing_id)
                return str(existing_id)
        except Exception:
            logger.warning("agent_curated 去重查询失败，继续写入", exc_info=True)

        now = datetime.now(UTC)
        memory_id = uuid4()
        props = owner_key.neo4j_props()

        # 合并 metadata，强制标记 source
        curated_metadata = dict(metadata or {})
        curated_metadata["source"] = "agent_curated"
        curated_metadata["curated_at"] = now.isoformat()
        curated_metadata["event_type"] = memory_type
        # user_id 仅用户主体写（admin 主体无此语义；归属由 pg_kwargs/neo4j_props 承载）
        if owner_key.owner_account_id is not None:
            curated_metadata["user_id"] = str(owner_key.owner_account_id)
        curated_metadata["memory_type"] = memory_type
        # 2026-10-21：写入显式类别，使 curated 记忆能被 ProfileGraphService 纳入画像
        # （此前只写 memory_type，画像查询 explicit_category 永远为空）。
        explicit_category = resolve_curated_explicit_category(memory_type, curated_metadata)
        explicit_polarity = str(curated_metadata.get("explicit_polarity") or "positive")
        if explicit_category:
            curated_metadata["explicit_category"] = explicit_category
            curated_metadata["explicit_polarity"] = explicit_polarity

        from internal.service.memory.confidential_content_service import (
            ConfidentialContentService,
        )

        # 写入即加密：机密记忆 content 存 Fernet 密文，另存打码预览供未授权展示。
        encoded = ConfidentialContentService.encode(content, memory_type)
        stored_content = encoded["content"]
        display_content = encoded["content_preview"] or stored_content
        sensitivity = encoded["sensitivity"]
        sensitivity_types = encoded["sensitivity_types"]
        curated_metadata["sensitivity"] = sensitivity
        curated_metadata["sensitivity_types"] = list(sensitivity_types or [])
        curated_metadata["content_preview"] = display_content
        # 1. 写入 Neo4j Episode 节点（source="agent_curated"，键的权威）
        driver = self._get_driver()
        node_created = False
        if driver is not None:
            try:
                cypher = f"""
                CREATE (e:Episode:MemoryNode {{
                    node_id: $node_id,
                    id: $node_id,
                    {_owner_pattern(props)},
                    content: $content,
                    content_preview: $content_preview,
                    summary: $summary,
                    created_at: $now,
                    updated_at: $now,
                    last_accessed: $now,
                    storage_tier: 'hot',
                    tier: 'hot',
                    weight: 1.0,
                    source: 'agent_curated',
                    memory_type: $memory_type,
                    explicit_category: $explicit_category,
                    explicit_polarity: $explicit_polarity,
                    sensitivity: $sensitivity,
                    sensitivity_types: $sensitivity_types,
                    is_active: true
                }})
                RETURN e.node_id AS node_id
                """
                with driver.session() as session:
                    session.run(cypher, {
                        "node_id": str(memory_id),
                        "content": stored_content,
                        "content_preview": display_content,
                        "summary": display_content,
                        "now": now.isoformat(),
                        "memory_type": memory_type,
                        "explicit_category": explicit_category,
                        "explicit_polarity": explicit_polarity,
                        "sensitivity": sensitivity,
                        "sensitivity_types": list(sensitivity_types or []),
                        **props,
                    })
                node_created = True
            except Exception:
                logger.warning(
                    "write_agent_curated: Neo4j 写入失败",
                    exc_info=True,
                )
                node_created = False

        if not node_created:
            # 键值互补不变式：图节点未创建成功则不写 PG 投影行，避免 C 类纯 DB 孤儿
            logger.warning(
                "write_agent_curated: Neo4j 不可用/写入失败，跳过 PG 写入 owner=%s "
                "（不再产生纯 DB 孤儿行）",
                owner_key.to_key(),
            )
            return None

        # 2. 生成向量 + 写入 PG 投影行（embedding_node_id = node_id）+ 向量分表
        #    统一走 _upsert_vector 的幂等 upsert（按 embedding_node_id 查重），
        #    单次 commit，保证「投影行与向量同生同灭」。
        curated_metadata["content"] = stored_content
        curated_metadata["content_preview"] = display_content
        curated_metadata["created_from"] = "agent_curated"
        curated_metadata["event_type"] = memory_type
        curated_metadata["memory_type"] = memory_type
        if owner_key.owner_account_id is not None:
            curated_metadata["user_id"] = str(owner_key.owner_account_id)
        curated_metadata["node_id"] = str(memory_id)

        embedding = self._embed_content(content)
        if not embedding:
            logger.warning(
                "write_agent_curated: 向量为空/生成失败，图节点已建、投影待对账补齐 owner=%s",
                owner_key.to_key(),
            )
            return None

        vector_memory_id = self._upsert_vector(
            point_id=str(memory_id),
            vector=embedding,
            payload=curated_metadata,
            forced_memory_id=str(memory_id),
            owner_key=owner_key,
        )
        if vector_memory_id is None:
            logger.warning(
                "write_agent_curated: 投影/向量写入失败（图节点已建，待对账）owner=%s",
                owner_key.to_key(),
            )
            return None

        logger.info(
            "write_agent_curated: owner=%s memory_id=%s type=%s",
            owner_key.to_key(), memory_id, memory_type,
        )
        return str(memory_id)

    def invalidate_agent_curated(
        self,
        *,
        owner_key: MemoryOwnerKey,
        memory_id: str,
        action: str = "remove",
    ) -> bool:
        """Agent 主动标记记忆失效（基因4, §2.5）。

        支持两种操作：
        - replace: 标记 status='superseded'（配合 write_agent_curated 写入新记忆）
        - remove:  标记 status='deprecated'（彻底移除）

        同时更新 UserMemory 表和 Neo4j Episode 节点状态。

        Args:
            owner_key: 记忆主体键（P3c-1），同时用于权限校验
            memory_id: 要失效的记忆 ID
            action: "replace" 或 "remove"

        Returns:
            成功返回 True，记忆不存在或权限不匹配返回 False
        """
        if not memory_id or owner_key is None:
            return False

        status = "superseded" if action == "replace" else "deprecated"

        # 1. 更新 UserMemory 表（按主体谓词；不能只比 owner_account_id——admin 行该列为 NULL）
        try:
            from sqlalchemy import text as _text

            where_fragment, bind_params = owner_key.pg_sql_predicate("user_memory")
            result = self.db.session.execute(
                _text(f"""
                    UPDATE user_memory
                    SET status = :status, updated_at = CURRENT_TIMESTAMP(0)
                    WHERE id = :memory_id AND {where_fragment}
                      AND created_from = 'agent_curated'
                """),
                {
                    "status": status,
                    "memory_id": memory_id,
                    **bind_params,
                },
            )
            self.db.session.commit()

            if result.rowcount == 0:
                logger.warning(
                    "invalidate_agent_curated: 记忆不存在或无权操作 id=%s",
                    memory_id,
                )
                return False
        except Exception:
            logger.warning("invalidate_agent_curated: UserMemory 更新失败", exc_info=True)
            self.db.session.rollback()
            return False

        # 2. 更新 Neo4j Episode 节点状态（归属谓词与写入同源）
        driver = self._get_driver()
        if driver is not None:
            try:
                props = owner_key.neo4j_props()
                cypher = f"""
                MATCH (e:Episode {{node_id: $node_id, {_owner_pattern(props)}}})
                SET e.status = $status,
                    e.is_active = false,
                    e.t_invalidated_at = datetime()
                """
                with driver.session() as session:
                    session.run(cypher, {
                        "node_id": memory_id,
                        "status": status,
                        **props,
                    })
            except Exception:
                logger.warning(
                    "invalidate_agent_curated: Neo4j 更新失败（UserMemory 已更新）",
                    exc_info=True,
                )

        logger.info(
            "invalidate_agent_curated: owner=%s memory_id=%s action=%s",
            owner_key.to_key(), memory_id, action,
        )
        return True
