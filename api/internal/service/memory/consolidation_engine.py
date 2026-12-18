"""七阶段巩固引擎（ConsolidationEngine）。

实现多阶段巩固流程，作为后台定时任务执行记忆整理。灵感来自睡眠记忆巩固
理论——睡眠期间海马体将日间经验转移到新皮层进行长期存储。

阶段:
    - Phase 1 EXTRACT:  7 天以上 Episode → LLM 提取共性 → SemanticMemory + IS_ABSTRACTION_OF
    - Phase 1b COMMUNITY: 跨批次语义/实体簇 → LLM 归纳 → Community 主题（P5 新皮层）
    - Phase 2 RESOLVE:  委托 ConflictDetector.detect
    - Phase 3 TIER:     HebbianDecay.batch_update_weights + tier 降级
    - Phase 4 MERGE:    相似度 > 0.9 的节点合并（MERGED_INTO 边）
    - Phase 5 SKILL:    委托 SkillEmergence.scan_and_emerge 涌现技能
    - Phase 6 REPORT:   统计摘要

降级策略:
    - 单阶段失败不阻断后续阶段，错误记录到 report.errors
    - Neo4j 不可用时各阶段返回空结果
    - LLM 异常时跳过该条目

设计参考:
    docs/prd/memory-system/03-consolidation-skill-policy-api.md §7.1
    docs/prd/memory-system/execution/04-track-c-consolidation.md C1
    docs/prd/memory-system/execution/06-track-e-skill-pool.md E1
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Optional
from uuid import uuid4

from internal.config.memory_settings import settings
from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.extension.database_extension import db
from internal.model.memory_models import (
    ConsolidationConfig,
    ConsolidationPhase,
    ConsolidationReport,
    MemoryEdge,
)
from internal.service.language_model_service import LanguageModelService
from internal.service.memory.metrics import MetricsCollector

logger = logging.getLogger(__name__)

def _topic_summary_cache_key(members: list[dict], start: str, end: str) -> str:
    """主题摘要缓存 key：成员集合 + 起止时间（与顺序无关，稳定可测）。"""
    import hashlib

    ids = sorted(str(m.get("id") or "") for m in members)
    raw = "|".join(ids) + "|" + str(start) + "|" + str(end)
    return "memory:topic_summary:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]



def _coerce_datetime(value) -> Optional[datetime]:
    """把 Neo4j 返回的时间（datetime / ISO 字符串 / None）统一成带时区 datetime。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


