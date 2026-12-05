"""E1 SkillEmergence 技能涌现器。

从高频行为模式中自动提取可复用技能，执行技能生命周期状态转移
（CANDIDATE→EMERGING→ACTIVE→STALE→DEPRECATED），并通过 LLM 增量更新技能模板。

种子提示机制（记忆写入优化 §5.7）:
    显式 capability 类陈述**不直接创建 Skill**，而是注册为"种子提示"存入 Redis。
    有 positive 种子提示的技能，其 min_pattern_frequency 从 3 降为 1，加速成熟，
    但仍需实际行为验证（用户使用该技能完成任务）才会创建 Skill 节点。
    negative 种子提示将技能加入"避免推荐"列表。

灵感来源：procedural memory（程序性记忆）—— 通过重复练习形成的自动化技能模式。

设计参考:
    docs/prd/memory-system/03-consolidation-skill-policy-api.md §8.1
    docs/prd/memory-system/execution/06-track-e-skill-pool.md E1
    docs/prd/memory-write-optimization-design.md §5.7
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from datetime import UTC, datetime
from typing import Any, Optional

from pydantic import BaseModel, Field

from internal.config.memory_settings import SkillConfig
from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.model.memory_models import SkillStatus
from internal.service.memory.metrics import MetricsCollector

logger = logging.getLogger(__name__)

# SkillStatus 的唯一事实源在 internal.model.memory_models（图内持久化取值、
# 生命周期转移表与前端镜像共用同一集合）。此处只复用，不再本地定义——
# 历史上两处各定义一套，模型层多出 'archived'、少 candidate/deprecated。


class Skill(BaseModel):
    """技能模型。"""

    skill_id: str
    name: str
    description: str = ""
    template: str = ""
    parameters: list[dict] = Field(default_factory=list)
    user_id: str = ""
    status: SkillStatus = SkillStatus.CANDIDATE
    maturity: float = 0.0
    use_count: int = 0
    frequency: int = 0
    # 触发本技能的任务签名（TaskEpisode.task_signature）：技能 ↔ 重复任务 ↔ App 提案
    # 的唯一关联键；即时涌现路径也会尽力回填。
    source_signature: str = ""
    # 技能执行所需能力/工具（P2：Skill→Tool 证据；由提取 LLM 给出，可能为空）
    required_capabilities: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    # 能力指纹（2026-12-03）：与系统技能同构，供选择器**并列召回**。
    #
    # 用户原话：「涌现和系统的 Skills 应该并列，一起交给 LLM 自己判断怎么用。
    # 例如用户自己有一份 A-B-C 的涌现技能，系统也有一份 A-C-B-D，Agent 实际
    # 应该按 A-B-C-D 做，补全用户缺少的 D，同时按照用户的偏好做」
    #
    # 所以涌现技能**不进另一套优先级**，而是与 catalog skill 同一张候选表，
    # 由 LLM 看到两份手册后自行融合。形状同 SkillFingerprint：
    #   {positioning, capabilities[], boundaries[], required_capabilities[]}
    fingerprint: dict[str, Any] = Field(default_factory=dict)
    # 上次重提模板时的累计频次（2026-12-04）：`_should_refresh_template` 的
    # 阶梯判据基线。0 = 从未因语料升级过。必须落库，否则每日巩固会重复升级。
    template_refreshed_at_frequency: int = 0
    first_seen_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    last_updated_at: Optional[datetime] = None
    source_memories: list[str] = Field(default_factory=list)


# ``SkillConfig`` 唯一事实源为 ``internal.config.memory_settings``，
# 本模块直接复用（见顶部 import）。兼容既有 ``from ...skill_emergence import SkillConfig``。


# =========================================================
# 状态转移规则表
# =========================================================

SKILL_TRANSITIONS: dict[SkillStatus, list[SkillStatus]] = {
    SkillStatus.CANDIDATE: [SkillStatus.EMERGING, SkillStatus.DEPRECATED],
    SkillStatus.EMERGING: [SkillStatus.ACTIVE, SkillStatus.CANDIDATE, SkillStatus.DEPRECATED],
    # ACTIVE 可**回退**到 EMERGING（2026-12-05 补）：
    # 成熟度公式修正后，靠"反复出现"升上来的技能会掉回 0.378，
    # 但没有回退路径就一直挂在 ACTIVE（实测：20 个全部 stuck）。
    # 回退到 EMERGING 而非 DEPRECATED 是正确的语义——技能仍可能被用起来，
    # 只是"尚未验证"，不该直接判死。
    SkillStatus.ACTIVE: [
        SkillStatus.STALE,
        SkillStatus.EMERGING,
        SkillStatus.DEPRECATED,
    ],
    SkillStatus.STALE: [SkillStatus.ACTIVE, SkillStatus.DEPRECATED],
    SkillStatus.DEPRECATED: [],
}


def _to_python_datetime(value: Any) -> Optional[datetime]:
    """Neo4j DateTime → Python datetime（Pydantic 不接受 neo4j.time.DateTime）。"""
    if value is None or isinstance(value, datetime):
        return value
    to_native = getattr(value, "to_native", None)
    if callable(to_native):
        try:
            native = to_native()
            if isinstance(native, datetime):
                return native
        except Exception:
            pass
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def _parse_parameters(value: Any) -> list[dict]:
    """还原 Neo4j 里的 parameters（JSON 字符串）；兼容空/异常值。"""
    import json as _json

    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, str) and value.strip():
        try:
            parsed = _json.loads(value)
        except (ValueError, TypeError):
            return []
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []
    return []


def _parse_fingerprint(value: Any) -> dict[str, Any]:
    """还原 Neo4j 里的 fingerprint（JSON 字符串）。

    Neo4j 不支持嵌套 dict 属性，指纹以 JSON 字符串落盘。
    解析失败按空 dict 处理——选择器会回退到 description 旧口径，
    不会让整个技能因为指纹损坏而不可用。
    """
    import json as _json

    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = _json.loads(value)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}



class SkillEmergence:
    """技能涌现器（同步实现）。

    不使用 ``@inject``：通过构造函数接收 Neo4j/Redis 驱动。
    LLM 调用通过 ``LanguageModelService.get_cheap_chat_model()`` 获取。
    """

    def __init__(
        self,
        neo4j_driver=None,
        redis_client=None,
        config: Optional[SkillConfig] = None,
    ) -> None:
        """初始化技能涌现器。

        Args:
            neo4j_driver: Neo4j 驱动（同步）
            redis_client: Redis 客户端（同步），用于技能池缓存
            config: 技能配置，None 时使用默认 SkillConfig()
        """
        self._neo4j_driver = neo4j_driver
        self._redis = redis_client
        self._config = config or SkillConfig()

    def scan_and_emerge(self, owner_key: str) -> list[Skill]:
        """扫描高频行为模式并涌现技能。

        种子提示机制（§5.7）: 有 positive 种子提示的技能，min_pattern_frequency
        从 3 降为 1，加速成熟但仍需行为验证。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            新涌现或更新的技能列表
        """
        patterns = self._scan_high_frequency_patterns(owner_key)
        if not patterns:
            MetricsCollector.update_skill_count(0)
            return []

        # 获取种子提示，用于降低频次阈值
        seed_hints = self._get_seed_hints(owner_key)

        results: list[Skill] = []
        for pattern in patterns:
            pattern_key = pattern.get("pattern", "")
            frequency = int(pattern.get("count", 0) or 0)
            memories = pattern.get("memories") or []
            memory_ids = [
                str(item.get("id") or "")
                for item in memories
                if str(item.get("id") or "").strip()
            ]

            existing = self._find_existing_skill(owner_key, pattern_key)

            if existing is not None:
                # 同签名再次出现：只更新证据/频次，不把"再次涌现"当实际使用
                updated = self._update_skill(
                    existing,
                    {
                        "frequency": frequency,
                        "memory_ids": memory_ids,
                        "source_signature": pattern_key,
                    },
                    new_memories=memories,
                )
                if updated is not None:
                    # **语料驱动升级**（2026-12-04 用户反馈修正）
                    #
                    # 此前的唯一升级入口是 `refresh_skill_for_tools`，而它只被
                    # 「管理员审批装工具」触发——等于说用户的私有技能只能靠
                    # 管理员装工具才升级，这与他日常怎么用完全无关。
                    #
                    # 现在补上正确的主路径：**积累到足够新语料就重提模板**。
                    # 判据用 `frequency`（该模式累计出现次数）的阶梯，避免每轮
                    # 巩固都跑一次 LLM（成本 × 用户数 × 每日）：
                    #   3 → 10 → 30 → 100 → 300 ...（几何递增，越成熟越省）
                    if self._should_refresh_template(updated, frequency):
                        refreshed = self.refresh_skill_for_tools(
                            owner_key,
                            pattern_key,
                            available_tools=None,
                        )
                        if refreshed is not None:
                            updated = refreshed
                results.append(updated)
                continue

            # 新技能阈值：positive 种子降为 1，否则沿用配置（默认 3）
            min_freq = self._config.min_pattern_frequency
            seed = self._match_seed_hint(seed_hints, pattern_key)
            if seed and seed.get("polarity") == "positive":
                min_freq = 1
            if frequency < min_freq or not memories:
                continue

            new_skill = self._extract_template(memories)
            if new_skill is None:
                continue
            new_skill.user_id = owner_key
            new_skill.source_signature = pattern_key
            new_skill.frequency = frequency
            new_skill.source_memories = memory_ids
            new_skill.first_seen_at = datetime.now(UTC)
            new_skill.last_updated_at = datetime.now(UTC)
            new_skill.status = self._transition_status(new_skill)
            self._persist_skill(new_skill)
            results.append(new_skill)

        MetricsCollector.update_skill_count(len(results))
        return results

    # =========================================================
    # 种子提示（§5.7）
    # =========================================================

    def register_seed_hint(
        self,
        owner_key: str,
        skill_name: str,
        polarity: str,
        source: str = "explicit_statement",
    ) -> bool:
        """注册显式能力陈述作为种子提示，不创建 Skill 节点。

        polarity=positive → 该技能的 min_pattern_frequency 从 3 降为 1
        polarity=negative → 该技能加入"避免推荐"列表

        种子提示存入 Redis，TTL=90 天。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）
            skill_name: 技能/能力名称（显式陈述的 subject）
            polarity: 'positive' 或 'negative'
            source: 来源标记，默认 'explicit_statement'

        Returns:
            注册成功返回 True
        """
        if not self._redis or not skill_name:
            return False
        try:
            key = f"seed:{owner_key}:{skill_name}"
            value = json.dumps(
                {
                    "polarity": polarity,
                    "source": source,
                    "created_at": datetime.now(UTC).isoformat(),
                },
                ensure_ascii=False,
            )
            self._redis.setex(key, 90 * 86400, value)  # 90 天 TTL
            logger.info(
                "种子提示已注册: owner=%s skill=%s polarity=%s",
                owner_key,
                skill_name,
                polarity,
            )
            return True
        except Exception:
            logger.warning("register_seed_hint: 注册失败", exc_info=True)
            return False

    def _get_seed_hints(self, owner_key: str) -> dict[str, dict]:
        """获取主体的所有种子提示。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            {skill_name: {"polarity": ..., "source": ..., "created_at": ...}}
        """
        if not self._redis:
            return {}
        try:
            pattern = f"seed:{owner_key}:*"
            keys = self._redis.keys(pattern)
            hints: dict[str, dict] = {}
            for key in keys:
                raw = self._redis.get(key)
                if not raw:
                    continue
                text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                data = json.loads(text)
                # key 格式: seed:{owner_key}:{skill_name}
                # owner_key 自身可能含 ':'（admin:{uuid}[:{agent}]），故不能按
                # 冒号段数拆——必须按已解析的主体键前缀精确切掉，否则 admin 键下
                # skill_name 会得到 '{uuid}:{skill}' 而非 skill 名（P3c-3）。
                prefix = f"seed:{owner_key}:"
                key_str = key.decode("utf-8") if isinstance(key, bytes) else key
                skill_name = key_str[len(prefix):] if key_str.startswith(prefix) else ""
                if skill_name:
                    hints[skill_name] = data
            return hints
        except Exception:
            logger.warning("_get_seed_hints: 获取失败", exc_info=True)
            return {}

    @staticmethod
    def _match_seed_hint(seed_hints: dict[str, dict], pattern_key: str) -> Optional[dict]:
        """匹配模式键与种子提示（支持 CONTAINS 模糊匹配）。

        Args:
            seed_hints: _get_seed_hints 返回的字典
            pattern_key: 行为模式键

        Returns:
            匹配的种子提示 dict，无匹配返回 None
        """
        if not seed_hints or not pattern_key:
            return None
        # 精确匹配优先
        if pattern_key in seed_hints:
            return seed_hints[pattern_key]
        # 模糊匹配：pattern_key 包含 seed skill_name 或反之
        pk_lower = pattern_key.lower()
        for skill_name, hint in seed_hints.items():
            sn_lower = skill_name.lower()
            if sn_lower in pk_lower or pk_lower in sn_lower:
                return hint
        return None

    # =========================================================
    # 内部方法
    # =========================================================

    def _scan_high_frequency_patterns(self, owner_key: str) -> list[dict]:
        """从重复任务片段（TaskEpisode）提取候选技能模式。

        为什么不再按 `Episode.content` 完全相等分组（2026-11-27）：
        自然语言摘要几乎不会逐字重复，旧实现长期返回空；而 TaskEpisode 的
        `task_signature` 已经做了归一化，且与 App 自进化共用同一聚类口径。
        技能只服务用户主体；admin 主体没有 account_id，直接返回空。
        """
        owner = MemoryOwnerKey.parse(owner_key)
        account_id = owner.owner_account_id
        if account_id is None:
            return []
        try:
            from datetime import timedelta

            from sqlalchemy import func

            from internal.extension.database_extension import db
            from internal.model.task_episode import TaskEpisode

            window_days = max(int(self._config.pattern_window_days), 1)
            cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=window_days)
            rows = (
                db.session.query(
                    TaskEpisode.task_signature,
                    func.count().label("count"),
                )
                .filter(
                    TaskEpisode.account_id == account_id,
                    TaskEpisode.created_at >= cutoff,
                    TaskEpisode.task_signature != "",
                )
                .group_by(TaskEpisode.task_signature)
                .having(func.count() >= 1)
                .order_by(func.count().desc())
                .limit(20)
                .all()
            )
            patterns: list[dict] = []
            for signature, count in rows:
                signature_text = str(signature or "").strip()
                if len(signature_text) < 4:
                    continue
                samples = (
                    db.session.query(
                        TaskEpisode.message_id,
                        TaskEpisode.query_excerpt,
                        TaskEpisode.tool_calls,
                        TaskEpisode.created_at,
                    )
                    .filter(
                        TaskEpisode.account_id == account_id,
                        TaskEpisode.task_signature == signature_text,
                        TaskEpisode.created_at >= cutoff,
                    )
                    .order_by(TaskEpisode.created_at.desc())
                    .limit(10)
                    .all()
                )
                memories = []
                for message_id, excerpt, tool_calls, created_at in samples:
                    content = str(excerpt or "").strip() or signature_text
                    if tool_calls:
                        content = f"{content}\n（本任务工具调用 {int(tool_calls)} 次）"
                    memories.append(
                        {
                            "id": str(message_id or ""),
                            "content": content,
                            "created_at": created_at,
                        }
                    )
                if not memories:
                    continue
                patterns.append(
                    {
                        "pattern": signature_text,
                        "count": int(count or 0),
                        "keys": [item["id"] for item in memories],
                        "memories": memories,
                    }
                )
            return patterns
        except Exception:
            logger.warning("_scan_high_frequency_patterns: 查询失败", exc_info=True)
            return []

    def _find_existing_skill(self, owner_key: str, pattern_key: str) -> Optional[Skill]:
        """查找已有技能（status IN candidate/emerging/active 且 name CONTAINS pattern_key）。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）
            pattern_key: 行为模式键
        """
        if not pattern_key:
            return None

        driver = self._get_driver()
        if driver is None:
            return None

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (s:Skill)
            WHERE {owner.neo4j_filter_condition("s")}
              AND s.status IN ['candidate', 'emerging', 'active']
              AND (s.source_signature = $pattern_key OR s.name CONTAINS $pattern_key)
            RETURN s
            LIMIT 1
            """

            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"pattern_key": pattern_key[:50], **owner.neo4j_props()},
                )
                record = result.single()

            if record is None:
                return None

            node = record.get("s", {})
            return self._node_to_skill(node)
        except Exception:
            logger.warning("_find_existing_skill: 查询失败", exc_info=True)
            return None

    def cross_owner_stats(self, signature: str) -> dict:
        """同签名技能跨主体统计（供 App 审批展示隐私来源，不自动公开）。"""
        signature_text = str(signature or "").strip()
        if not signature_text:
            return {"owners": 0, "skills": 0, "use_count": 0}
        driver = self._get_driver()
        if driver is None:
            return {"owners": 0, "skills": 0, "use_count": 0}
        try:
            cypher = """
            MATCH (s:Skill)
            WHERE s.source_signature = $signature
              AND s.status IN ['active', 'emerging']
              AND s.user_id IS NOT NULL
            RETURN count(DISTINCT s.user_id) AS owners,
                   count(s) AS skills,
                   sum(coalesce(s.use_count, 0)) AS use_count
            """
            with driver.session() as session:
                record = session.run(
                    cypher, {"signature": signature_text[:255]}
                ).single()
            if record is None:
                return {"owners": 0, "skills": 0, "use_count": 0}
            return {
                "owners": int(record.get("owners") or 0),
                "skills": int(record.get("skills") or 0),
                "use_count": int(record.get("use_count") or 0),
            }
        except Exception:
            logger.warning("cross_owner_stats: 查询失败", exc_info=True)
            return {"owners": 0, "skills": 0, "use_count": 0}

    def list_owner_skills(
        self,
        owner_key: str,
        *,
        statuses: tuple[str, ...] = ("active", "emerging"),
        limit: int = 8,
    ) -> list[Skill]:
        """列出主体当前可用技能（按使用/成熟度排序）。"""
        driver = self._get_driver()
        if driver is None:
            return []
        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (s:Skill)
            WHERE {owner.neo4j_filter_condition("s")}
              AND s.status IN $statuses
              AND coalesce(s.is_active, true) <> false
            RETURN s
            ORDER BY s.use_count DESC, s.maturity DESC
            LIMIT $limit
            """
            with driver.session() as session:
                records = list(
                    session.run(
                        cypher,
                        {
                            "statuses": list(statuses),
                            "limit": max(1, int(limit)),
                            **owner.neo4j_props(),
                        },
                    )
                )
            return [
                skill
                for skill in (
                    self._node_to_skill(record.get("s", {})) for record in records
                )
                if skill is not None
            ]
        except Exception:
            logger.warning("list_owner_skills: 查询失败", exc_info=True)
            return []

    def skill_gap_evidence(
        self,
        owner_key: str,
        signature: str = "",
        *,
        limit: int = 3,
    ) -> dict:
        """把能力缺口关联到主体技能（Tool 获取证据链）。

        优先按任务签名精确命中；无签名/未命中时附上最近可用技能列表。
        返回可并入 ``CapabilityGapEvent.evidence`` 的 JSON 字段。
        """
        try:
            skills = self.list_owner_skills(owner_key, limit=limit)
            if signature:
                matched = [
                    item
                    for item in skills
                    if str(item.source_signature or "") == str(signature)
                ]
                if matched:
                    skills = matched + [item for item in skills if item not in matched]
            if not skills:
                return {}
            return {
                "skill_ids": [item.skill_id for item in skills[:limit]],
                "skill_names": [item.name for item in skills[:limit]],
                "skill_source_signatures": [
                    item.source_signature for item in skills[:limit]
                ],
                "skill_source_owners": {
                    item.skill_id: self.cross_owner_stats(
                        item.source_signature
                    ).get("owners", 0)
                    for item in skills[:limit]
                    if item.source_signature
                },
                # 供工具安装后的技能刷新任务定位主体（仅服务端证据，不对外展示）
                "skill_owner_keys": {
                    item.skill_id: item.user_id for item in skills[:limit]
                },
                "skill_refs": [
                    {
                        "skill_id": item.skill_id,
                        "name": item.name,
                        "owner_key": item.user_id,
                        "source_signature": item.source_signature,
                    }
                    for item in skills[:limit]
                ],
            }
        except Exception:
            logger.warning("skill_gap_evidence: 构建失败", exc_info=True)
            return {}

    def refresh_skill_for_tools(
        self,
        owner_key: str,
        signature: str,
        *,
        available_tools: Optional[list[str]] = None,
    ) -> Optional[Skill]:
        """工具安装后按同一任务签名重提技能模板（保留 id/状态/使用计数）。

        只刷新模板/参数/所需能力，不改变技能归属与生命周期；失败返回 None。
        """
        signature_text = str(signature or "").strip()
        if not signature_text:
            return None
        patterns = self._scan_high_frequency_patterns(owner_key)
        pattern = next(
            (item for item in patterns if item.get("pattern") == signature_text),
            None,
        )
        if pattern is None or not pattern.get("memories"):
            return None
        existing = self._find_existing_skill(owner_key, signature_text)
        if existing is None:
            return None
        refreshed = self._extract_template(
            pattern["memories"], available_tools=available_tools
        )
        if refreshed is None:
            return None
        existing.name = refreshed.name or existing.name
        existing.description = refreshed.description or existing.description
        existing.template = refreshed.template or existing.template
        existing.parameters = refreshed.parameters or existing.parameters
        existing.required_capabilities = (
            refreshed.required_capabilities or existing.required_capabilities
        )
        existing.required_tools = refreshed.required_tools or existing.required_tools
        # 指纹随模板一起刷新（2026-12-03）：自升级会重写 template/description，
        # 旧指纹描述的就是旧流程——不刷新会让召回把用户导向过时步骤。
        # 成本：同一次 LLM 调用已覆盖（不额外请求）；**平台承担**
        # （2026-12-04 用户决策：记忆巩固全链路 billable=False）。
        existing.fingerprint = refreshed.fingerprint or existing.fingerprint
        existing.source_signature = signature_text
        existing.frequency = max(
            int(existing.frequency or 0), int(pattern.get("count") or 0)
        )
        existing.source_memories = list(
            dict.fromkeys(
                [
                    *(existing.source_memories or []),
                    *(pattern.get("keys") or []),
                ]
            )
        )[:20]
        # 记录本次升级对应的累计频次：`_should_refresh_template` 以此为阶梯基线，
        # 不落库会导致每日巩固在同一频次上重复升级（成本 × 用户数 × 天）。
        existing.template_refreshed_at_frequency = max(
            int(existing.template_refreshed_at_frequency or 0),
            int(pattern.get("count") or 0),
        )
        existing.maturity = self._compute_maturity(existing)
        existing.last_updated_at = datetime.now(UTC)
        existing.status = self._transition_status(existing)
        self._persist_skill(existing)
        return existing

    def find_active_skill_by_signature(
        self, owner_key: str, signature: str
    ) -> Optional[Skill]:
        """按任务签名取该主体已验证（ACTIVE）的技能；不存在返回 None。

        App 自进化用它把“重复任务 + 已验证流程”合成完整草稿；只取 ACTIVE
        避免把刚涌现、尚未验证的候选流程固化进平台 App。
        """
        signature_text = str(signature or "").strip()
        if not signature_text:
            return None
        driver = self._get_driver()
        if driver is None:
            return None
        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (s:Skill)
            WHERE {owner.neo4j_filter_condition("s")}
              AND s.source_signature = $signature
              AND s.status = 'active'
              AND coalesce(s.is_active, true) <> false
            RETURN s
            LIMIT 1
            """
            with driver.session() as session:
                record = session.run(
                    cypher,
                    {"signature": signature_text[:255], **owner.neo4j_props()},
                ).single()
            if record is None:
                return None
            return self._node_to_skill(record.get("s", {}))
        except Exception:
            logger.warning("find_active_skill_by_signature: 查询失败", exc_info=True)
            return None

    def _fetch_memories(
        self, memory_ids: list[str], owner_key: str = ""
    ) -> list[dict]:
        """批量获取记忆内容（按主体谓词限定，防跨主体取数）。

        Args:
            memory_ids: 记忆节点 id 列表
            owner_key: 主体键；非空时追加归属谓词（只取本主体节点）
        """
        if not memory_ids:
            return []

        driver = self._get_driver()
        if driver is None:
            return []

        try:
            where = ""
            props: dict = {}
            if owner_key:
                owner = MemoryOwnerKey.parse(owner_key)
                where = f"AND {owner.neo4j_filter_condition('n')}"
                props = owner.neo4j_props()
            cypher = f"""
            UNWIND $ids AS mid
            MATCH (n) WHERE (n:MemoryNode OR n:Episode) AND (n.node_id = mid OR n.id = mid)
              {where}
            RETURN n.node_id AS id, n.content AS content, n.created_at AS created_at
            """

            with driver.session() as session:
                result = session.run(cypher, ids=memory_ids, **props)
                records = list(result)

            return [
                {
                    "id": record.get("id", ""),
                    "content": record.get("content", ""),
                    "created_at": record.get("created_at"),
                }
                for record in records
            ]
        except Exception:
            logger.warning("_fetch_memories: 查询失败", exc_info=True)
            return []

    def _extract_template(
        self,
        pattern_memories: list[dict],
        *,
        available_tools: Optional[list[str]] = None,
    ) -> Optional[Skill]:
        """使用 LLM 从重复行为序列提取技能模板。

        ``available_tools`` 用于工具安装后的技能刷新：把新可用工具名告诉模型，
        但明确要求不确定时不得编造。
        """
        if not pattern_memories:
            return None

        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.memory.llm_activity_probe import (
                LLMActivityProbe,
                LLMActivityTimeoutError,
            )

            # 取前 10 条拼接
            sequences_text = "\n".join(
                f"- {m.get('content', '')}"
                for m in pattern_memories[:10]
            )

            from internal.service.system_prompt_library_service import SystemPromptLibraryService

            prompt = SystemPromptLibraryService().get_prompt_or_default(
                "memory_skill_extraction_prompt"
            ).format(
                sequences=sequences_text,
                available_tools="\n".join(
                    f"- {name}" for name in (available_tools or [])[:20]
                )
                or "（无新增工具）",
            )

            llm = LanguageModelService.get_feature_model("memory_skill_emergence")
            response = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_skill_emergence"
            )
            content = response.content if hasattr(response, "content") else str(response)

            data = json.loads(content)

            name = data.get("name", "")
            if not name:
                logger.info("_extract_template: LLM 未给出技能名，使用规则兜底模板")
                return self._fallback_template(
                    pattern_memories, available_tools=available_tools
                )

            skill_id = f"skill_{hashlib.md5(name.encode('utf-8')).hexdigest()[:12]}"

            # 能力指纹（2026-12-03）：**在同一次 LLM 调用里顺带产出**——
            # 用户决策「直接在升级的时候扣用户的算力升级就完事了，
            # 在同一次调用里顺带产出确实可行」。
            # 因此这里不额外发起 LLM 请求，只解析同一个 JSON 里的 fingerprint 块。
            fingerprint = _parse_fingerprint(data.get("fingerprint"))

            return Skill(
                skill_id=skill_id,
                name=name,
                description=data.get("description", ""),
                template=data.get("template", ""),
                parameters=data.get("parameters", []) or [],
                required_capabilities=[
                    str(item).strip()[:120]
                    for item in (data.get("required_capabilities") or [])
                    if str(item).strip()
                ][:8],
                required_tools=[
                    str(item).strip()[:120]
                    for item in (data.get("required_tools") or [])
                    if str(item).strip()
                ][:8],
                fingerprint=fingerprint,
                status=SkillStatus.CANDIDATE,
                use_count=0,
                maturity=0.0,
            )
        except LLMActivityTimeoutError as exc:
            logger.warning(
                "_extract_template: LLM 探针检测到死机，终止写入（不写垃圾）: %s",
                exc,
            )
            logger.info("_extract_template: 改用规则兜底模板")
            return self._fallback_template(
                pattern_memories, available_tools=available_tools
            )
        except Exception:
            logger.warning("_extract_template: LLM 提取失败", exc_info=True)
            logger.info("_extract_template: 改用规则兜底模板")
            return self._fallback_template(
                pattern_memories, available_tools=available_tools
            )

    def _fallback_template(
        self,
        pattern_memories: list[dict],
        *,
        available_tools: Optional[list[str]] = None,
    ) -> Optional[Skill]:
        """LLM 不可用/输出不可用时的规则兜底：仍产出可读技能模板。

        质量低于 LLM 提取，但避免「技能涌现静默为空」；成熟度低会自然停留在
        低频/候选状态，不会假装高频能力。
        """
        samples = [
            str(item.get("content") or "").strip()
            for item in (pattern_memories or [])[:5]
            if str(item.get("content") or "").strip()
        ]
        if not samples:
            return None
        base = samples[0][:60]
        name = f"重复流程：{base}"[:64]
        steps = "\n".join(f"{i + 1}) {s[:160]}" for i, s in enumerate(samples[:3]))
        template = (
            f"处理「{base}」这类重复任务时：\n"
            f"1) 先确认输入是否完整（主题/时间范围/输出格式）；\n"
            f"2) 参考最近执行：\n{steps}\n"
            f"3) 用可用工具获取真实数据后按固定结构输出；\n"
            f"4) 完成后说明结果位置。"
        )
        skill_id = f"skill_{hashlib.md5(name.encode('utf-8')).hexdigest()[:12]}"
        return Skill(
            skill_id=skill_id,
            name=name,
            description=f"由重复任务自动沉淀（规则兜底）：{base}",
            template=template,
            parameters=[],
            required_capabilities=[],
            required_tools=[str(t) for t in (available_tools or [])][:8],
            status=SkillStatus.CANDIDATE,
            use_count=0,
            maturity=0.0,
        )

    @staticmethod
    def _should_refresh_template(skill: Skill, frequency: int) -> bool:
        """是否该用**新语料**重提技能模板（纯函数，可单测）。

        背景（2026-12-04 用户反馈）：
        > 「如果用户的技能是一个独属于自己的 Skills，升级不应该是拿到平时
        >  工作时候的语料来升级它吗」

        此前唯一入口是 `refresh_skill_for_tools`（由管理员审批装工具触发）——
        与用户日常使用无关，这是设计错误。正确主路径是：**语料积累够了就升级**。

        为什么用阶梯而不是每轮都升：
        巩固是每日批处理且遍历所有活跃用户，每轮重提 = 一次 LLM 调用/技能/天。
        按累计频次几何递增触发：3 → 10 → 30 → 100 → 300 → 1000 ...
        - 新技能（freq 3-10）语料还不够多，等；
        - 成熟技能（freq 数百）证据已足，隔很久才需要再对齐一次。

        副作用是好的：用户用得越多 → 升级越及时；不用的技能 → 不烧 LLM。

        Args:
            skill: 已存在的技能（读 `refresh_frequency` 记录上次升级时的频次）
            frequency: 该模式当前累计出现次数

        Returns:
            是否应重提模板
        """
        current = max(int(frequency or 0), 0)
        if current <= 0:
            return False
        last = int(getattr(skill, "template_refreshed_at_frequency", 0) or 0)
        # 阶梯：3, 10, 30, 100, 300, 1000...
        # 求「上一次基线之后的下一个档位」：last=0 → 3；last=3 → 10；last=10 → 30
        threshold = 3
        while threshold <= last:
            threshold *= 3
        return current >= threshold

    def _update_skill(
        self,
        existing: Skill,
        new_evidence: dict,
        *,
        new_memories: Optional[list[dict]] = None,
    ) -> Optional[Skill]:
        """根据新的重复任务证据增量更新已有技能。

        注意：再次涌现 != 实际使用。``use_count`` 只由 ``bump_use``（真实加载/使用）
        增加；这里仅刷新 frequency / 证据 / 成熟度，避免成熟度被巩固频率灌水。
        """
        try:
            new_freq = new_evidence.get("frequency", existing.frequency)
            existing.frequency = max(existing.frequency, int(new_freq or 0))
            existing.last_updated_at = datetime.now(UTC)

            memory_ids = new_evidence.get("memory_ids", [])
            if memory_ids:
                existing.source_memories = list(
                    dict.fromkeys([*(existing.source_memories or []), *memory_ids])
                )[:20]
            signature = str(new_evidence.get("source_signature") or "").strip()
            if signature:
                existing.source_signature = signature

            existing.maturity = self._compute_maturity(existing)

            evidence_memories = new_memories
            if evidence_memories is None and len(memory_ids) > 2:
                evidence_memories = self._fetch_memories(memory_ids[:5])
            if evidence_memories and len(evidence_memories) > 2:
                action = self._llm_update_judgment(existing, memories=evidence_memories)
                if action == "deprecate":
                    existing.status = SkillStatus.DEPRECATED

            existing.status = self._transition_status(existing)
            self._persist_skill(existing)
            return existing
        except Exception:
            logger.warning("_update_skill: 更新失败", exc_info=True)
            return existing

    def _llm_update_judgment(
        self,
        skill: Skill,
        new_memory_ids: Optional[list[str]] = None,
        *,
        memories: Optional[list[dict]] = None,
    ) -> str:
        """调用 LLM 判断技能更新操作（keep/update/deprecate）。"""
        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.memory.llm_activity_probe import (
                LLMActivityProbe,
                LLMActivityTimeoutError,
            )

            if memories is None:
                memories = self._fetch_memories((new_memory_ids or [])[:5])
            new_evidence_text = "\n".join(f"- {m.get('content', '')}" for m in memories)

            from internal.service.system_prompt_library_service import SystemPromptLibraryService

            prompt = SystemPromptLibraryService().get_prompt_or_default(
                "memory_skill_update_prompt"
            ).format(
                name=skill.name,
                description=skill.description,
                template=skill.template,
                new_evidence=new_evidence_text,
            )

            llm = LanguageModelService.get_feature_model("memory_skill_emergence")
            response = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_skill_emergence"
            )
            content = response.content if hasattr(response, "content") else str(response)

            data = json.loads(content)
            return data.get("action", "keep")
        except LLMActivityTimeoutError as exc:
            logger.warning(
                "_llm_update_judgment: LLM 探针检测到死机，默认 keep（不写垃圾）: %s",
                exc,
            )
            return "keep"
        except Exception:
            logger.warning("_llm_update_judgment: LLM 判断失败，默认 keep", exc_info=True)
            return "keep"

    def _compute_maturity(self, skill: Skill) -> float:
        """计算技能成熟度（[0, 1] 范围）。

        公式（2026-12-05 修正与 docstring 对齐 + 修未使用反加分）::

            freq_factor   = log1p(frequency) / log(10)
            usage_factor  = log1p(use_count) / log(20)
            recency_factor = 0.9 ** days_since_last_use（从未使用 = 0）
            raw = freq_factor * 0.4 + usage_factor * 0.4 + recency_factor * 0.2
            maturity = sigmoid(5 * (raw - 0.5))

        ## 为什么改权重（0.5/0.3 → 0.4/0.4）

        docstring 一直写的是 0.4/0.4，实现却是 0.5/0.3——频次盖过真实使用。
        实测（2026-12-05）：`freq=20, use_count=0`（**一次都没被用过**）算出
        maturity=0.859，直接越过 0.7 门槛升 ACTIVE。20 个涌现技能里 19 个
        靠"反复出现"就升了级，"用得多才成熟"的语义完全失效。

        ## 为什么从未使用 recency 改为 0

        原实现 `last_used_at is None → recency_factor = 1.0`（满分行）——
        语义反了：**没被用过**反而拿到最高的新鲜度分。改为 0 后，
        `freq=20, use=0` 的成熟度降到 0.536，不会升 ACTIVE；
        而 `use=5` 能到 0.912。这才符合"技能要被真正用起来才算成熟"。

        注：`freq` 仍保留 0.4 的权重——高频出现说明用户的**行为模式稳定**，
        具备成为技能的潜力，只是"有潜力"不等于"已验证"。
        """
        # freq_factor 封顶到 1.0：log1p(10)/log(10)=1.04 已到顶，
        # 即"出现 10 次以上"在**频次维度**算满分，再高不再加分。
        # 为什么必须封顶（2026-12-05 实测）：不封顶时 freq=50 → 1.70，
        # 单靠这一项就 0.68 > 0.5 中点，`use=0` 也能算出 0.714 升 ACTIVE。
        # 封顶后 freq 的作用是"够不够格成为候选"，把"是否已验证"交给 usage_factor。
        freq_factor = min(math.log1p(skill.frequency) / math.log(10), 1.0)

        usage_factor = math.log1p(skill.use_count) / math.log(20)

        if skill.last_used_at is not None:
            now = datetime.now(UTC)
            if isinstance(skill.last_used_at, datetime):
                days_since = (now - skill.last_used_at).days
            else:
                days_since = 0
            recency_factor = 0.9 ** days_since
        elif int(skill.use_count or 0) > 0:
            # 有使用记录但缺 last_used_at（老数据/计数来自 Redis flush 未带时间）：
            # 不能当"从未使用"处理——那样会把用过 7 次的技能判成不成熟。
            # 取中值 0.5 表示"用过但新鲜度未知"，避免误伤。
            recency_factor = 0.5
        else:
            # 真正从未使用（use_count=0 且无时间）：不给新鲜度分。
            # 原实现给 1.0 是反的（没被用过反而拿满分），见 docstring。
            recency_factor = 0.0

        raw = freq_factor * 0.4 + usage_factor * 0.4 + recency_factor * 0.2
        maturity = 1.0 / (1.0 + math.exp(-5.0 * (raw - 0.5)))

        return max(0.0, min(1.0, maturity))

    def _transition_status(self, skill: Skill) -> SkillStatus:
        """根据当前状态和属性执行状态转移。"""
        current = skill.status

        # CANDIDATE + template 非空 → EMERGING
        if current == SkillStatus.CANDIDATE and skill.template:
            if SkillStatus.EMERGING in SKILL_TRANSITIONS.get(current, []):
                return SkillStatus.EMERGING

        # EMERGING + maturity >= active_threshold → ACTIVE
        if current == SkillStatus.EMERGING and skill.maturity >= self._config.maturity_active_threshold:
            if SkillStatus.ACTIVE in SKILL_TRANSITIONS.get(current, []):
                return SkillStatus.ACTIVE

        # ACTIVE + last_used_at 距今 > stale_days → STALE
        if current == SkillStatus.ACTIVE and skill.last_used_at is not None:
            if isinstance(skill.last_used_at, datetime):
                days_since = (datetime.now(UTC) - skill.last_used_at).days
                if days_since > self._config.stale_days:
                    if SkillStatus.STALE in SKILL_TRANSITIONS.get(current, []):
                        return SkillStatus.STALE

        # ACTIVE + 成熟度跌破门槛 → 回退 EMERGING（2026-12-05 补）
        #
        # 语义：`ACTIVE` 的含义是"已被真实使用验证"；若重算后成熟度掉到
        # `maturity_active_threshold` 以下（典型：从未被用过、或久未使用衰减），
        # 它就不该再顶着 ACTIVE 参与召回——应回到"候选待验证"。
        #
        # 为什么不直接 DEPRECATED：技能本身可能仍是对的，只是证据不足；
        # 判死会丢掉用户积累的行为模式。回退 EMERGING 后，下一次被用到
        # 就能凭 usage_factor 重新升回 ACTIVE。
        if current == SkillStatus.ACTIVE:
            if skill.maturity < self._config.maturity_active_threshold:
                if SkillStatus.EMERGING in SKILL_TRANSITIONS.get(current, []):
                    return SkillStatus.EMERGING

        # STALE + 最近 24h 内使用 → ACTIVE
        if current == SkillStatus.STALE and skill.last_used_at is not None:
            if isinstance(skill.last_used_at, datetime):
                hours_since = (datetime.now(UTC) - skill.last_used_at).total_seconds() / 3600
                if hours_since < 24:
                    if SkillStatus.ACTIVE in SKILL_TRANSITIONS.get(current, []):
                        return SkillStatus.ACTIVE

        return current

    def _persist_skill(self, skill: Skill) -> None:
        """持久化技能到 Neo4j 并失效 Redis 缓存。

        归属属性（用户态 `user_id`，admin 态 `admin_user_id` [+ `agent_id`]）
        由 `MemoryOwnerKey.neo4j_props()` 决定，经 `SET s += $owner_props` 写入。

        Args:
            skill: 待持久化技能（`skill.user_id` 承载跨层主体键）
        """
        driver = self._get_driver()
        if driver is None:
            return

        try:
            owner = MemoryOwnerKey.parse(skill.user_id)
            # 归属并入 MERGE 模式：否则不同主体的同名技能算出同一 skill_id
            # （md5(name)），会被合并成同时带两种归属属性的混装节点（P3b 缺口五）。
            owner_pattern = ", ".join(
                f"{name}: ${name}" for name in owner.neo4j_props()
            )
            cypher = f"""
            MERGE (s:Skill {{id: $skill_id, {owner_pattern}}})
            SET s.skill_id = $skill_id,
                s.name = $name,
                s.description = $description,
                s.template = $template,
                s.parameters = $parameters,
                s.status = $status,
                s.maturity = $maturity,
                s.use_count = $use_count,
                s.frequency = $frequency,
                s.source_signature = $source_signature,
                s.first_seen_at = $first_seen_at,
                s.last_used_at = $last_used_at,
                s.last_updated_at = $last_updated_at,
                s.source_memories = $source_memories,
                s.required_capabilities = $required_capabilities,
                s.required_tools = $required_tools,
                s.fingerprint = $fingerprint,
                s.template_refreshed_at_frequency = $template_refreshed_at_frequency
            SET s += $owner_props
            """

            with driver.session() as session:
                session.run(
                    cypher,
                    {
                        "skill_id": skill.skill_id,
                        "name": skill.name,
                        "description": skill.description,
                        "template": skill.template,
                        # Neo4j 属性不支持 list[map]：parameters 以 JSON 字符串落库，
                        # 读取时再还原；否则带参数的技能持久化会静默失败（22N01）。
                        "parameters": json.dumps(
                            skill.parameters or [], ensure_ascii=False
                        ),
                        "status": skill.status.value,
                        "maturity": skill.maturity,
                        "use_count": skill.use_count,
                        "frequency": skill.frequency,
                        "source_signature": skill.source_signature,
                        "first_seen_at": skill.first_seen_at,
                        "last_used_at": skill.last_used_at,
                        "last_updated_at": skill.last_updated_at,
                        "source_memories": skill.source_memories,
                        "required_capabilities": skill.required_capabilities,
                        "required_tools": skill.required_tools,
                        # 指纹同样只能存字符串（Neo4j 不支持嵌套 map，
                        # 与 parameters 同一限制）；读取侧 _parse_fingerprint 还原。
                        # 空指纹写 "{}" 而不是 null：读取时统一走 JSON 解析。
                        "fingerprint": json.dumps(
                            skill.fingerprint or {}, ensure_ascii=False
                        ),
                        "template_refreshed_at_frequency": int(
                            getattr(skill, "template_refreshed_at_frequency", 0) or 0
                        ),
                        "owner_props": owner.neo4j_props(),
                        **owner.neo4j_props(),
                    },
                ).consume()

            # 失效 Digest 的 Tier0 缓存（未显式注入 Redis 时回退全局客户端）
            redis_client = self._get_redis()
            if redis_client is not None:
                try:
                    redis_client.delete(f"skill:pool:{skill.user_id}")
                except Exception:
                    logger.warning("_persist_skill: Redis 缓存失效失败", exc_info=True)
            # 与 Skills 同源：同步个人 SkillPackage（失败不阻断 Neo4j 技能）
            self._sync_skill_package(skill)
        except Exception:
            logger.warning("_persist_skill: 持久化失败", exc_info=True)

    def _sync_skill_package(self, skill: Skill) -> None:
        """涌现技能与 Skills 同源：写入/更新个人 SkillPackage（prompt 型）。

        归属 ``owner_account_id``：仅技能主体可见/可绑定；他人只能通过引用该技能的
        已发布 App（用户分身的载体）间接使用。失败静默——Neo4j 技能仍可用。
        """
        template = str(skill.template or "").strip()
        if not template:
            return
        try:
            from app.http.app import injector
            from internal.service.skill_service import SkillService

            owner = MemoryOwnerKey.parse(skill.user_id)
            account_id = owner.owner_account_id
            if account_id is None:
                return
            signature = str(skill.source_signature or skill.name or skill.skill_id)
            source_key = (
                f"emerged:{account_id}:"
                f"{hashlib.md5(signature.encode('utf-8')).hexdigest()[:12]}"
            )
            service = injector.get(SkillService)
            enabled = skill.status in {SkillStatus.EMERGING, SkillStatus.ACTIVE}
            payload = {
                "name": (skill.name or "涌现技能")[:128],
                "label": (skill.name or "涌现技能")[:128],
                "description": (
                    skill.description or f"由重复任务自动沉淀：{skill.name}"
                )[:2000],
                "readme": self._render_skill_markdown(skill),
                "enabled": enabled,
            }
            existing = None
            try:
                existing = service.get_skill_package_by_source_key(source_key)
            except Exception:
                # 未收录时服务抛 NotFoundException（语义而非 None），按不存在处理
                existing = None
            if existing:
                service.update_emerged_skill_package(existing["id"], payload)
            else:
                service.create_skill_package_for_admin(
                    {
                        "source_key": source_key,
                        "owner_account_id": str(account_id),
                        "category": "个人技能",
                        "executor_type": "prompt",
                        "task_keywords": [
                            str(item)[:64]
                            for item in (skill.required_capabilities or [])[:8]
                        ],
                        **payload,
                    }
                )
        except Exception:
            logger.warning(
                "涌现技能同步 SkillPackage 失败 skill=%s",
                getattr(skill, "skill_id", ""),
                exc_info=True,
            )

    @staticmethod
    def _render_skill_markdown(skill: Skill) -> str:
        """把技能模板渲染为可读的 SKILL.md（供个人技能包正文）。"""
        lines = [f"# {skill.name}", "", str(skill.template or "").strip()]
        params = skill.parameters or []
        if params:
            lines += ["", "## 参数"]
            for item in params[:12]:
                if isinstance(item, dict):
                    label = item.get("name") or item.get("key") or "参数"
                    lines.append(f"- {label}：{item.get('description') or ''}")
        tools = skill.required_tools or []
        if tools:
            lines += ["", "## 需要的工具"] + [f"- {tool}" for tool in tools[:12]]
        return "\n".join(lines)[:8000]

    def _node_to_skill(self, node: dict) -> Optional[Skill]:
        """将 Neo4j 节点转换为 Skill 对象。"""
        try:
            status_str = node.get("status", "candidate")
            try:
                status = SkillStatus(status_str)
            except ValueError:
                status = SkillStatus.CANDIDATE

            # 归属：按主体属性还原（admin 节点无 user_id，不得退化为空串——
            # 否则 _persist_skill 的 parse("") 抛错被吞，形成「静默假成功」）。
            # 无归属节点抛 MemoryOwnerKeyError → 本方法 except 捕获 → 返回 None，
            # 调用方跳过该节点且不计入 scanned。
            owner = MemoryOwnerKey.from_neo4j_props(node)

            return Skill(
                skill_id=node.get("id", ""),
                name=node.get("name", ""),
                description=node.get("description", ""),
                template=node.get("template", ""),
                user_id=owner.to_key(),
                status=status,
                maturity=float(node.get("maturity", 0.0)),
                use_count=int(node.get("use_count", 0)),
                frequency=int(node.get("frequency", 0)),
                parameters=_parse_parameters(node.get("parameters")),
                source_signature=str(node.get("source_signature") or ""),
                required_capabilities=[
                    str(item)[:120]
                    for item in (node.get("required_capabilities") or [])
                    if str(item).strip()
                ],
                required_tools=[
                    str(item)[:120]
                    for item in (node.get("required_tools") or [])
                    if str(item).strip()
                ],
                # 能力指纹：Neo4j 属性是字符串（JSON），解析失败按空指纹处理——
                # 选择器会回退到 description，不至于让整个技能不可用。
                fingerprint=_parse_fingerprint(node.get("fingerprint")),
                template_refreshed_at_frequency=int(
                    node.get("template_refreshed_at_frequency") or 0
                ),
                first_seen_at=_to_python_datetime(node.get("first_seen_at")),
                last_used_at=_to_python_datetime(node.get("last_used_at")),
                last_updated_at=_to_python_datetime(node.get("last_updated_at")),
                source_memories=node.get("source_memories", []) or [],
            )
        except Exception:
            logger.warning("_node_to_skill: 转换失败", exc_info=True)
            return None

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

    # =========================================================
    # Curator 周期治理（修复断裂点 ⚠️-3）
    # =========================================================

    def curate_skills(self, owner_key: str) -> dict:
        """周期性技能治理：重算成熟度 + 状态转移 + 剪枝。

        合并 Redis 实时使用统计到 Neo4j，重算所有 ACTIVE/STALE 技能的成熟度，
        执行状态转移（ACTIVE→STALE、STALE→DEPRECATED、STALE→ACTIVE 复活）。

        设计参考：docs/prd/memory-system/03-consolidation-skill-policy-api.md §8.7

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"scanned": int, "transitioned": int, "deprecated": int}``
        """
        driver = self._get_driver()
        if driver is None:
            return {"scanned": 0, "transitioned": 0, "deprecated": 0}

        # 1. 查询所有未废弃技能（candidate/emerging 也必须进入治理，
        #    否则新技能永远停在 EMERGING、无法升 ACTIVE 进入 Digest）
        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (s:Skill)
            WHERE {owner.neo4j_filter_condition("s")}
              AND s.status IN ['candidate', 'emerging', 'active', 'stale']
            RETURN s
            """
            with driver.session() as session:
                result = session.run(cypher, {**owner.neo4j_props()})
                records = list(result)
        except Exception:
            logger.warning("curate_skills: 查询技能失败", exc_info=True)
            return {"scanned": 0, "transitioned": 0, "deprecated": 0}

        if not records:
            return {"scanned": 0, "transitioned": 0, "deprecated": 0}

        # 2. 合并 Redis 实时统计 + 重算成熟度 + 状态转移
        redis_stats = self._read_skill_stats(owner_key)
        scanned = 0
        transitioned = 0
        deprecated = 0

        for record in records:
            node = record.get("s", {})
            skill = self._node_to_skill(node)
            if skill is None:
                continue

            scanned += 1

            # 合并 Redis 统计
            stat = redis_stats.get(skill.skill_id, {})
            if stat:
                skill.use_count += int(stat.get("use_count", 0))
                redis_last = stat.get("last_used_at")
                if redis_last and (
                    skill.last_used_at is None or redis_last > skill.last_used_at
                ):
                    skill.last_used_at = redis_last

            # 重算成熟度
            old_status = skill.status
            skill.maturity = self._compute_maturity(skill)
            skill.status = self._transition_status(skill)
            skill.last_updated_at = datetime.now(UTC)

            if skill.status != old_status:
                transitioned += 1
                if skill.status == SkillStatus.DEPRECATED:
                    deprecated += 1

            # 持久化
            self._persist_skill(skill)

        # 3. 清理已合并的 Redis 统计
        self._clear_skill_stats(owner_key)

        logger.info(
            "curate_skills: owner=%s scanned=%d transitioned=%d deprecated=%d",
            owner_key,
            scanned,
            transitioned,
            deprecated,
        )
        return {
            "scanned": scanned,
            "transitioned": transitioned,
            "deprecated": deprecated,
        }

    def _read_skill_stats(self, owner_key: str) -> dict[str, dict]:
        """从 Redis 读取技能实时使用统计（bump_use 累积的计数）。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）
        """
        redis_client = self._get_redis()
        if redis_client is None:
            return {}
        try:
            key = f"skill:stats:{owner_key}"
            raw = redis_client.hgetall(key)
            if not raw:
                return {}
            stats: dict[str, dict] = {}
            for field, value in raw.items():
                field_str = field.decode("utf-8") if isinstance(field, bytes) else field
                value_str = value.decode("utf-8") if isinstance(value, bytes) else value
                # field 格式: {skill_id}:use_count 或 {skill_id}:last_used_at
                if ":" not in field_str:
                    continue
                skill_id, metric = field_str.rsplit(":", 1)
                if skill_id not in stats:
                    stats[skill_id] = {}
                if metric == "use_count":
                    stats[skill_id]["use_count"] = int(value_str)
                elif metric == "last_used_at":
                    stats[skill_id]["last_used_at"] = value_str
            return stats
        except Exception:
            logger.warning("_read_skill_stats: 读取失败", exc_info=True)
            return {}

    def _clear_skill_stats(self, owner_key: str, skill_ids: Optional[list[str]] = None) -> None:
        """清理已合并的 Redis 统计字段。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）
            skill_ids: 仅清理这些技能对应的字段；``None`` 表示清理整个主体键
                （供 ``curate_skills`` 等「全量已读」场景使用）。

        说明：按 skill_id 粒度清理可避免「混合批次」下把**未命中**技能的
        计数一并抹掉（否则 flush 的「未命中则跳过」保护会被整键 DEL 抵消）。
        """
        redis_client = self._get_redis()
        if redis_client is None:
            return
        try:
            key = f"skill:stats:{owner_key}"
            if skill_ids is None:
                redis_client.delete(key)
                return
            if not skill_ids:
                return
            fields: list[str] = []
            for skill_id in skill_ids:
                fields.append(f"{skill_id}:use_count")
                fields.append(f"{skill_id}:last_used_at")
            redis_client.hdel(key, *fields)
        except Exception:
            logger.warning("_clear_skill_stats: 清理失败", exc_info=True)

    def _get_redis(self):
        """获取 Redis 客户端，不可用时返回 None。

        优先使用构造函数传入的 ``self._redis``，回退到
        ``current_app.extensions['redis']``，最后回退到全局 ``redis_client``。
        """
        if self._redis is not None:
            return self._redis
        try:
            from internal.context import current_app

            return current_app.extensions.get("redis")
        except RuntimeError:
            pass
        try:
            from internal.extension.redis_extension import redis_client

            return redis_client
        except Exception:
            logger.warning("_get_redis: 获取 Redis 客户端失败", exc_info=True)
            return None

    # =========================================================
    # 基因3: bump_use 实时统计（§8.7）
    # =========================================================

    def bump_use(self, owner_key: str, skill_id: str) -> bool:
        """技能使用实时计数（基因3, §8.7）。

        使用 Redis HINCRBY 累加 use_count，HSET 更新 last_used_at。
        高频调用（每次技能被使用/即时涌现触发时），避免频繁写 Neo4j。
        由 ``flush_bump_use_to_neo4j`` 或 ``curate_skills`` 定期合并到 Neo4j。

        设计为"写入侧"，与 ``_read_skill_stats``（读取侧）、
        ``_clear_skill_stats``（清理侧）组成完整的 Redis 统计生命周期。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）
            skill_id: 技能 ID

        Returns:
            成功返回 True，Redis 不可用或配置关闭返回 False
        """
        if not self._config.bump_use_redis_enabled:
            return False

        redis_client = self._get_redis()
        if redis_client is None:
            return False

        try:
            key = f"skill:stats:{owner_key}"
            now = datetime.now(UTC).isoformat()
            pipe = redis_client.pipeline()
            pipe.hincrby(key, f"{skill_id}:use_count", 1)
            pipe.hset(key, f"{skill_id}:last_used_at", now)
            # 兜底 TTL（缺口十二）：flush 只清「已成功合并」的字段，未命中技能
            # （节点已删/legacy 未回填）的统计否则会永久滞留。
            pipe.expire(key, self._config.skill_stats_ttl_seconds)
            pipe.execute()
            return True
        except Exception:
            logger.warning("bump_use: Redis 计数失败", exc_info=True)
            return False

    def flush_bump_use_to_neo4j(self, owner_key: str) -> dict:
        """将 Redis 中的技能使用统计合并到 Neo4j（基因3, §8.7）。

        独立于 ``curate_skills``，只做统计合并，不做 maturity 重算和状态转移。
        将 Redis 中的 use_count 累加到 Neo4j Skill 节点，更新 last_used_at，
        然后清理 Redis。

        设计为高频定时任务（默认每小时），与低频 ``curate_skills``（每周）形成双轨：
        - flush: 高频合并统计，保持 Neo4j use_count 近实时
        - curate: 低频重算 maturity + 状态转移 + 剪枝

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"flushed": int, "errors": int}``
        """
        redis_client = self._get_redis()
        if redis_client is None:
            return {"flushed": 0, "errors": 0}

        driver = self._get_driver()
        if driver is None:
            return {"flushed": 0, "errors": 0}

        # 1. 读取 Redis 统计
        redis_stats = self._read_skill_stats(owner_key)
        if not redis_stats:
            return {"flushed": 0, "errors": 0}

        owner = MemoryOwnerKey.parse(owner_key)

        # 2. 逐个合并到 Neo4j
        flushed = 0
        errors = 0
        flushed_skill_ids: list[str] = []
        for skill_id, stat in redis_stats.items():
            try:
                use_count_delta = int(stat.get("use_count", 0))
                last_used_at = stat.get("last_used_at")
                if use_count_delta <= 0:
                    continue

                cypher = f"""
                MATCH (s:Skill {{skill_id: $skill_id}})
                WHERE {owner.neo4j_filter_condition("s")}
                SET s.use_count = coalesce(s.use_count, 0) + $delta,
                    s.last_used_at = CASE
                        WHEN $last_used_at IS NOT NULL
                         AND ($last_used_at > coalesce(toString(s.last_used_at), ''))
                        THEN $last_used_at
                        ELSE s.last_used_at
                    END,
                    s.last_updated_at = datetime()
                """
                with driver.session() as session:
                    summary = session.run(cypher, {
                        "skill_id": skill_id,
                        "delta": use_count_delta,
                        "last_used_at": last_used_at,
                        **owner.neo4j_props(),
                    }).consume()

                # 保守策略：部分 driver 版本或测试替身的 summary 不提供
                # counters.properties_set；此时取到 None，按“视为命中”处理，
                # 避免驱动不支持时被误判为未命中而永不清理 Redis 统计。
                counters = getattr(summary, "counters", None)
                properties_set = getattr(counters, "properties_set", None)
                if properties_set == 0:
                    logger.warning(
                        "flush_bump_use_to_neo4j: 未命中 Skill 节点，跳过清空统计 skill_id=%s",
                        skill_id,
                    )
                    continue

                flushed += 1
                flushed_skill_ids.append(skill_id)
            except Exception:
                logger.warning(
                    "flush_bump_use_to_neo4j: 合并 %s 失败", skill_id, exc_info=True
                )
                errors += 1

        # 3. 只清理**已成功合并**的技能统计字段（按 skill_id 粒度）。
        # 若整键 DEL，混合批次下会把未命中技能的计数一并抹掉，抵消上面的「未命中跳过」保护。
        if flushed_skill_ids:
            self._clear_skill_stats(owner_key, flushed_skill_ids)

        logger.info(
            "flush_bump_use_to_neo4j: owner=%s flushed=%d errors=%d",
            owner_key, flushed, errors,
        )
        return {"flushed": flushed, "errors": errors}
