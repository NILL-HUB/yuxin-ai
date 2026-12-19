"""D2 MemoryGovernor 记忆治理器。

实现记忆的软删除、彻底删除、编辑（创建新节点 + 旧节点失效）、
GDPR 级联删除与 PII 过滤，所有关键操作记录审计日志。

设计参考:
    docs/prd/memory-system/03-consolidation-skill-policy-api.md §9.2
    docs/prd/memory-system/execution/05-track-d-policy-governance.md D2
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Callable, Optional
from uuid import uuid4

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class MemoryRecycleBinError(RuntimeError):
    """记忆进入回收站失败。

    软删必须「要么进回收站，要么整体失败」：回收站条目是用户唯一可恢复入口，
    静默降级会让记忆既不可见又不可恢复。调用方（路由）应把它转成 500。
    """


class AuditEntry(BaseModel):
    """审计日志条目。"""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    action: str
    user_id: str
    memory_id: Optional[str] = None
    details: dict = Field(default_factory=dict)
    actor: str = "system"


class PIIField(BaseModel):
    """PII 字段定义。"""

    field_name: str
    pii_type: str  # email/phone/ssn/name/address
    masking_rule: str = "redact"  # hash/redact/truncate


# =========================================================
# PII 正则规则表
# =========================================================

# PII 正则表统一在 sensitivity.PII_PATTERNS（分级与脱敏共用一张表，避免两套定义）；
# 这里保留 (replacement, pattern) 视图供 filter_pii 使用。
from internal.service.memory.sensitivity import PII_PATTERNS as _SHARED_PII_PATTERNS

_PII_PATTERNS: list[tuple[str, re.Pattern]] = [
    (replacement, pattern) for _pii_type, replacement, pattern in _SHARED_PII_PATTERNS
]


class MemoryGovernor:
    """记忆治理器（同步实现）。

    不使用 ``@inject``：通过构造函数接收 Neo4j 驱动与审计回调。
    pgvector/Redis 操作通过懒加载获取。
    """

    def __init__(
        self,
        neo4j_driver=None,
        audit_log_func: Optional[Callable] = None,
        db=None,
        redis_client=None,
    ) -> None:
        """初始化记忆治理器。

        Args:
            neo4j_driver: Neo4j 驱动（同步）
            audit_log_func: 审计日志回调函数，None 时使用默认 logger
            db: SQLAlchemy 实例（pgvector），None 时从 current_app 获取
            redis_client: Redis 客户端，None 时从 current_app 获取
        """
        self._neo4j_driver = neo4j_driver
        self._audit_func = audit_log_func
        self._db = db
        self._redis = redis_client

    # =========================================================
    # 软删除
    # =========================================================

    def soft_delete_memory(
        self,
        memory_id: str,
        owner_key: str,
        *,
        retention_days: int | None = None,
        agent_id=None,
    ) -> bool:
        """软删除记忆：设置 is_active=false，保留节点可恢复。

        软删前先进入平台回收站（快照完整数据，用户可在回收站恢复/到期销毁）；
        回收站入站失败不影响软删主流程（记忆仍可正常删除）。

        Args:
            memory_id: 记忆节点 ID
            owner_key: 记忆主体键（用户主体为裸 UUID，见 ``MemoryOwnerKey``）
            retention_days: 回收站留存天数（用户指定，默认 30 天）
            agent_id: agent 代理删除时的 agent 应用 ID

        Returns:
            True 成功，False 失败（权限校验失败或异常）
        """
        driver = self._get_driver()
        if driver is None:
            logger.warning("soft_delete_memory: Neo4j 不可用")
            return False

        try:
            # 权限校验
            if not self._verify_owner(memory_id, owner_key, driver):
                logger.warning("soft_delete_memory: 权限校验失败 memory=%s owner=%s", memory_id, owner_key)
                # _log_audit 的第二个形参是「审计操作者」语义，与记忆归属键 owner_key 不同域；
                # 用户主体下二者取值相同，按位置传入即可。
                self._log_audit("SOFT_DELETE_MEMORY", owner_key, memory_id=memory_id, success=False, reason="permission_denied")
                return False

            # 进入平台回收站（快照先于任何失效标记捕获）。
            # 失败必须向上抛：静默忽略会让用户「删了但回收站里没有」，
            # 记忆进入不可见也不可恢复的灰色状态（P1 缺陷）。
            self._enter_recycle_bin(memory_id, owner_key, retention_days=retention_days, agent_id=agent_id)

            # Neo4j 软删除（按主体谓词约束归属，防止并发/越权改到他人节点）
            from internal.entity.memory_owner_entity import MemoryOwnerKey

            owner = MemoryOwnerKey.parse(owner_key)
            with driver.session() as session:
                session.run(
                    f"""
                    MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity OR n:Diary)
                      AND (n.node_id = $memory_id OR n.id = $memory_id)
                      AND {owner.neo4j_filter_condition("n")}
                    SET n.is_active = false,
                        n.deleted_at = datetime()
                    """,
                    memory_id=memory_id,
                    **owner.neo4j_props(),
                ).consume()

            # pgvector：保留向量行，仅置 status='deleted'（检索只认 active）。
            # 这样回收站恢复只需翻转状态，不会丢掉向量、无需重新 embedding。
            self._deactivate_pgvector_row(memory_id)

            # Redis 清理缓存
            self._clear_user_cache(owner_key)

            # 派生画像同步：Trait/Preference 的来源情景被删后必须一起失效，否则已删记忆
            # 会通过画像节点继续出现在 Digest（见 profile_graph 的陈旧画像清理）
            self._sync_profile_after_delete(owner_key)

            self._log_audit("SOFT_DELETE_MEMORY", owner_key, memory_id=memory_id, success=True)
            return True
        except MemoryRecycleBinError:
            self._log_audit("SOFT_DELETE_MEMORY", owner_key, memory_id=memory_id, success=False, reason="recycle_bin_failed")
            raise
        except Exception:
            logger.error("soft_delete_memory: 执行失败 memory=%s", memory_id, exc_info=True)
            self._log_audit("SOFT_DELETE_MEMORY", owner_key, memory_id=memory_id, success=False, reason="exception")
            return False

    def _enter_recycle_bin(
        self,
        memory_id: str,
        owner_key: str,
        *,
        retention_days: int | None = None,
        agent_id=None,
    ) -> None:
        """把记忆软删记录写入平台回收站（失败抛 ``MemoryRecycleBinError``）。

        回收站条目的 resource_id 必须是 **Neo4j 节点 id**（``embedding_node_id``）：
        恢复时用它对图节点翻转 ``is_active``；若误传 user_memory.id，
        恢复会「成功」但节点仍是删除态（P1 缺陷）。
        """
        try:
            from internal.model.knowledge import UserMemory
            from internal.service.recycle_bin_service import RecycleBinService

            db = self._get_db()
            row = None
            if db is not None:
                # id 为 UUID 而 memory_id 可能为 Neo4j 节点 ID，分开查询避免类型比较异常
                row = (
                    db.session.query(UserMemory)
                    .filter(UserMemory.embedding_node_id == str(memory_id))
                    .one_or_none()
                )
                if row is None:
                    row = self._lookup_memory_row_by_id(memory_id)
            content = (row.content if row is not None and row.content else "") or ""
            resource_name = content[:50] if content else f"记忆 {memory_id}"
            # 规范化为图节点 id：有投影行时优先 embedding_node_id。
            graph_id = (
                str(row.embedding_node_id)
                if row is not None and row.embedding_node_id
                else str(memory_id)
            )

            entered = RecycleBinService().delete_resource(
                resource_type="memory",
                resource_id=graph_id,
                resource_key=graph_id,
                resource_name=resource_name,
                deleted_by=str(owner_key),
                deleted_by_type="user",
                retention_days=retention_days,
                agent_id=agent_id,
            )
            if not entered:
                raise MemoryRecycleBinError(
                    f"记忆节点不存在或无法快照，未进入回收站 memory={memory_id}"
                )
        except MemoryRecycleBinError:
            raise
        except Exception as exc:
            logger.error(
                "记忆入回收站失败 memory=%s owner=%s", memory_id, owner_key, exc_info=True
            )
            raise MemoryRecycleBinError(f"记忆进入回收站失败 memory={memory_id}") from exc

    # =========================================================
    # 彻底删除
    # =========================================================

    def hard_delete_memory(self, memory_id: str, owner_key: str) -> bool:
        """彻底删除记忆：DETACH DELETE 物理删除，不可恢复。

        Args:
            memory_id: 记忆节点 ID
            owner_key: 记忆主体键（用户主体为裸 UUID，见 ``MemoryOwnerKey``）

        Returns:
            True 成功，False 失败
        """
        driver = self._get_driver()
        if driver is None:
            logger.warning("hard_delete_memory: Neo4j 不可用")
            return False

        try:
            # 权限校验
            if not self._verify_owner(memory_id, owner_key, driver):
                logger.warning("hard_delete_memory: 权限校验失败 memory=%s owner=%s", memory_id, owner_key)
                self._log_audit("HARD_DELETE_MEMORY", owner_key, memory_id=memory_id, success=False, reason="permission_denied")
                return False

            # Neo4j 物理删除（按主体谓词约束归属）
            from internal.entity.memory_owner_entity import MemoryOwnerKey

            owner = MemoryOwnerKey.parse(owner_key)
            with driver.session() as session:
                session.run(
                    f"""
                    MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity OR n:Diary OR n:Community)
                      AND (n.node_id = $memory_id OR n.id = $memory_id)
                      AND {owner.neo4j_filter_condition("n")}
                    DETACH DELETE n
                    """,
                    memory_id=memory_id,
                    **owner.neo4j_props(),
                ).consume()

            # pgvector 删除对应向量行
            self._delete_pgvector_row(memory_id)

            # 回收站 pending 条目一并清理：否则后续「恢复」会指向已物理删除的节点
            self._purge_recycle_entries(memory_id)

            # Redis 清理缓存
            self._clear_user_cache(owner_key)

            # 派生画像同步（与软删同一语义：派生节点不得比来源活得久）
            self._sync_profile_after_delete(owner_key)

            self._log_audit("HARD_DELETE_MEMORY", owner_key, memory_id=memory_id, success=True)
            return True
        except Exception:
            logger.error("hard_delete_memory: 执行失败 memory=%s", memory_id, exc_info=True)
            self._log_audit("HARD_DELETE_MEMORY", owner_key, memory_id=memory_id, success=False, reason="exception")
            return False

    # =========================================================
    # 编辑（创建新节点 + 旧节点失效）
    # =========================================================

    def edit_memory(self, memory_id: str, owner_key: str, new_content: str) -> Optional[str]:
        """编辑记忆：创建新节点，旧节点失效并建立 SUPERSEDED_BY 关系。

        Args:
            memory_id: 旧记忆节点 ID
            owner_key: 记忆主体键（用户主体为裸 UUID，见 ``MemoryOwnerKey``）
            new_content: 新内容

        Returns:
            新节点 ID，失败返回 None
        """
        driver = self._get_driver()
        if driver is None:
            logger.warning("edit_memory: Neo4j 不可用")
            return None

        try:
            # 权限校验
            if not self._verify_owner(memory_id, owner_key, driver):
                logger.warning("edit_memory: 权限校验失败 memory=%s owner=%s", memory_id, owner_key)
                self._log_audit("EDIT_MEMORY", owner_key, memory_id=memory_id, success=False, reason="permission_denied")
                return None

            from internal.entity.memory_owner_entity import MemoryOwnerKey

            owner = MemoryOwnerKey.parse(owner_key)
            old_node = self._fetch_memory_node(driver, memory_id, owner)
            if old_node is None:
                logger.warning("edit_memory: 节点不存在或已失效 memory=%s", memory_id)
                self._log_audit("EDIT_MEMORY", owner_key, memory_id=memory_id, success=False, reason="not_found")
                return None

            # 新版本必须是 UUID：下游（回收站 / 向量 / API）都按 UUID 解析，
            # 历史 `mem_xxx` 形态会在这些环节全部失败（P1 缺陷）。
            new_id = str(uuid4())
            now = datetime.now(UTC)
            new_props = self._build_version_props(old_node["props"], new_id, new_content, now)
            label_suffix = self._version_label_suffix(old_node["labels"])

            with driver.session() as session:
                tx = session.begin_transaction()
                try:
                    created = tx.run(
                        f"""
                        CREATE (new{label_suffix})
                        SET new = $props
                        RETURN new.node_id AS node_id
                        """,
                        props=new_props,
                    ).single()
                    if created is None:
                        raise RuntimeError("新版本节点未创建")
                    tx.run(
                        f"""
                        MATCH (old) WHERE (old:MemoryNode OR old:Episode OR old:Entity OR old:Diary)
                          AND (old.node_id = $old_id OR old.id = $old_id)
                          AND {owner.neo4j_filter_condition("old")}
                        MATCH (new {{node_id: $new_id}})
                        SET old.is_active = false,
                            old.t_invalidated_at = datetime(),
                            old.status = 'superseded',
                            old.updated_at = datetime()
                        MERGE (old)-[:SUPERSEDED_BY]->(new)
                        """,
                        old_id=memory_id,
                        new_id=new_id,
                        **owner.neo4j_props(),
                    ).consume()
                    tx.commit()
                except Exception:
                    tx.rollback()
                    raise

            # pgvector 联动：投影新版本（完整复制旧投影的 metadata / explicit_*），
            # 并删除旧投影行。旧实现只删不建，编辑后的记忆在向量召回路里消失。
            self._rebuild_projection(
                old_memory_id=memory_id,
                new_memory_id=new_id,
                content=new_content,
                old_props=old_node["props"],
                owner_key=owner_key,
            )

            # Redis 清理缓存 + 派生画像重同步：新节点已复制 explicit_category 等
            # 属性，画像会用新内容重建（否则编辑后偏好从 Digest 消失）。
            self._clear_user_cache(owner_key)
            self._sync_profile_after_delete(owner_key)

            self._log_audit("EDIT_MEMORY", owner_key, memory_id=memory_id, success=True, details={"new_id": new_id})
            return new_id
        except Exception:
            logger.error("edit_memory: 执行失败 memory=%s", memory_id, exc_info=True)
            self._log_audit("EDIT_MEMORY", owner_key, memory_id=memory_id, success=False, reason="exception")
            return None

    # =========================================================
    # GDPR 级联删除
    # =========================================================

    def gdpr_delete(self, owner_key: str) -> dict:
        """GDPR 级联删除：Neo4j + pgvector + Redis 三处清理。

        冷存储归档对象（L3 Frozen 层）经统一存储后端落盘，由存储后端自身
        的生命周期管理，不在本方法的清理范围内。

        ADMIN-P3c-2：Neo4j 侧改走 ``MemoryOwnerKey`` 访问器产出的归属谓词，
        用户态与 admin / Agent 主体**均**被覆盖（管理员级 agent_id 为哨兵，
        由 ``neo4j_props()`` 统一产出）。

        Args:
            owner_key: 记忆主体键（见 ``MemoryOwnerKey``）

        Returns:
            删除统计 dict
        """
        stats = {
            "neo4j_nodes": 0,
            "neo4j_edges": 0,
            "pgvector_rows": 0,
            "redis_keys": 0,
        }

        driver = self._get_driver()

        # Neo4j 删除（按主体谓词匹配归属节点，含 admin）
        if driver is not None:
            try:
                from internal.entity.memory_owner_entity import MemoryOwnerKey

                owner = MemoryOwnerKey.parse(owner_key)
                where = owner.neo4j_filter_condition("n")
                with driver.session() as session:
                    result = session.run(
                        f"""
                        MATCH (n) WHERE {where}
                        OPTIONAL MATCH (n)-[r]-(m)
                        WITH collect(DISTINCT n) AS nodes, collect(DISTINCT r) AS rels
                        FOREACH (x IN nodes | DETACH DELETE x)
                        RETURN size(nodes) AS node_count, size(rels) AS edge_count
                        """,
                        {"owner_key": owner_key, **owner.neo4j_props()},
                    ).single()
                    if result:
                        stats["neo4j_nodes"] = result.get("node_count", 0)
                        stats["neo4j_edges"] = result.get("edge_count", 0)
            except Exception:
                logger.error("gdpr_delete: Neo4j 删除失败 owner=%s", owner_key, exc_info=True)

        # pgvector 删除
        try:
            stats["pgvector_rows"] = self._delete_all_pgvector_rows(owner_key)
        except Exception:
            logger.warning("gdpr_delete: pgvector 删除失败", exc_info=True)

        # Redis 清理
        try:
            stats["redis_keys"] = self._clear_all_user_cache(owner_key)
        except Exception:
            logger.warning("gdpr_delete: Redis 清理失败", exc_info=True)

        self._log_audit("GDPR_DELETE", owner_key, success=True, details=stats)
        return stats

    # =========================================================
    # PII 过滤
    # =========================================================

    def filter_pii(self, content: str) -> str:
        """使用正则替换脱敏 PII 信息。

        邮箱 → [EMAIL_REDACTED]
        手机号 → [PHONE_REDACTED]
        身份证号 → [ID_REDACTED]
        银行卡号 → [CARD_REDACTED]

        Args:
            content: 原始内容

        Returns:
            脱敏后内容
        """
        if not content:
            return content

        result = content
        for replacement, pattern in _PII_PATTERNS:
            result = pattern.sub(replacement, result)
        return result

    # =========================================================
    # 内部方法
    # =========================================================

    # 版本复制时排除的「节点身份 / 生命周期」属性：这些必须由新版本重新生成，
    # 其余业务属性（memory_type / explicit_* / sensitivity / owner / day …）全部保留。
    _VERSION_EXCLUDED_PROPS = frozenset({
        "id", "node_id", "is_active", "deleted_at", "t_invalidated_at",
        "created_at", "updated_at", "last_accessed", "status", "weight", "access_count",
    })
    _VERSION_LABEL_WHITELIST = frozenset({
        "Episode", "Diary", "Entity", "Community", "Skill", "Preference", "Trait", "User",
    })

    def _fetch_memory_node(self, driver, memory_id: str, owner) -> Optional[dict]:
        """读取待编辑节点（仅 active 版本，且必须属于当前主体）。"""
        cypher = f"""
        MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity OR n:Diary)
          AND (n.node_id = $memory_id OR n.id = $memory_id)
          AND coalesce(n.is_active, true)
          AND {owner.neo4j_filter_condition("n")}
        RETURN properties(n) AS props, labels(n) AS labels
        """
        with driver.session() as session:
            record = session.run(
                cypher, {"memory_id": memory_id, **owner.neo4j_props()}
            ).single()
        if record is None:
            return None
        return {
            "props": dict(record.get("props") or {}),
            "labels": list(record.get("labels") or []),
        }

    def _version_label_suffix(self, labels: list[str]) -> str:
        """新版本沿用旧节点的业务标签（Diary 仍是 Diary，Entity 仍是 Entity）。"""
        kept = [label for label in (labels or []) if label in self._VERSION_LABEL_WHITELIST]
        if not kept:
            kept = ["Episode"]
        return ":" + ":".join(["MemoryNode", *kept])

    def _build_version_props(
        self, old_props: dict, new_id: str, new_content: str, now: datetime
    ) -> dict:
        """复制旧节点属性并覆盖内容/身份/时间戳（画像与分类属性不能丢）。"""
        props = {
            key: value
            for key, value in dict(old_props or {}).items()
            if key not in self._VERSION_EXCLUDED_PROPS
        }
        props.update(
            {
                "id": new_id,
                "node_id": new_id,
                "content": new_content,
                "summary": new_content[:200],
                "is_active": True,
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
                "last_accessed": now.isoformat(),
                "weight": 1.0,
                "access_count": 0,
            }
        )
        props.setdefault("memory_type", "episode")
        return props

    def _embed_text(self, text: str) -> list[float]:
        """为编辑后的新内容生成向量；失败返回空列表（投影行仍会落库）。"""
        if not text:
            return []
        try:
            from internal.context import current_app
            from internal.service.embeddings_service import EmbeddingsService

            injector = getattr(current_app, "injector", None)
            if injector is None:
                return []
            return injector.get(EmbeddingsService).embeddings.embed_query(text)
        except Exception:
            logger.warning("_embed_text: 编辑后向量生成失败", exc_info=True)
            return []

    def _rebuild_projection(
        self,
        *,
        old_memory_id: str,
        new_memory_id: str,
        content: str,
        old_props: dict,
        owner_key: str,
    ) -> None:
        """把编辑后的新版本投影到 pgvector（并删除旧投影行）。

        键值互补不变式：``embedding_node_id == Neo4j node_id``。旧实现只删不建，
        编辑后的记忆在向量召回链路里直接消失。
        """
        db = self._get_db()
        if db is None:
            return
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.model.knowledge import UserMemory

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            old_row = (
                db.session.query(UserMemory)
                .filter(UserMemory.embedding_node_id == str(old_memory_id))
                .one_or_none()
            )
            if old_row is None:
                old_row = self._lookup_memory_row_by_id(old_memory_id)

            metadata = dict(getattr(old_row, "metadata_", None) or {}) if old_row else {}
            memory_type = (
                getattr(old_row, "memory_type", None)
                or str((old_props or {}).get("memory_type") or "episode")
            )
            created_from = (
                getattr(old_row, "created_from", None) or "memory_system"
            )
            now = datetime.now(UTC)
            payload = {
                **metadata,
                "content": content,
                "event_type": memory_type,
                "memory_type": memory_type,
                "node_id": new_memory_id,
                "timestamp": now.isoformat(),
                "created_from": created_from,
            }
            for key in ("explicit_category", "explicit_polarity", "explicit_subject"):
                if (old_props or {}).get(key) is not None:
                    payload[key] = old_props[key]

            vector = self._embed_text(content)
            if vector:
                from internal.service.memory.ledger_writer import LedgerWriter

                LedgerWriter(db=db).upsert_memory_projection(
                    point_id=new_memory_id,
                    content=content,
                    memory_type=memory_type,
                    vector=vector,
                    owner_key=owner,
                    metadata=payload,
                )
            else:
                db.session.add(
                    UserMemory(
                        id=str(uuid4()),
                        memory_type=memory_type,
                        content=content,
                        embedding_node_id=new_memory_id,
                        scope="user_memory",
                        created_from=created_from,
                        metadata_=payload,
                        **owner.pg_kwargs(),
                    )
                )
                db.session.commit()

            # 新投影写入成功后再删旧行（避免中途失败导致两边都没有投影）
            self._delete_pgvector_row(old_memory_id)
        except Exception:
            logger.warning(
                "_rebuild_projection: 重建投影失败 old=%s new=%s",
                old_memory_id,
                new_memory_id,
                exc_info=True,
            )
            db.session.rollback()

    def _verify_owner(self, memory_id: str, owner_key: str, driver) -> bool:
        """验证记忆节点 owner 是否为指定主体（按主体类型取对应归属属性）。

        ADMIN-P3c-2：用户态取 ``n.user_id``；admin 态取 ``n.admin_user_id``
        （+ ``agent_id`` 哨兵/真实 UUID）。谓词由 ``MemoryOwnerKey`` 访问器产出，
        与写入侧同源（P3b 属性级分离），不再对 admin 恒返回 False。
        主体键非法时 fail-closed（不查库，直接 False）。
        """
        from internal.entity.memory_owner_entity import MemoryOwnerKey

        try:
            owner = MemoryOwnerKey.parse(owner_key)
        except Exception:
            logger.warning("_verify_owner: 主体键非法 owner=%s", owner_key)
            return False

        try:
            where = owner.neo4j_filter_condition("n")
            with driver.session() as session:
                result = session.run(
                    f"""
                    MATCH (n) WHERE (n:MemoryNode OR n:Episode OR n:Entity OR n:Community)
                      AND (n.node_id = $memory_id OR n.id = $memory_id)
                      AND {where}
                    RETURN count(n) AS c
                    """,
                    {"memory_id": memory_id, **owner.neo4j_props()},
                ).single()
                return bool(result and result.get("c"))
        except Exception:
            logger.warning("_verify_owner: 查询失败", exc_info=True)
            return False

    def _purge_recycle_entries(self, memory_id: str) -> None:
        """删除指向该记忆节点的回收站条目（hard-delete 后不可再恢复）。"""
        db = self._get_db()
        if db is None:
            return
        try:
            from internal.model.recycle_bin import RecycleBin

            db.session.query(RecycleBin).filter(
                RecycleBin.resource_type == "memory",
                RecycleBin.resource_id == str(memory_id),
            ).delete(synchronize_session=False)
            db.session.commit()
        except Exception:
            logger.warning(
                "_purge_recycle_entries: 清理失败 memory=%s", memory_id, exc_info=True
            )
            db.session.rollback()

    def _lookup_memory_row_by_id(self, memory_id: str):
        """按 user_memory.id 查投影行；非 UUID 字符串直接返回 None。

        历史缺陷：直接用字符串比较 UUID 列会抛 StatementError 并被外层吞掉，
        表现为「按 id 回退查询永远查不到」。
        """
        from uuid import UUID

        from internal.model.knowledge import UserMemory

        db = self._get_db()
        if db is None:
            return None
        try:
            # ``UserMemory.id`` 是主键，``first()`` 与 ``one_or_none()`` 语义等价
            # （至多一行），且对只实现 ``first()`` 的查询桩/兼容查询对象更健壮。
            return (
                db.session.query(UserMemory)
                .filter(UserMemory.id == UUID(str(memory_id)))
                .first()
            )
        except (TypeError, ValueError):
            return None
        except Exception:
            logger.warning("_lookup_memory_row_by_id: 查询失败 memory=%s", memory_id, exc_info=True)
            return None

    def _deactivate_pgvector_row(self, memory_id: str) -> None:
        """软删只置 ``status='deleted'``，保留投影行与向量（恢复可原样翻回）。

        检索侧（向量召回）只认 ``status='active'``，所以删除态不会命中；
        物理删除（hard-delete / 回收站 purge）才真正删行。
        """
        db = self._get_db()
        if db is None:
            return
        try:
            from internal.model.knowledge import UserMemory

            target = (
                db.session.query(UserMemory)
                .filter(UserMemory.embedding_node_id == str(memory_id))
                .first()
            )
            if target is None:
                target = self._lookup_memory_row_by_id(memory_id)
            if target is not None:
                target.status = "deleted"
                db.session.commit()
        except Exception:
            logger.warning(
                "_deactivate_pgvector_row: 标记失败 memory=%s", memory_id, exc_info=True
            )
            db.session.rollback()

    def _delete_pgvector_row(self, memory_id: str) -> None:
        """删除与记忆节点对应的 user_memory 投影行与向量分表行。

        键值互补联动：治理层收到的 memory_id 是「图节点 id」（Neo4j 键）。
        系统路径投影行的 user_memory.id 是独立 uuid、embedding_node_id 才是
        图节点 id；agent_curated 路径两者相同。因此按 embedding_node_id 匹配
        优先，回退按 id 匹配，确保图删则投影行删（向量分表 CASCADE 联动）。

        Args:
            memory_id: 图节点 id（= user_memory.embedding_node_id）
        """
        db = self._get_db()
        if db is None:
            return
        try:
            from internal.model.knowledge import UserMemory

            # 优先按 embedding_node_id 匹配（图节点 id），回退按主键 id 匹配
            target = (
                db.session.query(UserMemory)
                .filter(UserMemory.embedding_node_id == str(memory_id))
                .first()
            )
            if target is None:
                target = self._lookup_memory_row_by_id(memory_id)
            if target is not None:
                # 媒体资产随记忆一起删：资产含图片完整描述/音频全文/视频时间轴，
                # 不删则「删除记忆」可被 media_memory_read 绕过（2026-11-28 审计 P1）。
                from sqlalchemy import text as _text

                db.session.execute(
                    _text("DELETE FROM memory_media_asset WHERE memory_id = :mid"),
                    {"mid": str(target.id)},
                )
                db.session.delete(target)
                db.session.commit()
        except Exception:
            logger.warning(
                "_delete_pgvector_row: 删除失败 memory=%s", memory_id, exc_info=True
            )
            db.session.rollback()

    def _delete_all_pgvector_rows(self, owner_key: str) -> int:
        """删除主体全部 pgvector 向量行，返回删除行数。

        ADMIN-P3c-2：改用 ``MemoryOwnerKey.pg_filter_conditions`` 产出的主体谓词
        （含 ``owner_type``）。此前只比 ``owner_account_id``——admin 主体该列为
        NULL，会**漏删 admin 记忆**（缺口二修复后 admin 行可落库，该漏删已从
        「无害 fail-safe」升级为「admin 记忆无法被 GDPR 删除」）。
        """
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.model.knowledge import UserMemory

        db = self._get_db()
        if db is None:
            return 0
        try:
            owner = MemoryOwnerKey.parse(owner_key)
            conditions = owner.pg_filter_conditions(UserMemory)
            count = db.session.query(UserMemory).filter(*conditions).delete()
            db.session.commit()
            return count
        except Exception:
            logger.warning(
                "_delete_all_pgvector_rows: 删除失败 owner=%s", owner_key, exc_info=True
            )
            return 0

    def _sync_profile_after_delete(self, owner_key: str) -> None:
        """记忆删除后重同步派生画像（best-effort，失败仅告警）。

        画像（Trait/Preference）由显式陈述情景派生；来源情景删除后若不重同步，
        画像会继续渲染已删内容（2026-10-12 实测泄漏）。只对用户主体执行——
        画像/Digest 是用户面读路径。
        """
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey, MemoryOwnerType

            if MemoryOwnerKey.parse(owner_key).owner_type is not MemoryOwnerType.USER:
                return
            from internal.service.memory.profile_graph import ProfileGraphService

            ProfileGraphService(neo4j_driver=self._get_driver()).sync_from_explicit_episodes(
                owner_key
            )
        except Exception:
            logger.warning(
                "_sync_profile_after_delete: 画像重同步失败 owner=%s", owner_key, exc_info=True
            )

    def _clear_user_cache(self, owner_key: str) -> None:
        """清理主体相关 Redis 缓存。

        键必须与实际写入方同源（否则删不掉）：
        - ``memory:digest:v2:{owner_key}`` ← ``DigestManager._cache_key``
          （唯一构造入口 ``build_digest_cache_key``，含输出格式版本，勿再硬编码）
        - ``skill:pool:{owner_key}``    ← ``DigestManager._fetch_skills``
        - ``skill:pool:{owner_key}``    ← ``DigestManager._fetch_skills``
        - ``skill:stats:{owner_key}``   ← ``SkillEmergence``（技能使用统计）
        - 词面倒排索引缓存（``LexicalRecallService.invalidate``）：删除后若不失效，
          TTL 内词面通道仍会把已删记忆内容召回（2026-12-19 缓存新鲜度实测暴露）
        - 查询理解纯函数缓存（``recall_cache.purge_owner``）
        注：``profile:`` 无写入方（画像走 Neo4j），已从白名单移除。
        """
        from internal.service.memory.digest_manager import build_digest_cache_key

        redis_client = self._get_redis()
        if redis_client is None:
            return
        try:
            keys = [
                build_digest_cache_key(owner_key),
                f"skill:pool:{owner_key}",
                f"skill:stats:{owner_key}",
            ]
            for key in keys:
                redis_client.delete(key)
            # 词面索引缓存同步失效（单一失效入口）：否则删/改记忆后 TTL 内仍可被词面召回。
            try:
                from internal.service.memory.lexical_recall import LexicalRecallService

                LexicalRecallService().invalidate(owner_key)
            except Exception:
                logger.debug("_clear_user_cache: 词面索引缓存清理失败", exc_info=True)
            # 召回查询理解缓存（含用户问题文本派生结果）随主体清理；键格式含 owner 段。
            try:
                from internal.service.memory.recall_cache import purge_owner

                purge_owner(owner_key)
            except Exception:
                logger.debug("_clear_user_cache: 召回查询缓存清理失败", exc_info=True)
        except Exception:
            logger.warning("_clear_user_cache: 清理失败 owner=%s", owner_key, exc_info=True)

    def _clear_all_user_cache(self, owner_key: str) -> int:
        """清理主体全部 Redis 缓存键，返回删除数量。

        ⚠️ 约定（P3c-3 缺口十）：新增含主体键的 Redis 键时，主体键**必须**以
        ``:`` 与前后缀分隔（如 ``prefix:{owner}`` / ``prefix:{owner}:suffix``），
        否则不会被本方法的两个通配模式命中，GDPR 清理将静默漏删。
        把主体混入哈希/摘要的键（如 ``schedule_suggestion:{md5}``）天然无法命中，
        需各自实现清理。
        """
        from internal.service.memory.digest_manager import build_digest_cache_key

        redis_client = self._get_redis()
        if redis_client is None:
            return 0
        try:
            keys = []
            patterns = [
                f"*:{owner_key}",       # 尾部为主体键（digest / skill:pool / skill:stats / nudge:prompt …）
                f"*:{owner_key}:*",     # 主体键在中间（nudge:stats:{owner}:{conv} / seed:{owner}:{name}）
                build_digest_cache_key(owner_key),
            ]
            for pattern in patterns:
                keys.extend(redis_client.keys(pattern))
            # 同一键可能被多个模式命中（如 digest 键同时匹配 *:{owner} 与精确前缀）；
            # delete 幂等，但 len() 会重复计数使 stats 偏大（缺口十一）——按序去重。
            keys = list(dict.fromkeys(keys))
            if keys:
                redis_client.delete(*keys)
            return len(keys)
        except Exception:
            logger.warning("_clear_all_user_cache: 清理失败 owner=%s", owner_key, exc_info=True)
            return 0

    def _log_audit(self, action: str, user_id: str, **kwargs) -> None:
        """记录审计日志。"""
        try:
            entry = AuditEntry(
                action=action,
                user_id=user_id,
                memory_id=kwargs.get("memory_id"),
                details={k: v for k, v in kwargs.items() if k != "memory_id"},
                actor="system",
            )

            if self._audit_func is not None:
                self._audit_func(entry)
            else:
                logger.info("审计日志: %s user=%s memory=%s details=%s",
                           action, user_id, kwargs.get("memory_id"),
                           {k: v for k, v in kwargs.items() if k != "memory_id"})
        except Exception:
            logger.error("_log_audit: 记录审计日志失败", exc_info=True)

    def _get_driver(self):
        """获取 Neo4j 驱动，不可用时返回 None。"""
        if self._neo4j_driver is not None:
            return self._neo4j_driver
        try:
            from internal.context import current_app

            driver = current_app.extensions.get("neo4j")
            return driver
        except RuntimeError:
            pass
        try:
            from internal.extension.neo4j_extension import get_driver

            return get_driver()
        except Exception:
            logger.warning("_get_driver: 获取 Neo4j 驱动失败", exc_info=True)
            return None

    def _get_db(self):
        """获取 SQLAlchemy 实例，不可用时返回 None。"""
        if self._db is not None:
            return self._db
        try:
            from internal.context import current_app

            db = current_app.extensions.get("database")
            if db is not None:
                return db
        except RuntimeError:
            pass
        try:
            from internal.extension.database_extension import db

            return db
        except Exception:
            return None

    def _get_redis(self):
        """获取 Redis 客户端，不可用时返回 None。"""
        if self._redis is not None:
            return self._redis
        try:
            from internal.context import current_app

            return current_app.extensions.get("redis")
        except RuntimeError:
            return None