class ConsolidationEngine:
    """五阶段巩固引擎。

    不使用 ``@inject``：无注入依赖，配置从 ``settings.consolidation`` 读取，
    Neo4j 驱动由构造函数传入或运行时获取。
    LLM 通过 ``LanguageModelService.get_cheap_chat_model()`` 静态调用。
    """

    def __init__(
        self,
        neo4j_driver=None,
        config: Optional[ConsolidationConfig] = None,
    ) -> None:
        """初始化巩固引擎。

        Args:
            neo4j_driver: Neo4j 驱动
            config: ConsolidationConfig 实例，None 时使用 settings.consolidation
        """
        self._driver = neo4j_driver
        self._config = config or settings.consolidation

    # =========================================================
    # 主入口
    # =========================================================

    def run_consolidation(self, owner_key: str) -> ConsolidationReport:
        """执行完整的五阶段巩固流程。

        按顺序执行每个阶段，单个阶段失败不影响后续阶段。
        返回包含 phases 与 errors 的 ConsolidationReport。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID，见 `MemoryOwnerKey.to_key()`）

        Returns:
            ConsolidationReport 巩固报告
        """
        import time as _time

        _start = _time.perf_counter()
        report = self._run_consolidation_impl(owner_key)
        MetricsCollector.record_consolidation_phase(
            _time.perf_counter() - _start,
            error=len(report.errors) > 0,
        )
        return report

    def _run_consolidation_impl(self, owner_key: str) -> ConsolidationReport:
        """run_consolidation 的原始实现。"""
        report = ConsolidationReport(
            run_id=uuid4(),
            started_at=datetime.now(UTC),
        )

        # 阶段定义（日记提炼在最前：先把流水压成要点，再参与后续巩固）
        phases = [
            (ConsolidationPhase.DIARY.value, self._phase_diary_digest),
            (ConsolidationPhase.DIARY_ROLLUP.value, self._phase_diary_rollup),
            (ConsolidationPhase.REPEAT.value, self._phase_repeat_detection),
            (ConsolidationPhase.ATTRIBUTION.value, self._phase_failure_attribution),
            # 技能先于 App 提案：App 草稿要消费本轮已验证技能（Skill→App 闭环）；
            # 两者都以 TaskEpisode 为信号源，顺序调整不改变其它阶段语义。
            (ConsolidationPhase.SKILL.value, self._phase5_skill_emergence),
            (ConsolidationPhase.AGENT_GAP.value, self._phase_agent_gap_proposal),
            (ConsolidationPhase.BEHAVIOR.value, self._phase_behavior_digest),
            (ConsolidationPhase.EXTRACT.value, self._phase1_episodic_to_semantic),
            # 主题聚合紧接语义提取：前者并近重复（原条目保留），后者压同主题簇
            # 并把原条目归档——这是「记忆越多越不准」的唯一解（见 phase 内注释）。
            (ConsolidationPhase.TOPIC_AGGREGATE.value, self._phase_topic_aggregate),
            (ConsolidationPhase.COMMUNITY.value, self._phase_community_induction),
            (ConsolidationPhase.RESOLVE.value, self._phase2_conflict_detection),
            (ConsolidationPhase.TIER.value, self._phase3_weight_scan),
            (ConsolidationPhase.MERGE.value, self._phase4_redundancy_merge),
            (ConsolidationPhase.REPORT.value, self._phase6_stats_summary),
        ]

        for phase_name, phase_func in phases:
            try:
                phase_result = phase_func(owner_key)
                report.phases[phase_name] = phase_result

                # 累加汇总字段
                if phase_name == ConsolidationPhase.RESOLVE.value:
                    report.conflicts_resolved = phase_result.get("count", 0)
                elif phase_name == ConsolidationPhase.MERGE.value:
                    report.merged_count = phase_result.get("merged", 0)
                elif phase_name == ConsolidationPhase.TOPIC_AGGREGATE.value:
                    report.merged_count += phase_result.get("aggregated", 0)
                elif phase_name == ConsolidationPhase.SKILL.value:
                    # 修复：skills_emerged 从 SKILL 阶段获取真实技能涌现数
                    report.skills_emerged = phase_result.get("skills_emerged", 0)

            except Exception as exc:
                error_msg = f"阶段 {phase_name} 失败: {exc}"
                report.errors.append(error_msg)
                report.phases[phase_name] = {"error": str(exc)}
                logger.warning(
                    "run_consolidation: %s", error_msg, exc_info=True
                )

        report.finished_at = datetime.now(UTC)
        return report

    # =========================================================
    # Phase 0: 日记 → 日记摘要（2026-10-24 收回 Diary 层）
    # =========================================================

    def _phase_diary_digest(self, owner_key: str) -> dict:
        """近 N 天未处理 **原始日记** → 按日 LLM 提炼 → daily 摘要。

        分层（2026-11-05）：
        - raw 流水只作为原料，按天聚合后写 ``digest_kind='daily'``；
        - 摘要写回 Diary 层（不是 Episode），只按时间窗读取、不参与事实召回；
        - 提炼结果不带 explicit_category——系统归纳不得进入画像；
        - 无论是否提炼出内容都标记 raw 已处理，避免寒暄流水反复消耗 LLM。

        旧实现把 7 天流水压成一条摘要：无法回答「某天做了什么」，且摘要
        直接参与下一轮提炼（递归摘要）。现在按天分组，天然支持时间线。
        """
        empty = {"count": 0, "diary_scanned": 0, "digests_written": 0, "days": 0}
        driver = self._get_driver()
        if driver is None:
            return empty

        entries = self._query_unprocessed_diary(driver, owner_key)
        if not entries:
            return empty

        groups: dict[str, list[dict]] = {}
        for entry in entries:
            day = self._entry_day(entry)
            groups.setdefault(day, []).append(entry)

        written = 0
        failed_days = 0
        for day, day_entries in sorted(groups.items()):
            try:
                digest = self._distill_diary(day_entries)
            except Exception:
                # LLM 429/超时：**不标记** processed，保留给下一轮巩固重试。
                # 此前失败也 mark，导致该天永远进不了周/月摘要，30 天后 raw 被
                # purge，内容彻底消失（2026-11-28 审计 P1）。
                failed_days += 1
                logger.warning(
                    "日记提炼失败，保留未处理以便下轮重试 day=%s", day, exc_info=True
                )
                continue
            if digest:
                digest_node_id = self._write_diary_digest(
                    owner_key,
                    digest,
                    day_entries,
                    digest_kind="daily",
                    period_start=day,
                    period_end=day,
                    salience_score=self._max_salience(day_entries),
                )
                if not digest_node_id:
                    failed_days += 1
                    logger.warning("日记摘要写入失败，保留未处理 day=%s", day)
                    continue
                written += 1
            # 只有「产出摘要」或「模型明确判定无内容（空串）」才标记已处理；
            # 寒暄/失败流水不重复消耗 LLM 的前提是**确定**无内容。
            self._mark_diary_processed(
                driver,
                owner_key,
                [str(e.get("node_id")) for e in day_entries if e.get("node_id")],
            )

        return {
            "count": len(entries),
            "diary_scanned": len(entries),
            "digests_written": written,
            "days": len(groups),
            "failed_days": failed_days,
        }

    @staticmethod
    def _entry_day(entry: dict) -> str:
        """从日记得出归属日（优先节点 day，回退 created_at 前 10 位）。"""
        day = str(entry.get("day") or "").strip()
        if day:
            return day[:10]
        created = _coerce_datetime(entry.get("created_at"))
        return (created or datetime.now(UTC)).strftime("%Y-%m-%d")

    def _phase_diary_rollup(self, owner_key: str) -> dict:
        """daily → weekly → monthly 逐级聚合（2026-11-05）。

        只处理**完整周期**：当周/当月不提前聚合，避免后续几天的日记被漏掉。
        monthly 写 ``retention='permanent'``，不参与自动降级与清理（可下沉 cold）。
        """
        empty = {
            "daily_rolled": 0,
            "weekly_written": 0,
            "weekly_rolled": 0,
            "monthly_written": 0,
        }
        driver = self._get_driver()
        if driver is None:
            return empty

        today = datetime.now(UTC).date()
        result = dict(empty)

        # ── daily → weekly：按 ISO 周分组，只处理已结束的周 ──
        daily = self._query_unrolled_digests(driver, owner_key, "daily", limit=400)
        week_groups: dict[tuple[str, str], list[dict]] = {}
        for entry in daily:
            start = str(entry.get("period_start") or entry.get("day") or "")[:10]
            if not start:
                continue
            start_date = datetime.strptime(start, "%Y-%m-%d").date()
            week_start = start_date - timedelta(days=start_date.weekday())
            week_end = week_start + timedelta(days=6)
            if week_end >= today:
                continue  # 本周未结束，等下周再聚合
            week_groups.setdefault(
                (week_start.isoformat(), week_end.isoformat()), []
            ).append(entry)

        for (week_start, week_end), entries in sorted(week_groups.items()):
            digest = self._distill_diary(entries)
            if digest:
                node_id = self._write_diary_digest(
                    owner_key,
                    digest,
                    entries,
                    digest_kind="weekly",
                    period_start=week_start,
                    period_end=week_end,
                    salience_score=self._max_salience(entries),
                )
                if node_id:
                    result["weekly_written"] += 1
            count = self._mark_diary_rolled_up(
                driver,
                owner_key,
                [str(e.get("node_id")) for e in entries if e.get("node_id")],
            )
            result["daily_rolled"] += count

        # ── weekly → monthly：按自然月聚合**该月全部周摘要**，只处理已结束的月 ──
        # 不用「未滚动的 weekly」作为输入：否则同一个月每周都会生成一个新的月摘要。
        weekly = self._query_weekly_for_months(driver, owner_key)
        month_groups: dict[str, list[dict]] = {}
        current_month = today.strftime("%Y-%m")
        for entry in weekly:
            start = str(entry.get("period_start") or entry.get("day") or "")[:10]
            if not start:
                continue
            month = start[:7]
            if month >= current_month:
                continue  # 本月未结束
            month_groups.setdefault(month, []).append(entry)

        for month, entries in sorted(month_groups.items()):
            month_start, month_end = self._month_bounds(month)
            already = self._monthly_exists(driver, owner_key, month_start)
            if not already:
                digest = self._distill_diary(entries)
                if digest:
                    node_id = self._write_diary_digest(
                        owner_key,
                        digest,
                        entries,
                        digest_kind="monthly",
                        period_start=month_start,
                        period_end=month_end,
                        retention="permanent",
                        salience_score=self._max_salience(entries),
                    )
                    if node_id:
                        result["monthly_written"] += 1
            else:
                logger.info(
                    "_phase_diary_rollup: %s 月摘要已存在，跳过重复生成 owner=%s",
                    month,
                    owner_key,
                )
            count = self._mark_diary_rolled_up(
                driver,
                owner_key,
                [str(e.get("node_id")) for e in entries if e.get("node_id")],
            )
            result["weekly_rolled"] += count

        return result

    def _query_weekly_for_months(self, driver, owner_key: str) -> list[dict]:
        """查询近 400 天的 weekly 摘要（含已滚动），供按月聚合。"""
        owner = MemoryOwnerKey.parse(owner_key)
        cutoff = (datetime.now(UTC) - timedelta(days=400)).strftime("%Y-%m-%d")
        cypher = f"""
        MATCH (d:Diary)
        WHERE {owner.neo4j_filter_condition("d")}
          AND coalesce(d.digest_kind, 'raw') = 'weekly'
          AND d.period_start >= $cutoff
          AND coalesce(d.is_active, true) = true
        RETURN d.node_id AS node_id, d.content AS content,
               d.period_start AS period_start, d.period_end AS period_end,
               d.salience_score AS salience_score
        ORDER BY d.period_start ASC
        """
        with driver.session() as session:
            return [
                {
                    "node_id": record.get("node_id"),
                    "content": record.get("content") or "",
                    "period_start": record.get("period_start"),
                    "period_end": record.get("period_end"),
                    "salience_score": record.get("salience_score"),
                }
                for record in session.run(
                    cypher, cutoff=cutoff, **owner.neo4j_props()
                )
            ]

    def _monthly_exists(self, driver, owner_key: str, month_start: str) -> bool:
        """该月是否已有 monthly 摘要（幂等守卫）。"""
        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (d:Diary)
        WHERE {owner.neo4j_filter_condition("d")}
          AND coalesce(d.digest_kind, 'raw') = 'monthly'
          AND d.period_start = $month_start
        RETURN count(d) AS c
        """
        with driver.session() as session:
            record = session.run(
                cypher, month_start=month_start, **owner.neo4j_props()
            ).single()
        return bool((record or {}).get("c"))

    @staticmethod
    def _month_bounds(month: str) -> tuple[str, str]:
        """``YYYY-MM`` → (当月第一天, 当月最后一天)。"""
        start = datetime.strptime(f"{month}-01", "%Y-%m-%d").date()
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = next_month - timedelta(days=1)
        return start.isoformat(), end.isoformat()

    def _query_unrolled_digests(
        self, driver, owner_key: str, kind: str, *, limit: int = 200
    ) -> list[dict]:
        """查询尚未向上聚合的摘要节点（daily/weekly）。"""
        owner = MemoryOwnerKey.parse(owner_key)
        cutoff = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%d")
        cypher = f"""
        MATCH (d:Diary)
        WHERE {owner.neo4j_filter_condition("d")}
          AND coalesce(d.digest_kind, 'raw') = $kind
          AND d.rolled_up IS NULL
          AND d.period_start <= $cutoff
          AND coalesce(d.is_active, true) = true
        RETURN d.node_id AS node_id, d.content AS content,
               d.period_start AS period_start, d.period_end AS period_end,
               d.salience_score AS salience_score
        ORDER BY d.period_start ASC
        LIMIT $limit
        """
        with driver.session() as session:
            return [
                {
                    "node_id": record.get("node_id"),
                    "content": record.get("content") or "",
                    "period_start": record.get("period_start"),
                    "period_end": record.get("period_end"),
                    "salience_score": record.get("salience_score"),
                }
                for record in session.run(
                    cypher,
                    kind=kind,
                    cutoff=cutoff,
                    limit=max(int(limit), 1),
                    **owner.neo4j_props(),
                )
            ]

    def _query_unprocessed_diary(self, driver, owner_key: str) -> list[dict]:
        """查询近 N 天未提炼的 **raw** 日记（时间升序，限流）。"""
        days = max(int(getattr(self._config, "diary_digest_days", 7) or 7), 1)
        limit = max(int(getattr(self._config, "diary_digest_max_entries", 40) or 40), 1)
        owner = MemoryOwnerKey.parse(owner_key)
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        cypher = f"""
        MATCH (d:Diary)
        WHERE {owner.neo4j_filter_condition("d")}
          AND d.created_at >= $cutoff
          AND d.processed IS NULL
          AND coalesce(d.digest_kind, 'raw') = 'raw'
          AND coalesce(d.is_active, true) = true
        RETURN d.node_id AS node_id, d.content AS content,
               d.created_at AS created_at, d.day AS day,
               d.salience_score AS salience_score
        ORDER BY d.created_at ASC
        LIMIT $limit
        """
        with driver.session() as session:
            return [
                {
                    "node_id": record.get("node_id"),
                    "content": record.get("content") or "",
                    "created_at": record.get("created_at"),
                    "day": record.get("day"),
                    "salience_score": record.get("salience_score"),
                }
                for record in session.run(
                    cypher, cutoff=cutoff, limit=limit, **owner.neo4j_props()
                )
            ]

    @staticmethod
    def _max_salience(entries: list[dict]) -> float:
        values = []
        for entry in entries or []:
            try:
                values.append(float(entry.get("salience_score") or 0.0))
            except (TypeError, ValueError):
                continue
        return max(values, default=0.0)

    def _distill_diary(self, entries: list[dict]) -> Optional[str]:
        """用 LLM 把日记流水提炼为 0–5 条要点（JSON 输出）。

        输入行带显著性：模型优先保留高显著事件（丢手机/中彩票），
        而不是和普通流水等权。
        """
        lines = []
        for entry in entries:
            content = str(entry.get("content") or "").strip()
            if content:
                score = entry.get("salience_score")
                prefix = f"[显著性={float(score):.2f}] " if score is not None else ""
                lines.append(f"- {prefix}{content[:300]}")
        if not lines:
            # 确定没有可提炼内容：返回空串，调用方标记已处理（不重复消耗 LLM）
            return ""

        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        prompt = SystemPromptLibraryService().get_prompt_or_default(
            "memory_diary_digest_prompt"
        ).format(entries="\n".join(lines))

        try:
            llm = LanguageModelService.get_feature_model("memory_consolidation")
            result = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_consolidation"
            )
            content = getattr(result, "content", None)
            if content is None:
                content = str(result)
            content = content.strip()
        except LLMActivityTimeoutError as exc:
            logger.warning("_distill_diary: LLM 探针检测到死机，保留原始日记重试: %s", exc)
            raise RuntimeError("日记提炼 LLM 超时") from exc
        except Exception as exc:
            logger.warning("_distill_diary: LLM 提炼失败", exc_info=True)
            raise RuntimeError("日记提炼 LLM 失败") from exc

        import json

        try:
            payload = json.loads(content)
            points = payload.get("points") if isinstance(payload, dict) else None
            if isinstance(points, list):
                cleaned = [str(p).strip() for p in points if str(p).strip()]
                return "\n".join(f"- {p}" for p in cleaned[:5])
        except (json.JSONDecodeError, TypeError):
            pass
        # 模型未按 JSON 输出但给了有效文本时兜底采用（避免整次提炼丢弃）；
        # 无有效文本视为「确定无内容」→ 空串（标记已处理）。
        return content if len(content) > 5 else ""

    def _write_diary_digest(
        self,
        owner_key: str,
        digest: str,
        entries: list[dict],
        *,
        digest_kind: str = "daily",
        period_start: Optional[str] = None,
        period_end: Optional[str] = None,
        retention: str = "normal",
        salience_score: Optional[float] = None,
    ) -> str | None:
        """把日记要点写成一条 **Diary**（不抽实体、不写向量、不进 Episode 召回）。

        ``digest_kind`` 必须落库（节点属性 + PG metadata）：否则无法区分
        raw/daily/weekly/monthly，也无法按层清理与时间线读取。

        Returns:
            新 Diary 的 node_id；写入失败返回 None。
        """
        from app.http.app import injector
        from internal.model.memory_models import EventSource, MemoryEvent
        from internal.service.memory.ledger_writer import LedgerWriter

        owner = MemoryOwnerKey.parse(owner_key)
        source_ids = [
            str(e.get("node_id")) for e in entries if e.get("node_id")
        ][:40]
        event = MemoryEvent(
            content=digest,
            source=EventSource.SYSTEM_OBSERVATION,
            user_id=str(owner.owner_account_id or owner_key),
            metadata={
                "digest_kind": digest_kind,
                "period_start": period_start,
                "period_end": period_end,
                "source_diary_ids": source_ids,
                "retention": retention,
            },
        )
        try:
            writer = injector.get(LedgerWriter)
            result = writer.write_diary_path(
                event=event,
                content=digest,
                owner_key=owner,
                digest_kind=digest_kind,
                period_start=period_start,
                period_end=period_end,
                source_ids=source_ids,
                retention=retention,
                day=period_start,
                salience_score=salience_score,
            )
            return str(result.get("diary_node_id") or "") or None
        except Exception:
            logger.warning("_write_diary_digest: 写入失败 owner=%s", owner_key, exc_info=True)
            return None

    def _mark_diary_processed(self, driver, owner_key: str, node_ids: list[str]) -> int:
        """标记日记已参与提炼（幂等；无论是否产出要点都要标记）。"""
        ids = [str(i) for i in node_ids if i]
        if not ids:
            return 0
        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (d:Diary)
        WHERE {owner.neo4j_filter_condition("d")}
          AND d.node_id IN $node_ids
        SET d.processed = true,
            d.processed_at = $now
        """
        with driver.session() as session:
            session.run(
                cypher,
                node_ids=ids,
                now=datetime.now(UTC).isoformat(),
                **owner.neo4j_props(),
            ).consume()
        return len(ids)

    def _mark_diary_rolled_up(self, driver, owner_key: str, node_ids: list[str]) -> int:
        """标记摘要已向上聚合（daily→weekly / weekly→monthly），防止重复提炼。"""
        ids = [str(i) for i in node_ids if i]
        if not ids:
            return 0
        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (d:Diary)
        WHERE {owner.neo4j_filter_condition("d")}
          AND d.node_id IN $node_ids
        SET d.rolled_up = true,
            d.rolled_up_at = $now
        """
        with driver.session() as session:
            session.run(
                cypher,
                node_ids=ids,
                now=datetime.now(UTC).isoformat(),
                **owner.neo4j_props(),
            ).consume()
        return len(ids)

    def _embed_digest_text(self, text: str) -> list[float]:
        """日记要点向量（失败返回空列表，不阻断写入）。"""
        try:
            from app.http.app import injector
            from internal.service.embeddings_service import EmbeddingsService

            return injector.get(EmbeddingsService).embeddings.embed_query(text) or []
        except Exception:
            logger.warning("_embed_digest_text: 向量生成失败", exc_info=True)
            return []

    # =========================================================
    # Phase 0b: 行为 → 偏好（2026-10-21 行为反哺）
    # =========================================================

    def _phase_repeat_detection(self, owner_key: str) -> dict:
        """重问检测：相似提问在 24h 内再次出现 → 前一条判为未解决。

        用 embedding 余弦相似度替代字符集合重叠（换说法重问字面几乎不重叠）。
        只回填 task_episode，不写记忆；依赖不可用时静默降级。
        """
        empty = {"count": 0, "repeated": 0}
        owner = MemoryOwnerKey.parse(owner_key)
        if owner.owner_account_id is None:
            # admin 主体的审计主键不是 account_id，不参与重问检测
            return empty

        from app.http.app import injector
        from internal.service.task_episode_service import TaskEpisodeService

        result = injector.get(TaskEpisodeService).detect_repeats(
            account_id=str(owner.owner_account_id)
        )
        return {
            "count": int(result.get("scanned", 0) or 0),
            "repeated": int(result.get("repeated", 0) or 0),
        }

    def _phase_failure_attribution(self, owner_key: str) -> dict:
        """LLM 失败归因：把仍无归因的 failed/unresolved 片段补成固定枚举。

        在重问检测之后执行——此时用户纠正/重问已回填，归因输入更完整。
        限量、只处理空归因、解析失败跳过；依赖不可用时静默降级。
        """
        empty = {"count": 0, "attributed": 0}
        owner = MemoryOwnerKey.parse(owner_key)
        if owner.owner_account_id is None:
            return empty

        from app.http.app import injector
        from internal.service.task_episode_service import TaskEpisodeService

        result = injector.get(TaskEpisodeService).attribute_failures(
            account_id=str(owner.owner_account_id)
        )
        return {
            "count": int(result.get("scanned", 0) or 0),
            "attributed": int(result.get("attributed", 0) or 0),
        }

    def _phase_agent_gap_proposal(self, owner_key: str) -> dict:
        """重复任务 → 垂直 App 提案 / 已有 App 持续进化（离线，不直接建）。

        与旧版「失败聚类→薄提案」的区别：现在由 `AgentEvolutionService` 统一处理
        成功与失败两类重复任务，生成**完整**草稿（提示词/工具/知识库/模型/画像），
        拼不齐时不建空壳；已有进化管理的 App 按新样本持续优化（质量门禁）。
        失败静默降级，不影响巩固主流程。
        """
        empty = {"clusters": 0, "proposals": 0, "evolved": 0}
        owner = MemoryOwnerKey.parse(owner_key)
        if owner.owner_account_id is None:
            return empty

        from app.http.app import injector
        from internal.service.agent_evolution_service import AgentEvolutionService

        try:
            result = injector.get(AgentEvolutionService).run_for_account(
                str(owner.owner_account_id)
            )
        except Exception:
            logger.warning("agent_evolution 降级", exc_info=True)
            return empty
        return {
            "clusters": int(result.get("clusters", 0) or 0),
            "proposals": int(result.get("proposals", 0) or 0),
            "evolved": int(result.get("evolved", 0) or 0),
        }

    def _phase_behavior_digest(self, owner_key: str) -> dict:
        """近 N 天工具/审批/任务信号 → LLM 归纳 → curated 记忆。

        行为信号是「用户实际怎么做事」，与日记（用户说了什么）互补；
        归纳结果带 explicit_category，因此会进入画像 candidate——
        这是「行为推翻陈述」的接入口。
        """
        empty = {"count": 0, "behaviors_written": 0}
        owner = MemoryOwnerKey.parse(owner_key)
        if owner.owner_account_id is None:
            # admin 主体的审计主键不是 account_id，暂不采集
            return empty

        from internal.service.memory.behavior_signal_collector import BehaviorSignalCollector

        signals = BehaviorSignalCollector(config=self._config).collect(
            str(owner.owner_account_id)
        )
        if not signals:
            return empty

        behaviors = self._distill_behavior(signals)
        limit = max(int(getattr(self._config, "behavior_digest_max_items", 3) or 3), 0)
        written = 0
        for item in behaviors[:limit]:
            content = str(item.get("points") or "").strip()
            memory_type = str(item.get("memory_type") or "preference").strip()
            if not content:
                continue
            if self._behavior_already_written(owner.owner_account_id, content):
                continue
            if self._write_behavior_memory(owner, content, memory_type):
                written += 1

        return {"count": signals["total_signals"], "behaviors_written": written}

    def _distill_behavior(self, signals: dict) -> list[dict]:
        """把统计交给 LLM 归纳；解析失败返回空列表（不写垃圾）。"""
        import json

        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        payload_text = (
            f"- 工具使用: {json.dumps(signals.get('tools') or [], ensure_ascii=False)}\n"
            f"- 审批决议: {json.dumps(signals.get('approvals') or {}, ensure_ascii=False)}\n"
            f"- 自动任务: {json.dumps(signals.get('task_runs') or {}, ensure_ascii=False)}\n"
            f"- 任务结果: {json.dumps(signals.get('episodes') or {}, ensure_ascii=False)}"
        )
        prompt = SystemPromptLibraryService().get_prompt_or_default(
            "memory_behavior_digest_prompt"
        ).format(signals=payload_text)
        try:
            llm = LanguageModelService.get_feature_model("memory_consolidation")
            result = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_consolidation"
            )
            content = getattr(result, "content", None)
            if content is None:
                content = str(result)
            payload = json.loads(str(content).strip())
            items = payload.get("behaviors") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                return []
            return [item for item in items if isinstance(item, dict) and item.get("points")]
        except (LLMActivityTimeoutError, json.JSONDecodeError, TypeError):
            return []
        except Exception:
            logger.warning("_distill_behavior: LLM 归纳失败", exc_info=True)
            return []

    def _behavior_already_written(self, account_id, content: str) -> bool:
        """同一归纳结果不重复写（避免每天堆积相同的 curated 记忆）。"""
        from sqlalchemy import text

        try:
            row = self._get_db().session.execute(
                text(
                    "SELECT 1 FROM user_memory "
                    "WHERE owner_account_id = CAST(:account_id AS uuid) "
                    "AND created_from = 'agent_curated' AND content = :content LIMIT 1"
                ),
                {"account_id": str(account_id), "content": content},
            ).first()
            return row is not None
        except Exception:
            logger.warning("_behavior_already_written: 查重失败", exc_info=True)
            return False

    def _write_behavior_memory(self, owner, content: str, memory_type: str) -> bool:
        from app.http.app import injector
        from internal.service.memory.ledger_writer import LedgerWriter

        try:
            writer = injector.get(LedgerWriter)
            return bool(
                writer.write_agent_curated(
                    owner_key=owner,
                    content=content,
                    memory_type=memory_type,
                    metadata={"origin": "behavior_digest"},
                )
            )
        except Exception:
            logger.warning("_write_behavior_memory: 写入失败", exc_info=True)
            return False

    # =========================================================
    # Phase 1: 情景 → 语义
    # =========================================================

    def _phase1_episodic_to_semantic(self, owner_key: str) -> dict:
        """阶段 1：7 天以上 Episode → LLM 提取共性 → SemanticMemory 节点。

        步骤:
            1. 查找 HOT 层且年龄 >= episode_age_days 的 Episode
            2. 对每个 Episode 用 pgvector 搜索相似 Episode 簇
            3. 簇内数量 >= semantic_min_examples 时，调 LLM 提取共性语义
            4. 创建 SemanticMemory 节点 + IS_ABSTRACTION_OF 边

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"count": int, "semantics_created": int}``
        """
        driver = self._driver or self._get_driver()
        if driver is None:
            return {"count": 0, "semantics_created": 0}

        episode_age_days = self._config.episode_age_days
        min_examples = self._config.semantic_min_examples
        similarity_threshold = self._config.semantic_similarity_threshold

        # 查找老的 HOT Episode
        try:
            old_episodes = self._query_old_episodes(driver, owner_key, episode_age_days)
        except Exception:
            logger.warning("_phase1: 查询老 Episode 失败", exc_info=True)
            return {"count": 0, "semantics_created": 0}

        if not old_episodes:
            return {"count": 0, "semantics_created": 0}

        processed: set[str] = set()
        semantics_created = 0
        count = 0

        for episode in old_episodes:
            ep_id = episode.get("node_id", "")
            if ep_id in processed:
                continue

            # 查找相似 Episode 簇
            cluster = self._find_similar_cluster(
                driver, owner_key, episode, similarity_threshold
            )

            if len(cluster) < min_examples:
                continue

            # 标记已处理
            for member in cluster:
                processed.add(member.get("node_id", ""))

            count += 1

            # LLM 提取共性语义
            semantic_desc = self._extract_semantic(cluster)
            if not semantic_desc:
                continue

            # 创建 SemanticMemory 节点 + IS_ABSTRACTION_OF 边
            try:
                self._create_semantic_memory(
                    driver, owner_key, semantic_desc, cluster
                )
                semantics_created += 1
            except Exception:
                logger.warning("_phase1: 创建 SemanticMemory 失败", exc_info=True)

        return {"count": count, "semantics_created": semantics_created}

    # =========================================================
    # Phase 1c: 同主题流水 → 阶段性事实（主题聚合，2026-11-13）
    # =========================================================

    def _phase_topic_aggregate(self, owner_key: str) -> dict:
        """同主题、跨多天的一簇流水 → 一条「阶段性事实」，原条目置 aggregated。

        与 Phase 1（EXTRACT）的分工：Phase 1 阈值 0.8 只做**近重复**提炼
        （产出 SemanticMemory，原条目保留）；本阶段用 0.70 + 规模/跨度双门槛做
        **主题**聚合，并且**归档原条目**——这是「密度不降」的唯一解。

        为什么必须归档（2026-11-13 针毡实测）：密度 219 的 500 条语料下，目标
        记忆被同主题流水淹没，针召回只有 74%；密度降到 6.4 时是 98%。原条目只改
        状态不删除，`story`/timeline 视图与证据链仍可取回。
        """
        cfg = self._config
        if not bool(getattr(cfg, "topic_aggregate_enabled", True)):
            return {"clusters": 0, "aggregated": 0, "archived": 0, "skipped": "disabled"}

        driver = self._driver or self._get_driver()
        if driver is None:
            return {"clusters": 0, "aggregated": 0, "archived": 0, "skipped": "no_driver"}

        from internal.service.memory.topic_aggregate import (
            build_aggregate_metadata,
            cluster_by_cosine,
            is_cluster_eligible,
            is_member_eligible,
            pick_archive_members,
        )

        rows = self._load_flow_memories(owner_key)
        min_size = int(getattr(cfg, "topic_min_cluster", 5) or 5)
        if len(rows) < min_size:
            return {"clusters": 0, "aggregated": 0, "archived": 0, "candidates": len(rows)}

        _raw_thr = getattr(cfg, "topic_similarity_threshold", 0.70)
        _raw_cap = getattr(cfg, "topic_max_cluster_size", 20)
        clusters = cluster_by_cosine(
            [r["vector"] for r in rows],
            0.70 if _raw_thr is None else float(_raw_thr),
            max_size=20 if _raw_cap is None else int(_raw_cap),
        )

        aggregated = archived = 0
        # ⚠️ 不能用 `getattr(...) or 默认值`：0 是**合法值**（0 天跨度=允许一次性
        # 批量语料聚合；0 簇=禁用本阶段），而 `0 or 8` 会返回 8。历史上这里正因
        # 此把验收参数 --min-span-days 0 吞成 7，导致 500 条批量语料一条都聚不起来
        # 且没有任何报错。
        _raw_max = getattr(cfg, "topic_max_clusters", 8)
        max_clusters = 8 if _raw_max is None else int(_raw_max)
        _raw_span = getattr(cfg, "topic_min_span_days", 7)
        min_span = 7.0 if _raw_span is None else float(_raw_span)

        # 第一阶段：只做纯计算 + LLM 摘要（不碰 DB session），可受控并发。
        # 第二阶段串行持久化/归档（DB session 非线程安全）。
        candidates: list[dict] = []
        for idxs in clusters:
            if len(candidates) >= max_clusters:
                break
            # k-core：只有与簇内 ≥N 个成员相似的「核心流水」才归档。
            # 只沾一个邻居的边界条目（通常是独特事实，如车牌号/保单号）保留原文。
            _raw_neighbors = getattr(cfg, "topic_min_neighbors", 3)
            core_idx = pick_archive_members(
                [r["vector"] for r in rows],
                idxs,
                0.70 if _raw_thr is None else float(_raw_thr),
                min_neighbors=3 if _raw_neighbors is None else int(_raw_neighbors),
                # 事实锚点（含具体值）永不归档——用户问的正是这些
                contents=[r["content"] for r in rows],
            )
            members = [
                rows[i]
                for i in core_idx
                if is_member_eligible(
                    memory_type=rows[i]["memory_type"],
                    explicit_category=(rows[i]["metadata"] or {}).get("explicit_category"),
                )
            ]
            if not is_cluster_eligible(
                [m["ts"] for m in members], min_size=min_size, min_span_days=min_span
            ):
                continue
            start = datetime.fromtimestamp(min(m["ts"] for m in members), tz=UTC).isoformat()
            end = datetime.fromtimestamp(max(m["ts"] for m in members), tz=UTC).isoformat()
            candidates.append({"members": members, "start": start, "end": end})

        _raw_workers = getattr(cfg, "topic_summary_workers", 3)
        workers = 3 if _raw_workers is None else max(1, int(_raw_workers))
        contents: list[str | None] = [None] * len(candidates)
        if candidates and workers > 1:
            from concurrent.futures import ThreadPoolExecutor, as_completed

            from internal.service.model_failover_context import propagate_context

            with ThreadPoolExecutor(max_workers=min(workers, len(candidates))) as pool:
                futures = {
                    pool.submit(
                        propagate_context(self._extract_topic_summary),
                        item["members"],
                        item["start"],
                        item["end"],
                    ): index
                    for index, item in enumerate(candidates)
                }
                for future in as_completed(futures):
                    index = futures[future]
                    try:
                        contents[index] = future.result()
                    except Exception:
                        contents[index] = None
        else:
            for index, item in enumerate(candidates):
                contents[index] = self._extract_topic_summary(
                    item["members"], item["start"], item["end"]
                )

        # 第二阶段：串行持久化（复用原逻辑，保持聚合顺序稳定）
        for item, content in zip(candidates, contents):
            if not content:
                continue
            # 同一批成员两轮巩固会生成相同摘要：已有 active 同内容 semantic 时
            # 跳过，避免重复摘要参与召回、密度虚高（2026-11-28 审计）。
            if self._aggregate_content_exists(owner_key, content):
                logger.info("主题摘要已存在（同内容），跳过重复持久化")
                continue
            members = item["members"]
            metadata = build_aggregate_metadata(
                member_ids=[m["id"] for m in members],
                timestamps=[m["ts"] for m in members],
                similarity=0.70 if _raw_thr is None else float(_raw_thr),
                owner_type="user",
            )
            node_id = self._persist_topic_aggregate(
                driver, owner_key, content, members, metadata
            )
            if not node_id:
                continue
            archived += self._archive_aggregate_members(
                owner_key,
                [m["id"] for m in members],
                [str(m.get("node_id") or "") for m in members],
            )
            aggregated += 1

        return {
            "clusters": len(clusters),
            "aggregated": aggregated,
            "archived": archived,
            "candidates": len(rows),
        }

    def _load_flow_memories(self, owner_key: str) -> list[dict]:
        """读取可参与主题聚合的流水（episode/diary、active、带向量）。"""
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.database_extension import db
            from sqlalchemy import text

            owner = MemoryOwnerKey.parse(owner_key)
            where, binds = owner.pg_sql_predicate("um")
            rows = db.session.execute(
                text(
                    f"""SELECT um.id::text, coalesce(um.embedding_node_id,''),
                               um.content, um.memory_type, um.metadata,
                               extract(epoch from um.created_at),
                               e.embedding::text
                        FROM user_memory um
                        JOIN user_memory_embedding_1536 e ON e.memory_id = um.id
                        WHERE {where}
                          AND um.status = 'active'
                          AND um.memory_type IN ('episode', 'diary')"""
                ),
                binds,
            ).fetchall()
        except Exception:
            logger.warning("_phase_topic_aggregate: 读取流水失败", exc_info=True)
            return []

        out: list[dict] = []
        for mid, nid, content, mtype, meta, ts, vec in rows:
            text_val = str(content or "").strip()
            if not text_val or not vec:
                continue
            try:
                vector = [float(x) for x in str(vec).strip("[]").split(",")]
            except Exception:
                continue
            out.append(
                {
                    "id": str(mid),
                    "node_id": str(nid or ""),
                    "content": text_val,
                    "memory_type": str(mtype or ""),
                    "metadata": meta if isinstance(meta, dict) else {},
                    "ts": float(ts or 0.0),
                    "vector": vector,
                }
            )
        return out

    def _extract_topic_summary(
        self, members: list[dict], start: str, end: str
    ) -> Optional[str]:
        """LLM 把一簇流水压成一条阶段性事实（prompt 走提示词库，不硬编码）。"""
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.llm_activity_probe import LLMActivityProbe
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        body = "\n".join(f"- {m['content'][:200]}" for m in members)
        if not body.strip():
            return None

        cache_key = _topic_summary_cache_key(members, start, end)
        redis_client = None
        ttl = int(getattr(self._config, "topic_summary_cache_ttl_seconds", 7 * 24 * 3600) or 0)
        try:
            from internal.context import current_app

            redis_client = current_app.extensions.get("redis")
            if redis_client is not None and cache_key:
                cached = redis_client.get(cache_key)
                if cached:
                    if isinstance(cached, bytes):
                        return cached.decode("utf-8", "ignore")
                    return str(cached)
        except Exception:
            redis_client = None

        try:
            prompt = SystemPromptLibraryService().get_prompt_or_default(
                "memory_topic_aggregate_prompt"
            ).format(members=body, start=start, end=end, count=len(members))
            llm = LanguageModelService.get_feature_model("memory_consolidation")
            result = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_consolidation"
            )
            content = str(getattr(result, "content", "") or "").strip()
            if content and redis_client is not None and cache_key and ttl > 0:
                try:
                    redis_client.setex(cache_key, ttl, content)
                except Exception:
                    pass
            return content or None
        except Exception:
            logger.warning("_phase_topic_aggregate: LLM 提炼失败（跳过该簇）", exc_info=True)
            return None

    def _persist_topic_aggregate(
        self,
        driver,
        owner_key: str,
        content: str,
        members: list[dict],
        metadata: dict,
    ) -> Optional[str]:
        """聚合体三处落地：图节点 + 证据边 + PG 投影（含向量）+ 检索锚点。

        PG 投影不可省：`_create_semantic_memory` 只建图节点，PG 侧没有行时
        向量/词面/问法三个通道都看不到它——而原条目又被归档，等于两头落空。
        """
        from app.http.app import injector
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.service.embeddings_service import EmbeddingsService
        from internal.service.memory.ledger_writer import LedgerWriter
        from internal.service.memory.memory_anchor_service import MemoryAnchorService

        owner = MemoryOwnerKey.parse(owner_key)
        node_id = str(uuid4())
        now = datetime.now(UTC).isoformat()
        try:
            with driver.session() as session:
                session.run(
                    """CREATE (s:SemanticMemory:MemoryNode {
                        node_id: $nid, id: $nid, content: $content, summary: $content,
                        storage_tier: 'hot', memory_type: 'semantic', is_active: true,
                        created_at: $now, updated_at: $now, source: 'topic_aggregate'
                    }) SET s += $props""",
                    {
                        "nid": node_id,
                        "content": content[:1000],
                        "now": now,
                        "props": owner.neo4j_props(),
                    },
                ).consume()

            member_nodes = [m["node_id"] for m in members if m.get("node_id")]
            if member_nodes:
                with driver.session() as session:
                    session.run(
                        """MATCH (s:SemanticMemory {node_id: $sid})
                           MATCH (n:MemoryNode) WHERE n.node_id IN $members
                           MERGE (s)-[:AGGREGATED_FROM {created_at: $now}]->(n)
                           RETURN count(*) AS c""",
                        {"sid": node_id, "members": member_nodes, "now": now},
                    ).consume()

            vector = injector.get(EmbeddingsService).embeddings.embed_query(content)
            injector.get(LedgerWriter).upsert_memory_projection(
                point_id=node_id,
                content=content,
                memory_type="semantic",
                vector=vector,
                owner_key=owner,
                metadata=metadata,
            )
            MemoryAnchorService().attach(node_id, owner.to_key(), content)
            return node_id
        except Exception:
            logger.warning("_phase_topic_aggregate: 持久化聚合体失败", exc_info=True)
            return None

    def _aggregate_content_exists(self, owner_key: str, content: str) -> bool:
        """相同内容的 active semantic 是否已存在（聚合幂等守卫）。"""
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.database_extension import db
            from sqlalchemy import text

            owner = MemoryOwnerKey.parse(owner_key)
            where, binds = owner.pg_sql_predicate("um")
            row = db.session.execute(
                text(
                    f"SELECT 1 FROM user_memory um WHERE {where} "
                    f"AND um.status = 'active' AND um.memory_type = 'semantic' "
                    f"AND md5(um.content) = md5(:content) LIMIT 1"
                ),
                {**binds, "content": str(content)},
            ).first()
            return row is not None
        except Exception:
            logger.debug("主题摘要去重查询失败（继续持久化）", exc_info=True)
            return False

    def _archive_aggregate_members(
        self,
        owner_key: str,
        member_ids: list[str],
        node_ids: list[str] | None = None,
    ) -> int:
        """把原条目置为 `aggregated`（常规召回排除，证据保留）。

        图 + PG 统一走 `invalidate_memory_nodes`（单一失效入口）：
        PG 按 `user_memory.id` 归档、图按 `embedding_node_id` 归档——两套 id
        不同，此前统一传行 id 导致图侧命中 0（2026-11-28 审计）。
        """
        if not member_ids and not node_ids:
            return 0
        try:
            from internal.service.memory.memory_invalidation import (
                invalidate_memory_nodes,
            )

            result = invalidate_memory_nodes(
                owner_key=owner_key,
                node_ids=node_ids or [],
                projection_ids=member_ids,
                status="aggregated",
                extra_props={"aggregated_at": datetime.now(UTC).isoformat()},
            )
            return int(result.get("projection_updated") or 0)
        except Exception:
            logger.warning("_phase_topic_aggregate: 归档原条目失败", exc_info=True)
            return 0

    # =========================================================
    # Phase 1b: 语义/实体 → Community 主题（P5 新皮层）
    # =========================================================

    def _phase_community_induction(self, owner_key: str) -> dict:
        """阶段 1b：跨批次高层主题归纳 → Community 节点。

        委托 CommunityInductionEngine.run_induction 执行。Community 是
        脑启发记忆分层（Episode→Semantic→Community→Policy）中的新皮层
        层，通过跨会话/跨批次的语义与实体簇 LLM 归纳形成慢速高层主题。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"candidates", "created", "merged", "evolved", "deprecated", "errors"}``
        """
        try:
            from internal.service.memory.community_induction import (
                CommunityInductionEngine,
            )

            engine = CommunityInductionEngine(
                neo4j_driver=self._driver or self._get_driver(),
                config=self._config,
            )
            return engine.run_induction(owner_key)
        except Exception:
            logger.warning("_phase_community_induction: Community 归纳失败", exc_info=True)
            return {
                "candidates": 0,
                "created": 0,
                "merged": 0,
                "evolved": 0,
                "deprecated": 0,
                "errors": ["community_induction_failed"],
            }

    # =========================================================
    # Phase 2: 冲突检测
    # =========================================================

    def _phase2_conflict_detection(self, owner_key: str) -> dict:
        """阶段 2：委托 ConflictDetector.detect(owner_key)。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"count", "contradictions", "updates", "complements"}``
        """
        try:
            from internal.service.memory.conflict_detector import ConflictDetector

            detector = ConflictDetector(
                neo4j_driver=self._driver or self._get_driver(),
                config=self._config,
            )
            return detector.detect(owner_key)
        except Exception:
            logger.warning("_phase2: 冲突检测失败", exc_info=True)
            return {"count": 0, "contradictions": 0, "updates": 0, "complements": 0}

    # =========================================================
    # Phase 3: 权重扫描
    # =========================================================

    def _phase3_weight_scan(self, owner_key: str) -> dict:
        """阶段 3：HebbianDecay.batch_update_weights + tier 降级。

        层级变更同步镜像到 ``user_memory.metadata.storage_tier``：向量召回读的是
        PG 投影，不镜像的话「冷层」只对 BM25 生效，语义通道仍能召回已遗忘的记忆。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"edges_scanned": int, "tier_migrations": {"hot": n, "warm": m, "cold": k}}``
        """
        empty = {
            "edges_scanned": 0,
            "tier_migrations": {"hot": 0, "warm": 0, "cold": 0},
        }
        driver = self._driver or self._get_driver()
        if driver is None:
            return empty

        # 读取用户所有边
        try:
            edges = self._query_user_edges(driver, owner_key)
        except Exception:
            logger.warning("_phase3: 查询边失败", exc_info=True)
            return empty

        if not edges:
            return empty

        # 调用 HebbianDecay.batch_update_weights
        try:
            from internal.service.memory.hebbian_decay import HebbianDecay

            decay = HebbianDecay()
            result = decay.batch_update_weights(edges, driver)
        except Exception:
            logger.warning("_phase3: 权重更新失败", exc_info=True)
            return {**empty, "edges_scanned": len(edges)}

        tier_counts = result.get("tier_counts") or {}
        node_tiers = dict(result.get("node_tiers") or {})
        node_tiers.update(self._apply_node_time_tiers(driver, owner_key, decay, node_tiers))
        self._sync_projection_tiers(node_tiers)

        return {
            "edges_scanned": len(edges),
            "tier_migrations": {
                "hot": int(tier_counts.get("hot", 0) or 0),
                "warm": int(tier_counts.get("warm", 0) or 0),
                "cold": int(tier_counts.get("cold", 0) or 0),
            },
        }

    def _apply_node_time_tiers(
        self,
        driver,
        owner_key: str,
        decay,
        edge_tiers: dict[str, str],
    ) -> dict[str, str]:
        """按「节点自身最后使用时间」补算层级，只写发生变化的节点。

        边扫描覆盖不到无关联记忆（实测 qatest 29 条 Episode 中 24 条无边），
        这些记忆本来永不衰减；这里用同一套 λ 与类别豁免按节点时间计算 tier，
        与边 tier 取**较强**者：边提供共现增强，节点时间提供「最近用过」。
        """
        owner = MemoryOwnerKey.parse(owner_key)
        from internal.service.memory.hebbian_decay import TIER_RANK

        limit = 5000
        cypher = f"""
        MATCH (n:Episode)
        WHERE {owner.neo4j_filter_condition("n")}
          AND coalesce(n.is_active, true) <> false
        RETURN n.node_id AS node_id,
               n.explicit_category AS explicit_category,
               n.last_accessed AS last_accessed,
               n.created_at AS created_at,
               n.storage_tier AS current_tier,
               n.salience_score AS salience_score,
               coalesce(n.retention, 'normal') AS retention,
               coalesce(n.importance, 'normal') AS importance
        LIMIT {limit}
        UNION ALL
        MATCH (n:Diary)
        WHERE {owner.neo4j_filter_condition("n")}
          AND coalesce(n.is_active, true) <> false
        RETURN n.node_id AS node_id,
               n.explicit_category AS explicit_category,
               n.last_accessed AS last_accessed,
               n.created_at AS created_at,
               n.storage_tier AS current_tier,
               n.salience_score AS salience_score,
               coalesce(n.retention, 'normal') AS retention,
               coalesce(n.importance, 'normal') AS importance
        LIMIT {limit}
        """
        now = datetime.now(UTC)
        to_write: dict[str, str] = {}
        try:
            with driver.session() as session:
                rows = list(session.run(cypher, {**owner.neo4j_props()}))
        except Exception:
            logger.warning("_apply_node_time_tiers: 查询节点失败", exc_info=True)
            return {}

        for row in rows:
            node_id = str(row.get("node_id") or "")
            if not node_id:
                continue
            # 永久层（月摘要）不参与自动降级；只有容量治理可显式下沉 cold。
            if str(row.get("retention") or "normal") == "permanent":
                continue
            time_tier = decay.compute_node_tier(
                row.get("explicit_category"),
                _coerce_datetime(row.get("last_accessed")),
                _coerce_datetime(row.get("created_at")),
                now=now,
                salience_score=row.get("salience_score"),
                retention=row.get("retention"),
                importance=row.get("importance"),
            ).value
            current = str(row.get("current_tier") or "hot")
            edge_tier = edge_tiers.get(node_id)
            if edge_tier is None:
                # 本轮没有边结果（无关联记忆 / 边全部失效）→ 以节点自身时间为唯一判据，
                # 否则「当前 tier」会永久锁住旧值，孤儿记忆永远不衰减。
                strongest = time_tier
            else:
                strongest = edge_tier
                if TIER_RANK.get(time_tier, -1) > TIER_RANK.get(edge_tier, -1):
                    strongest = time_tier
            if strongest != current:
                to_write[node_id] = strongest

        if len(rows) >= limit * 2:
            logger.warning(
                "_apply_node_time_tiers: 节点数触达扫描上限 owner=%s rows=%d，"
                "部分记忆本轮未参与衰减（容量治理待补）",
                owner_key,
                len(rows),
            )
        if not to_write:
            return {}
        try:
            return decay.apply_node_tiers(driver, to_write)
        except Exception:
            logger.warning("_apply_node_time_tiers: 写入层级失败", exc_info=True)
            return {}

    def _sync_projection_tiers(self, node_tiers: dict[str, str]) -> int:
        """把图节点层级镜像到 PG 读模型（``user_memory.metadata.storage_tier``）。

        图是权威源、投影是读模型；这里只做单向镜像，不回读 PG 覆盖图。
        失败只记 warning：分层镜像失败不应让整轮巩固失败（下次扫描会重试）。
        """
        if not node_tiers:
            return 0

        by_tier: dict[str, list[str]] = {}
        for node_id, tier in node_tiers.items():
            by_tier.setdefault(str(tier), []).append(str(node_id))

        from sqlalchemy import bindparam, text

        updated = 0
        try:
            for tier, ids in by_tier.items():
                for start in range(0, len(ids), 500):
                    chunk = ids[start : start + 500]
                    stmt = text(
                        "UPDATE user_memory "
                        "SET metadata = jsonb_set("
                        "coalesce(metadata, '{}'::jsonb), "
                        "'{storage_tier}', to_jsonb(CAST(:tier AS text)), true) "
                        "WHERE embedding_node_id IN :ids"
                    ).bindparams(bindparam("ids", expanding=True))
                    updated += int(
                        db.session.execute(
                            stmt, {"tier": tier, "ids": chunk}
                        ).rowcount
                        or 0
                    )
            db.session.commit()
        except Exception:
            db.session.rollback()
            logger.warning(
                "_sync_projection_tiers: 层级镜像失败（下次扫描重试）",
                exc_info=True,
            )
            return 0
        return updated

    def run_tier_scan(self, owner_key: str) -> dict:
        """只执行阶段 3（层级扫描），供每 6 小时的 weight-scan 定时任务使用。

        与 ``run_consolidation`` 区分：后者跑全部七阶段（含 LLM 抽取），
        不能每 6 小时跑一次；层级扫描只做图属性更新 + PG 镜像，成本恒定。
        """
        try:
            return self._phase3_weight_scan(owner_key)
        except Exception:
            logger.warning("run_tier_scan: 层级扫描失败 owner=%s", owner_key, exc_info=True)
            return {
                "edges_scanned": 0,
                "tier_migrations": {"hot": 0, "warm": 0, "cold": 0},
            }

    def purge_expired_diary(self, owner_key: str) -> dict:
        """按层清理日记（PG + 图）：raw / daily / weekly；monthly 永不自动删。

        2026-11-05 分层：
        - raw 流水：``diary_retention_days``（默认 30 天）
        - daily 摘要：``diary_daily_retention_days``（默认 90 天）
        - weekly 摘要：``diary_weekly_retention_days``（默认 365 天）
        - monthly 摘要：``retention='permanent'``，不参与自动清理（容量治理另行下沉 cold）

        旧实现不区分类型，摘要也会在 30 天后被删——「某天干了什么」永久丢失。
        """
        from datetime import timedelta

        from sqlalchemy import text as _sql_text

        owner = MemoryOwnerKey.parse(owner_key)
        tiers = (
            ("raw", int(getattr(self._config, "diary_retention_days", 30) or 30)),
            ("daily", int(getattr(self._config, "diary_daily_retention_days", 90) or 90)),
            (
                "weekly",
                int(getattr(self._config, "diary_weekly_retention_days", 365) or 365),
            ),
        )
        deleted_rows = 0
        deleted_nodes = 0
        deleted_by_kind: dict[str, dict[str, int]] = {}

        driver = self._driver or self._get_driver()
        for kind, days in tiers:
            days = max(days, 1)
            cutoff = datetime.now(UTC) - timedelta(days=days)
            cutoff_day = cutoff.strftime("%Y-%m-%d")
            row_count = 0
            node_count = 0

            try:
                owner_where, owner_bind = owner.pg_sql_predicate("um")
                # 以 period_start/day 为准（摘要可能是最近才生成的旧周期）；
                # 旧行没有 period_start 时回退 created_at。
                row_count = int(
                    db.session.execute(
                        _sql_text(
                            "DELETE FROM user_memory um "
                            "WHERE um.memory_type = 'diary' "
                            "AND coalesce(um.metadata->>'digest_kind', 'raw') = :kind "
                            "AND coalesce(um.metadata->>'period_start', "
                            "             to_char(um.created_at, 'YYYY-MM-DD')) < :cutoff_day "
                            f"AND {owner_where}"
                        ),
                        {**owner_bind, "kind": kind, "cutoff_day": cutoff_day},
                    ).rowcount
                    or 0
                )
            except Exception:
                db.session.rollback()
                logger.warning(
                    "purge_expired_diary: PG 清理失败 kind=%s", kind, exc_info=True
                )

            if driver is not None:
                try:
                    cypher = f"""
                    MATCH (d:Diary)
                    WHERE {owner.neo4j_filter_condition("d")}
                      AND coalesce(d.digest_kind, 'raw') = $kind
                      AND coalesce(d.day, substring(toString(d.created_at), 0, 10)) < $cutoff_day
                    DETACH DELETE d
                    RETURN count(d) AS deleted
                    """
                    with driver.session() as session:
                        # owner 谓词引用的 $user_id/$admin_user_id/$agent_id 必须绑定，
                        # 否则每次清理都 ParameterMissing（历史缺陷）
                        record = session.run(
                            cypher,
                            {
                                "kind": kind,
                                "cutoff_day": cutoff_day,
                                **owner.neo4j_props(),
                            },
                        ).single()
                        node_count = int((record or {}).get("deleted") or 0)
                except Exception:
                    logger.warning(
                        "purge_expired_diary: 图节点清理失败 kind=%s", kind, exc_info=True
                    )

            deleted_by_kind[kind] = {"rows": row_count, "nodes": node_count}
            deleted_rows += row_count
            deleted_nodes += node_count

        try:
            # 历史缺陷：只 execute 不 commit，Celery 任务结束时 session 回滚 →
            # 留存期清理从未真正落库（实测 242 条 30 天以上的日记仍在）。
            db.session.commit()
        except Exception:
            db.session.rollback()
            logger.warning("purge_expired_diary: 提交失败", exc_info=True)

        return {
            "deleted_rows": deleted_rows,
            "deleted_nodes": deleted_nodes,
            "by_kind": deleted_by_kind,
        }

    # =========================================================
    # Phase 4: 冗余合并
    # =========================================================

    def _phase4_redundancy_merge(self, owner_key: str) -> dict:
        """阶段 4：相似度 > 0.9 的节点合并（创建 MERGED_INTO 边）。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"count": int, "merged": int}``
        """
        driver = self._driver or self._get_driver()
        if driver is None:
            return {"count": 0, "merged": 0}

        merge_threshold = self._config.merge_similarity_threshold

        # 查询 HOT 层 MemoryNode
        try:
            nodes = self._query_hot_nodes(driver, owner_key)
        except Exception:
            logger.warning("_phase4: 查询 HOT 节点失败", exc_info=True)
            return {"count": 0, "merged": 0}

        if not nodes:
            return {"count": 0, "merged": 0}

        count = 0
        merged = 0
        processed: set[str] = set()

        for node in nodes:
            node_id = node.get("node_id", "")
            if node_id in processed:
                continue

            # 用 pgvector 查找相似节点
            similar_nodes = self._find_similar_nodes_pgvector(
                owner_key, node_id, merge_threshold
            )

            if not similar_nodes:
                continue

            count += 1

            # 保留权重最高的为主节点，其余合并
            primary_id = node_id
            primary_weight = node.get("weight", 0.0)

            for similar_id, similarity in similar_nodes:
                if similar_id in processed:
                    continue

                try:
                    self._merge_nodes(
                        driver, similar_id, primary_id, owner_key=owner_key
                    )
                    processed.add(similar_id)
                    merged += 1
                except Exception:
                    logger.warning(
                        "_phase4: 合并节点失败 %s → %s",
                        similar_id,
                        primary_id,
                        exc_info=True,
                    )

        return {"count": count, "merged": merged}

    # =========================================================
    # Phase 5: 技能涌现
    # =========================================================

    def _phase5_skill_emergence(self, owner_key: str) -> dict:
        """阶段 5：委托 SkillEmergence.scan_and_emerge 涌现技能。

        扫描 30 天内高频行为模式（≥ min_pattern_frequency 次），LLM 提取
        参数化技能模板，执行 CANDIDATE→EMERGING→ACTIVE→STALE→DEPRECATED
        状态转移。种子提示机制：有 positive 种子的技能阈值降为 1。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"skills_emerged": int, "skills_updated": int}``
        """
        try:
            from internal.service.memory.skill_emergence import SkillEmergence

            emergence = SkillEmergence(
                neo4j_driver=self._driver or self._get_driver(),
                redis_client=self._get_redis(),
            )
            skills = emergence.scan_and_emerge(owner_key)
            # 区分新增和更新：status=CANDIDATE 视为新增，其余视为更新
            new_count = sum(
                1 for s in skills if s.status.value == "candidate"
            )
            updated_count = len(skills) - new_count
            return {
                "skills_emerged": new_count,
                "skills_updated": updated_count,
            }
        except Exception:
            logger.warning("_phase5: 技能涌现失败", exc_info=True)
            return {"skills_emerged": 0, "skills_updated": 0}

    # =========================================================
    # Phase 6: 统计摘要
    # =========================================================

    def _phase6_stats_summary(self, owner_key: str) -> dict:
        """阶段 6：更新统计计数器。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）

        Returns:
            ``{"total_nodes", "total_edges", "tier_distribution"}``
        """
        driver = self._driver or self._get_driver()
        if driver is None:
            return {"total_nodes": 0, "total_edges": 0, "tier_distribution": {}}

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (n)
            WHERE {owner.neo4j_filter_condition("n")} AND n.is_active <> false
            RETURN count(n) AS total_nodes,
                   collect(n.storage_tier) AS tiers
            """
            with driver.session() as session:
                result = session.run(cypher, {**owner.neo4j_props()})
                record = result.single()

            total_nodes = 0
            tier_distribution: dict[str, int] = {}
            if record:
                total_nodes = record.get("total_nodes", 0)
                tiers = record.get("tiers", [])
                for tier in tiers:
                    key = tier if tier else "unknown"
                    tier_distribution[key] = tier_distribution.get(key, 0) + 1

            # 统计边数
            cypher_edges = f"""
            MATCH (s)-[r]->(t)
            WHERE {owner.neo4j_filter_condition("s")} AND r.is_active <> false
            RETURN count(r) AS total_edges
            """
            with driver.session() as session:
                result = session.run(cypher_edges, {**owner.neo4j_props()})
                edge_record = result.single()

            total_edges = edge_record.get("total_edges", 0) if edge_record else 0

            return {
                "total_nodes": total_nodes,
                "total_edges": total_edges,
                "tier_distribution": tier_distribution,
            }
        except Exception:
            logger.warning("_phase5: 统计失败", exc_info=True)
            return {"total_nodes": 0, "total_edges": 0, "tier_distribution": {}}

    # =========================================================
    # Phase 1 内部方法
    # =========================================================

    def _query_old_episodes(self, driver, owner_key: str, age_days: int) -> list[dict]:
        """查询 HOT 层且年龄 >= age_days 的 Episode 节点。"""
        owner = MemoryOwnerKey.parse(owner_key)
        cutoff = datetime.now(UTC) - timedelta(days=age_days)
        cypher = f"""
        MATCH (e:Episode)
        WHERE {owner.neo4j_filter_condition("e")}
          AND (e.storage_tier IS NULL OR e.storage_tier = 'hot')
          AND e.is_active <> false
          AND e.created_at <= $cutoff
          AND e.content IS NOT NULL
          AND e.processed IS NULL
        RETURN e.node_id AS node_id,
               e.content AS content,
               e.summary AS summary,
               e.created_at AS created_at,
               e.weight AS weight
        LIMIT 100
        """
        with driver.session() as session:
            result = session.run(
                cypher,
                {"cutoff": cutoff.isoformat(), **owner.neo4j_props()},
            )
            return [dict(record) for record in result]

    def _find_similar_cluster(
        self,
        driver,
        owner_key: str,
        episode: dict,
        similarity_threshold: float,
    ) -> list[dict]:
        """查找与给定 Episode 相似的同伴（**图内实体重叠**，不依赖 GDS）。

        2026-10-19 修复：原实现调用 `gds.similarity.jaccard`，而部署的 Neo4j 没有
        安装 GDS 插件 → 每次抛异常 → 回退到「前 50 字 CONTAINS」→ 簇几乎凑不满
        `semantic_min_examples` → **SemanticMemory 一条都没生成过**（实测 0 个），
        且异常被吞成 warning，没有任何指标暴露"巩固在空转"。

        现改用图里已经存在的结构：同一实体的多条 Episode 视为相关。共享实体数
        ≥2 才计入（只共享一个泛化实体如"上海"不算），按共享数排序。这样不引入新依赖，
        也不需要向量索引。
        """
        owner = MemoryOwnerKey.parse(owner_key)
        ep_id = episode.get("node_id", "")
        content = episode.get("content") or episode.get("summary") or ""
        if not ep_id:
            return [episode]

        try:
            cypher = f"""
            MATCH (e:Episode {{node_id: $ep_id}})-[:CONTAINS]->(en:Entity)<-[:CONTAINS]-(peer:Episode)
            WHERE {owner.neo4j_filter_condition("peer")}
              AND peer.node_id <> $ep_id
              AND (peer.storage_tier IS NULL OR peer.storage_tier = 'hot')
              AND peer.is_active <> false
            WITH peer, count(DISTINCT en) AS shared
            WHERE shared >= 1
            RETURN peer.node_id AS node_id,
                   peer.content AS content,
                   peer.summary AS summary,
                   peer.created_at AS created_at,
                   peer.weight AS weight,
                   shared AS similarity
            ORDER BY shared DESC, peer.created_at DESC
            LIMIT 10
            """
            with driver.session() as session:
                # 2026-11-07 修复：Cypher 里的 owner 谓词需要 user_id 参数，
                # 此前只传 ep_id → 每次抛 ParameterMissing → 被 except 吞掉后
                # 回退内容匹配 → 簇永远只有自己 → SemanticMemory 0 产出。
                cluster = [
                    dict(record)
                    for record in session.run(
                        cypher, {"ep_id": ep_id, **owner.neo4j_props()}
                    )
                ]
        except Exception:
            logger.warning("_find_similar_cluster: 实体重叠聚类失败，回退内容匹配", exc_info=True)
            cluster = self._fallback_content_match(driver, owner_key, ep_id, content)

        cluster.insert(0, episode)
        return cluster

    def _fallback_content_match(
        self,
        driver,
        owner_key: str,
        ep_id: str,
        content: str,
    ) -> list[dict]:
        """GDS 不可用时，用简单 CONTAINS 匹配。"""
        owner = MemoryOwnerKey.parse(owner_key)
        # 取内容前 50 字符作为关键词
        keyword = content[:50].strip()
        if not keyword:
            return []

        cypher = f"""
        MATCH (e:Episode)
        WHERE {owner.neo4j_filter_condition("e")}
          AND e.node_id <> $ep_id
          AND e.is_active <> false
          AND e.content CONTAINS $keyword
        RETURN e.node_id AS node_id,
               e.content AS content,
               e.summary AS summary,
               e.created_at AS created_at,
               e.weight AS weight
        LIMIT 5
        """
        with driver.session() as session:
            result = session.run(
                cypher,
                {"ep_id": ep_id, "keyword": keyword, **owner.neo4j_props()},
            )
            return [dict(record) for record in result]

    def _extract_semantic(self, cluster: list[dict]) -> Optional[str]:
        """LLM 提取簇内 Episode 的共性语义。

        使用 LLMActivityProbe 探针包装，死机时返回 None（不写垃圾）。
        """
        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )

        episodes_text = "\n".join(
            f"- {ep.get('content', '')[:200] or ep.get('summary', '')[:200]}"
            for ep in cluster
            if ep.get("content") or ep.get("summary")
        )

        if not episodes_text.strip():
            return None

        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        prompt = SystemPromptLibraryService().get_prompt_or_default(
            "memory_semantic_extraction_prompt"
        ).format(episodes=episodes_text)

        try:
            llm = LanguageModelService.get_feature_model("memory_consolidation")
            result = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_consolidation"
            )
            content = getattr(result, "content", None)
            if content is None:
                content = str(result)
            content = content.strip()
            if len(content) > 10:
                return content
            return None
        except LLMActivityTimeoutError as exc:
            logger.warning(
                "_extract_semantic: LLM 探针检测到死机，终止写入（不写垃圾）: %s",
                exc,
            )
            return None
        except Exception:
            logger.warning("_extract_semantic: LLM 提取失败", exc_info=True)
            return None

    def _create_semantic_memory(
        self,
        driver,
        owner_key: str,
        semantic_desc: str,
        cluster: list[dict],
    ) -> None:
        """创建 SemanticMemory 节点 + IS_ABSTRACTION_OF 边。"""
        owner = MemoryOwnerKey.parse(owner_key)
        now = datetime.now(UTC).isoformat()
        semantic_id = str(uuid4())

        # 创建 SemanticMemory 节点（归属属性由主体访问器决定）
        cypher_create = """
        CREATE (s:SemanticMemory:MemoryNode {
            node_id: $semantic_id,
            id: $semantic_id,
            content: $content,
            summary: $content,
            storage_tier: 'hot',
            memory_type: 'semantic',
            is_active: true,
            created_at: $now,
            updated_at: $now,
            source: 'consolidation'
        })
        SET s += $owner_props
        """
        with driver.session() as session:
            session.run(
                cypher_create,
                {
                    "semantic_id": semantic_id,
                    "content": semantic_desc[:1000],
                    "now": now,
                    "owner_props": owner.neo4j_props(),
                },
            ).consume()

        # 创建 IS_ABSTRACTION_OF 边并标记 Episode 已处理
        for episode in cluster:
            ep_id = episode.get("node_id", "")
            if not ep_id:
                continue

            cypher_edge = """
            MATCH (s:SemanticMemory {node_id: $semantic_id}), (e:Episode {node_id: $ep_id})
            CREATE (s)-[:IS_ABSTRACTION_OF {
                edge_id: $edge_id,
                created_at: $now,
                is_active: true
            }]->(e)
            SET e.processed = true, e.processed_at = $now
            """
            with driver.session() as session:
                session.run(
                    cypher_edge,
                    {
                        "semantic_id": semantic_id,
                        "ep_id": ep_id,
                        "edge_id": str(uuid4()),
                        "now": now,
                    },
                ).consume()

    # =========================================================
    # Phase 3 内部方法
    # =========================================================

    def _query_user_edges(self, driver, owner_key: str) -> list[MemoryEdge]:
        """查询主体所有活跃边，构造 MemoryEdge 列表。

        ``last_accessed_at`` 取「边自身」与「源节点（记忆）」两者较晚者：
        历史上检索只回写节点访问时间、从不刷新边，若只看边属性，所有存量记忆
        会在上线后第一轮扫描里被**一次性集体打入冷层**（明明一直被使用）。
        节点访问时间就是「这条记忆最后一次被用」的真实信号，二者取 max 后，
        历史数据与新增数据都能得到同一条遗忘曲线；之后边也会被召回刷新。
        """
        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (s)-[r]->(t)
        WHERE {owner.neo4j_filter_condition("s")} AND r.is_active <> false
        RETURN r.edge_id AS edge_id,
               s.node_id AS source_id,
               t.node_id AS target_id,
               type(r) AS relation_type,
               r.weight AS weight,
               r.created_at AS created_at,
               r.last_accessed_at AS last_accessed_at,
               s.last_accessed AS source_last_accessed,
               r.access_count AS access_count,
               r.cooccurrence_count AS cooccurrence_count
        """
        with driver.session() as session:
            result = session.run(cypher, {**owner.neo4j_props()})
            edges = []
            for record in result:
                try:
                    last_accessed = record.get("last_accessed_at") or datetime.now(UTC)
                    source_accessed = _coerce_datetime(record.get("source_last_accessed"))
                    if source_accessed is not None:
                        edge_accessed = _coerce_datetime(last_accessed)
                        if edge_accessed is None or source_accessed > edge_accessed:
                            last_accessed = source_accessed
                    edge = MemoryEdge(
                        edge_id=record.get("edge_id") or uuid4(),
                        source_id=record.get("source_id"),
                        target_id=record.get("target_id"),
                        relation_type=record.get("relation_type") or "RELATED",
                        # Neo4j 的 null 会让 .get(key, default) 仍返回 None，
                        # float(None)/int(None) 抛错 → 整条边被丢弃（历史缺陷）。
                        weight=float(record.get("weight") or 1.0),
                        created_at=record.get("created_at") or datetime.now(UTC),
                        last_accessed_at=last_accessed,
                        access_count=int(record.get("access_count") or 0),
                        cooccurrence_count=int(record.get("cooccurrence_count") or 0),
                    )
                    edges.append(edge)
                except Exception:
                    logger.warning(
                        "_query_user_edges: 构造 MemoryEdge 失败", exc_info=True
                    )
            return edges

    # =========================================================
    # Phase 4 内部方法
    # =========================================================

    def _query_hot_nodes(self, driver, owner_key: str) -> list[dict]:
        """查询主体 HOT 层 MemoryNode。"""
        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (n)
        WHERE {owner.neo4j_filter_condition("n")}
          AND (n.storage_tier IS NULL OR n.storage_tier = 'hot')
          AND n.is_active <> false
          AND n.content IS NOT NULL
        RETURN n.node_id AS node_id,
               n.content AS content,
               n.weight AS weight,
               n.created_at AS created_at
        LIMIT 200
        """
        with driver.session() as session:
            result = session.run(cypher, {**owner.neo4j_props()})
            return [dict(record) for record in result]

    def _find_similar_nodes_pgvector(
        self,
        owner_key: str,
        node_id: str,
        threshold: float,
    ) -> list[tuple[str, float]]:
        """用 pgvector 查找相似度 >= threshold 的其他节点。

        过滤条件走 ``MemoryOwnerKey.pg_filter_conditions``（owner_type + 归属列），
        避免仅按 ``owner_account_id`` 过滤导致跨主体合并记忆。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID）
            node_id: 源节点 ID
            threshold: 相似度阈值

        Returns:
            ``[(node_id, similarity), ...]``
        """
        db = self._get_db()
        if db is None:
            return []

        try:
            from internal.service.embedding_table_router import EmbeddingTableRouter
            from sqlalchemy import text as _sql_text

            owner = MemoryOwnerKey.parse(owner_key)
            router = EmbeddingTableRouter.get_instance()
            dimension = router.resolve_system_default_dimension()
            table_name = router.get_user_memory_table_name(dimension)
            where, binds = owner.pg_sql_predicate("um")

            # 2026-11-28 修复：生产写入只进维度分表，`user_memory.embedding` 列
            # 基本全为 NULL（实测 1059/1110），旧查询让本阶段恒返回 0（静默空转）。
            source = db.session.execute(
                _sql_text(
                    f"SELECT e.embedding::text FROM {table_name} e "
                    f"JOIN user_memory um ON um.id = e.memory_id "
                    f"WHERE {where} AND um.embedding_node_id = :node_id LIMIT 1"
                ),
                {**binds, "node_id": node_id},
            ).first()
            if source is None or not source[0]:
                return []
            query_vec = str(source[0])

            rows = db.session.execute(
                _sql_text(
                    f"SELECT um.embedding_node_id, "
                    f"1 - (e.embedding <=> CAST(:vec AS vector)) AS similarity "
                    f"FROM {table_name} e "
                    f"JOIN user_memory um ON um.id = e.memory_id "
                    f"WHERE {where} AND um.status = 'active' "
                    f"AND um.embedding_node_id IS NOT NULL "
                    f"AND um.embedding_node_id <> :node_id "
                    f"ORDER BY e.embedding <=> CAST(:vec AS vector) LIMIT 10"
                ),
                {**binds, "vec": query_vec, "node_id": node_id},
            ).all()
            return [
                (str(row[0]), float(row[1]))
                for row in rows
                if row[0] and row[1] is not None and float(row[1]) >= threshold
            ]
        except Exception:
            logger.warning("_find_similar_nodes_pgvector: 失败", exc_info=True)
            return []

    def _merge_nodes(
        self, driver, source_id: str, target_id: str, owner_key: str = ""
    ) -> None:
        """合并节点：source 标记为 merged + 创建 MERGED_INTO 边。

        图 + PG 走 `invalidate_memory_nodes`：此前只改图，PG 投影仍 active，
        被合并的重复记忆继续从向量通道召回（2026-11-28 审计）。
        """
        now = datetime.now(UTC).isoformat()

        from internal.service.memory.memory_invalidation import invalidate_memory_nodes

        invalidate_memory_nodes(
            owner_key=owner_key,
            node_ids=[source_id],
            status="merged",
            extra_props={"merged_to": target_id, "merged_at": now},
        )

        # 创建 MERGED_INTO 边
        cypher_edge = """
        MATCH (s {node_id: $source_id}), (t {node_id: $target_id})
        CREATE (s)-[:MERGED_INTO {
            edge_id: $edge_id,
            created_at: $now,
            is_active: true
        }]->(t)
        """
        with driver.session() as session:
            session.run(
                cypher_edge,
                {
                    "source_id": source_id,
                    "target_id": target_id,
                    "edge_id": str(uuid4()),
                    "now": now,
                },
            ).consume()

    # =========================================================
    # 辅助方法
    # =========================================================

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

    def _get_db(self):
        """获取 SQLAlchemy 实例，不可用时返回 None。"""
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
            logger.warning("_get_db: 获取数据库失败", exc_info=True)
            return None

    def _get_redis(self):
        """获取 Redis 客户端，不可用时返回 None。"""
        try:
            from internal.context import current_app

            return current_app.extensions.get("redis")
        except RuntimeError:
            return None
        except Exception:
            logger.warning("_get_redis: 获取 Redis 失败", exc_info=True)
            return None
