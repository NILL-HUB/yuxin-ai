"""记忆写入编排服务（MemoryWriteService）。

封装从 ``MemoryEvent`` 到最终写入 Neo4j + pgvector 的完整编排逻辑，
供 API 端点（A4 MemoryHandler）和对话后自动触发（A5）复用。

三层决策架构（记忆写入优化）:
    1. ExplicitStatementDetector：显式陈述检测（正则预筛 + LLM 确认）
    2. WriteTimeConflictResolver：写时冲突解决（复用四时间戳模型）
    3. SalienceScorer：六因子显著性评分（含 explicitness 因子）

决策路径:
    - confidence >= fast_path_threshold (0.85)：快路径，直接 FULL 写入（跳过 SalienceScorer）
    - boost_threshold (0.5) <= confidence < fast_path_threshold：拉高路径，
      explicitness=0.8 走 6 因子评分
    - 非显式：直接写日记（不评分）

核心流程:
    MemoryEvent → 三层决策 → 按 WritePath 分流:
    - FULL:    提炼要点 + embed 要点 + 全量实体/关系 + 原文 raw_content 留档
    - SUMMARY: 提炼要点 + embed 要点 + 实体/关系(≤5)
    - DIARY:   确定性一行摘要（今天干了什么）+ 不抽实体/不向量，不参与常规召回

降级策略:
    全程异常捕获，任一环节失败时记 warning 日志并返回 None，不影响主流程。
    由 ``settings.memory_engine_enabled`` 总开关控制是否执行写入。
"""

import logging
from datetime import UTC, datetime
from typing import Any, Optional
from uuid import uuid4

from dataclasses import dataclass
from injector import inject

from internal.config.memory_settings import settings
from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.model.memory_models import (
    EventSource,
    ExplicitCategory,
    ExplicitDetectionResult,
    MemoryEvent,
    WritePath,
)
from internal.service.embeddings_service import EmbeddingsService
from internal.service.memory.entity_extractor import MemoryEntityExtractor
from internal.service.memory.encoding_policy import EncodingPolicy
from internal.service.memory.explicit_detector import ExplicitStatementDetector
from internal.service.memory.ledger_writer import LedgerWriter
from internal.service.memory.salience_scorer import SalienceScorer
from internal.service.memory.write_time_conflict_resolver import WriteTimeConflictResolver

logger = logging.getLogger(__name__)


def _diary_summary(
    query: str,
    answer: str,
    captions: list[str] | None = None,
    transcripts: list[str] | None = None,
    video_descriptions: list[str] | None = None,
) -> str:
    """日记一行摘要：只记用户侧，但图片/语音属于用户发来的内容，必须保留。

    2026-11-28 实测：纯提问的带图轮次（「这张图里是什么」）走日记路径，
    summary 原为 ``用户问过：…`` → 图片描述丢失，用户换说法问就召不回图。
    语音同理：转写文本是用户说过的内容，必须留在摘要里。
    """
    summary = f"用户问过：{query[:120]}" if query else str(answer or "")[:120]
    caps = [str(c).strip() for c in (captions or []) if str(c).strip()]
    if caps:
        summary = f"{summary}\n[图片] {'；'.join(caps[:3])}"
    voices = [str(t).strip() for t in (transcripts or []) if str(t).strip()]
    if voices:
        summary = f"{summary}\n[语音] {'；'.join(voices[:3])}"
    return summary


@inject
@dataclass
class MemoryWriteService:
    """记忆写入编排服务。

    依赖注入:
        salience_scorer: 显著性评分器
        ledger_writer:   权威账本写入器
        embeddings_service: 文本向量化服务
        entity_extractor:   LLM 实体/关系抽取 + 摘要生成
        explicit_detector:  显式陈述检测器（三层决策第一层）
        conflict_resolver:  写时冲突解决器（三层决策第二层）
    """

    salience_scorer: SalienceScorer
    ledger_writer: LedgerWriter
    embeddings_service: EmbeddingsService
    entity_extractor: MemoryEntityExtractor
    explicit_detector: ExplicitStatementDetector
    conflict_resolver: WriteTimeConflictResolver

    @property
    def encoding_policy(self) -> EncodingPolicy:
        """编码闸门（懒构建）：复用注入的 SalienceScorer（含 Redis 限流客户端）。

        懒构建而不是 __post_init__：测试与历史调用会用 `__new__` 短路构造服务，
        仍在调用点保留单一权威对象，不引入第二套判断。
        """
        policy = getattr(self, "_encoding_policy_obj", None)
        if policy is None:
            policy = EncodingPolicy(self.salience_scorer)
            self._encoding_policy_obj = policy
        return policy

    @staticmethod
    def _decision_metadata(decision, detection) -> dict:
        """把编码决策附到写入结果，便于审计/前端排查。"""
        return {
            "write_path": decision.write_path.value,
            "salience_score": decision.salience_score,
            "salience_reasons": decision.salience_reasons,
            "importance": decision.importance,
            "retention": decision.retention,
            "explicit": decision.explicit,
            "reason": decision.reason,
            "detection": {
                "is_explicit": getattr(detection, "is_explicit", False),
                "category": getattr(getattr(detection, "category", None), "value", None),
                "confidence": getattr(detection, "confidence", 0.0),
                "fallback_used": getattr(detection, "fallback_used", False),
            },
        }

    # =========================================================
    # 对话后自动触发入口（A5 调用）
    # =========================================================

    def write_from_conversation(
        self,
        account,
        query: str,
        ai_response: str,
        conversation_id: str,
        *,
        allow_long_term: bool = True,
        source_kind: str = "user_message",
        fact_confidence: float = 0.9,
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        video_urls: list[str] | None = None,
        message_id: str = "",
    ) -> Optional[dict[str, Any]]:
        """从对话内容构建 MemoryEvent 并写入。

        Args:
            account: 用户账号对象（需有 ``id`` 属性）
            query: 用户提问
            ai_response: AI 回答
            conversation_id: 会话 ID

        Returns:
            写入结果摘要 dict；降级或失败时返回 None。
        """
        if not settings.memory_engine_enabled:
            logger.warning("记忆引擎已禁用（memory_engine_enabled=False），跳过写入")
            return None

        # Agent 本轮已主动策展记忆（memory_add）时，不再让系统路径重复写一条
        # 同轮 episode：否则用户删掉那条偏好后，系统 episode 仍会召回（2026-11-03）。
        try:
            from internal.context import current_app

            redis_client = current_app.extensions.get("redis")
            curated_key = f"memory:agent_curated:{conversation_id}"
            if str(message_id or "").strip():
                curated_key = f"{curated_key}:{str(message_id).strip()}"
            if redis_client is not None and redis_client.get(curated_key):
                redis_client.delete(curated_key)
                # 跳过是**可观测事实**（不是异常）：它意味着这一轮的文字不进长期记忆，
                # 用户可能因此「说了却没记住」。记进 write_stats，供 /memory/health
                # 统计「跳过率」——该比值异常升高说明 Agent 过度主动策展。
                # 注意：此处**没有** `event` 变量（它在本方法末尾才构造）。
                # 首版误用了 `event.metadata` → NameError 被外层 except 吞掉
                # → 整个跳过逻辑失效、恒返回 None（测试 test_agent_curated_skip 抓到）。
                try:
                    from internal.service.memory import write_stats

                    write_stats.record_event(
                        "skip",
                        outcome="agent_curated",
                        query=str(query or ""),
                        conversation_id=str(conversation_id or ""),
                    )
                except Exception:
                    pass
                logger.warning(
                    "本轮已由 Agent 主动策展记忆，跳过系统记忆写入 conv=%s query=%s",
                    conversation_id,
                    str(query or "")[:20],
                )
                return {"status": "skipped", "reason": "agent_curated"}
        except Exception:
            logger.debug("检查 Agent 策展标记失败（继续系统写入）", exc_info=True)

        # 定时任务会话（invoke_from=schedule）的执行消息不是用户主动对话：
        # 任务指令/执行结果由定时任务系统管理，写进长期记忆会变成
        # 「现在是定时任务的执行时刻…」这类自然问句永远召不回的噪声
        # （2026-11-07 实测：库中 85 条任务配置/执行类记忆，占完全召不回样本的一半）。
        try:
            from internal.model import Conversation

            conv = (
                self.db.session.query(Conversation)
                .filter(Conversation.id == conversation_id)
                .first()
            )
            if conv is not None and str(getattr(conv, "invoke_from", "") or "") == "schedule":
                logger.info(
                    "定时任务会话不写长期记忆 conv=%s", conversation_id
                )
                return {"status": "skipped", "reason": "schedule_session"}
        except Exception:
            logger.debug("检查会话来源失败（继续系统写入）", exc_info=True)

        if not query or not ai_response:
            return None

        # 幂等：同一助手消息只写一条记忆。Celery acks_late 在「已写未 ack」时
        # 重投会重复写入（2026-11-28 审计）；message_id 是跨重试稳定的键。
        if message_id:
            try:
                from sqlalchemy import text as _text

                from internal.extension.database_extension import db as _db

                duplicate = _db.session.execute(
                    _text(
                        "SELECT 1 FROM user_memory WHERE owner_account_id = :account "
                        "AND status = 'active' AND metadata->>'message_id' = :message "
                        "LIMIT 1"
                    ),
                    {"account": str(account.id), "message": str(message_id)},
                ).first()
                if duplicate is not None:
                    logger.info(
                        "记忆已写入（message_id 幂等命中），跳过重复写入：%s", message_id
                    )
                    return {"status": "skipped", "reason": "duplicate_message"}
            except Exception:
                logger.debug("记忆幂等查重失败（继续写入）", exc_info=True)

        # 多模态记忆：媒体资产（原文保真）与记忆正文（摘要）分离。
        from internal.service.memory.media_caption_service import (
            AUDIO_SUMMARY_PROMPT,
            MediaCaptionService,
        )

        media = MediaCaptionService()
        media_assets: list[dict] = []
        captions: list[str] = []
        if image_urls:
            try:
                # 等长占位：失败图片返回空串，避免 zip 把后续描述错挂到前一张 URL
                details = media.captions(image_urls, keep_placeholders=True)
                for url, detail in zip(image_urls, details):
                    if not detail:
                        continue
                    media_assets.append(
                        {
                            "id": str(uuid4()),
                            "kind": "image",
                            "url": str(url),
                            "detail_text": detail,
                            "summary": detail[:200],
                        }
                    )
                    captions.append(detail[:800])
            except Exception:
                logger.warning("图片描述生成失败（按纯文本写入记忆）", exc_info=True)
        transcripts: list[str] = []
        if audio_urls:
            try:
                for item in media.transcribe_with_segments(audio_urls):
                    summary = (
                        media.summarize_with_llm(item["transcript"], AUDIO_SUMMARY_PROMPT)
                        or item["transcript"][:300]
                    )
                    media_assets.append(
                        {
                            "id": str(uuid4()),
                            "kind": "audio",
                            "url": item["url"],
                            "duration": item["duration"],
                            "transcript": item["transcript"],
                            "timeline": item["segments"],
                            "summary": summary,
                        }
                    )
                    transcripts.append(summary)
            except Exception:
                logger.warning("语音转写失败（按纯文本写入记忆）", exc_info=True)
        videos: list[str] = []
        if video_urls:
            try:
                for item in media.describe_videos_detailed(video_urls):
                    media_assets.append(
                        {
                            "id": str(uuid4()),
                            "kind": "video",
                            "url": item["url"],
                            "duration": item["duration"],
                            "summary": item["summary"],
                            "transcript": item["transcript"],
                            "timeline": item["timeline"],
                            "detail_text": item.get("detail_text") or "",
                        }
                    )
                    videos.append(item["summary"])
            except Exception:
                logger.warning("视频描述生成失败（按纯文本写入记忆）", exc_info=True)
        content = MediaCaptionService.build_content(
            query, ai_response, captions, len(image_urls or []), transcripts, videos
        )
        event_source = {
            "system_observation": EventSource.SYSTEM_OBSERVATION,
            "agent_action": EventSource.AGENT_ACTION,
            "external_feed": EventSource.EXTERNAL_FEED,
        }.get(str(source_kind or ""), EventSource.USER_MESSAGE)
        event = MemoryEvent(
            event_id=uuid4(),
            timestamp=datetime.now(UTC),
            source=event_source,
            content=content,
            context_messages=[],
            metadata={
                "query": query,
                "answer": ai_response,
                "conversation_id": conversation_id,
                # 来源 / 置信 / 多模态：随事件落图节点与 PG 投影 metadata
                "source_kind": str(source_kind or "user_message"),
                "fact_confidence": float(fact_confidence),
                "image_urls": list(image_urls or []),
                "image_captions": list(captions),
                "audio_urls": list(audio_urls or []),
                "audio_transcripts": list(transcripts),
                "video_urls": list(video_urls or []),
                "video_descriptions": list(videos),
                "media_asset_ids": [asset["id"] for asset in media_assets],
                "message_id": str(message_id or ""),
                "valid_from": datetime.now(UTC).isoformat(),
            },
            session_id=str(conversation_id),
            user_id=str(account.id),
        )

        result = self.write_from_event(event, allow_long_term=allow_long_term)
        # 媒体资产单独落库（原文保真层）：记忆正文只有摘要，细节按需读取。
        # 只在记忆真的落了投影时保存：拒绝/跳过/图写入失败时存资产会产生
        # 「没记住但还能被 media_memory_read 读出来」的孤儿（2026-11-28 审计）。
        if media_assets:
            projection_id = ""
            if isinstance(result, dict):
                projection_id = str(
                    result.get("vector_id") or result.get("projection_id") or ""
                )
            if not projection_id:
                logger.info(
                    "记忆未落投影（status=%s），跳过媒体资产落库",
                    (result or {}).get("status") if isinstance(result, dict) else "",
                )
            else:
                try:
                    from app.http.module import injector
                    from internal.service.memory.media_memory_service import (
                        MediaMemoryService,
                    )

                    injector.get(MediaMemoryService).save_assets(
                        owner_key=MemoryOwnerKey.for_user(account.id),
                        memory_id=projection_id,
                        assets=media_assets,
                    )
                except Exception:
                    logger.warning("媒体资产落库失败（记忆摘要仍已写入）", exc_info=True)
        return result

    def write_admin_conversation(
        self,
        *,
        admin_user_id,
        agent_id=None,
        query: str,
        ai_response: str,
        conversation_id: str,
    ) -> Optional[dict[str, Any]]:
        """admin / Agent 对话后写入记忆（主体为 admin，非 account）。

        ADMIN-P3c-2：与 ``write_from_conversation`` 同策，仅主体键不同——
        admin 没有 account（``admin_user.account_id`` 恒 NULL），不能走
        ``for_user``，必须构造 ``MemoryOwnerKey.for_admin(...)``。
        """
        if not settings.memory_engine_enabled:
            logger.warning("记忆引擎已禁用（memory_engine_enabled=False），跳过写入")
            return None

        if not query or not ai_response:
            return None

        owner_key = MemoryOwnerKey.for_admin(admin_user_id, agent_id=agent_id)
        event = MemoryEvent(
            event_id=uuid4(),
            timestamp=datetime.now(UTC),
            source=EventSource.SYSTEM_OBSERVATION,
            content=f"Admin: {query}\nAgent: {ai_response}",
            context_messages=[],
            metadata={"query": query, "conversation_id": conversation_id},
            session_id=str(conversation_id),
            user_id=owner_key.to_key(),
        )

        return self.write_from_event(event, owner_key=owner_key)

    # =========================================================
    # 核心写入编排（A4 / A5 共用）
    # =========================================================

    @staticmethod
    def _redact_event(event: MemoryEvent) -> MemoryEvent:
        """写入前脱敏：邮箱/密码/手机号/API Key 不得进入记忆与日记。

        界面气泡已脱敏，但记忆/标题是持久化路径；这里作为单一入口兜底，
        覆盖 content、metadata 与 context_messages。
        """
        try:
            from internal.core.agent.failure_policy import strip_system_failure_text
            from internal.security.text_redaction import (
                redact_payload,
                redact_sensitive_text,
            )

            metadata = redact_payload(dict(event.metadata or {}))
            if isinstance(metadata, dict) and metadata.get("answer"):
                metadata["answer"] = strip_system_failure_text(
                    str(metadata.get("answer") or "")
                )
            return event.model_copy(
                update={
                    # 失败/交接段落只代表执行状态，不是用户经历：长期记忆与日记
                    # 都不应把它当事实（2026-11-02 意图卡「未选择设备」污染）。
                    "content": strip_system_failure_text(
                        redact_sensitive_text(event.content)
                    ),
                    "metadata": metadata,
                    "context_messages": [
                        redact_sensitive_text(item)
                        for item in (event.context_messages or [])
                    ],
                }
            )
        except Exception:
            return event

    @staticmethod
    def _normalize_relative_times(event: MemoryEvent) -> MemoryEvent:
        """把 content 与 metadata 里的相对时间表述归一化为绝对日期（写入时一次完成）。

        覆盖对话正文（User/Assistant）与 metadata 的 query/answer：日记 summary
        从 metadata.query 生成，若只改 content 会漏掉日记路径。
        任何异常都保留原文——归一化是增强项，绝不阻断写入。
        """
        try:
            from internal.lib.relative_time import normalize_relative_time

            metadata = dict(event.metadata or {})
            for key in ("query", "answer"):
                value = metadata.get(key)
                if value:
                    metadata[key] = normalize_relative_time(str(value))
            return event.model_copy(
                update={
                    "content": normalize_relative_time(event.content or ""),
                    "metadata": metadata,
                }
            )
        except Exception:
            logger.warning("相对时间归一化失败，保留原文", exc_info=True)
            return event

    def write_from_event(
        self,
        event: MemoryEvent,
        owner_key: Optional[MemoryOwnerKey] = None,
        *,
        allow_long_term: bool = True,
    ) -> Optional[dict[str, Any]]:
        """对事件执行三层决策并按写入路径写入 Neo4j + pgvector。

        三层决策架构:
            1. ExplicitStatementDetector.detect() → ExplicitDetectionResult
            2. WriteTimeConflictResolver.resolve() → 写时冲突解决
            3. SalienceScorer.score(explicitness) → 六因子评分（快路径跳过）

        Args:
            event: 已构建的记忆事件。
            owner_key: 可选主体键（ADMIN-P3c-2）。为空时按历史语义由
                ``event.user_id`` 解析为**用户**主体（既有路径零变化）；
                admin / Agent 主体须显式传入 ``MemoryOwnerKey.for_admin(...)``。

        Returns:
            写入结果 dict，含 ``status`` / ``memory_id`` / ``created_at`` / ``score``；
            降级或失败时返回 None。
        """
        if not settings.memory_engine_enabled:
            logger.warning("记忆引擎已禁用，跳过写入")
            return None

        # 持久化前脱敏（邮箱/密码/手机号/API Key）：记忆与日记绝不能落原文
        event = self._redact_event(event)
        # 相对时间归一化（2026-11-24 I-001）：写入时把「后天上午十点」替换为
        # 「2026-11-26（后天）10:00」。否则记忆只有相对词、没有绝对锚点，
        # 召回时模型自己换算会错（实测把已过去说成明天）。
        event = self._normalize_relative_times(event)

        try:
            # ===== 零成本预筛：寒暄/极短轮次直接不写（省掉后面 4 次 LLM 评分） =====
            if self._is_trivial_turn(event):
                return {
                    "status": "skipped",
                    "reason": "trivial_turn",
                    "memory_id": None,
                    "created_at": datetime.now(UTC).isoformat(),
                }

            # ===== 第一层：显式陈述检测（正则预筛 + 条件 LLM） =====
            # 后台事件（定时任务/运维）只记日记，不需要跑检测/评分。
            detection = (
                self.explicit_detector.detect(event) if allow_long_term else None
            )
            # ===== 编码闸门（唯一权威）：显式/非显式统一决策 =====
            decision = self.encoding_policy.assess(
                event, detection, allow_long_term=allow_long_term
            )
            logger.info(
                "编码决策: user=%s explicit=%s path=%s score=%.2f importance=%s reason=%s",
                event.user_id,
                decision.explicit,
                decision.write_path.value,
                decision.salience_score or 0.0,
                decision.importance,
                decision.reason,
            )

            # 日记/拒绝：原始流水仍保留（除非明确无信息量）
            if decision.write_path in (WritePath.DIARY, WritePath.REJECT):
                if decision.write_path == WritePath.REJECT:
                    return {
                        "status": "rejected",
                        "memory_id": None,
                        "created_at": datetime.now(UTC).isoformat(),
                        "score": decision.salience_score,
                        "encoding": self._decision_metadata(decision, detection),
                    }
                result = self._write_diary(
                    event,
                    owner_key=owner_key,
                    salience_score=decision.salience_score,
                )
                if result is not None:
                    result.setdefault("status", "diary")
                    result.setdefault("created_at", datetime.now(UTC).isoformat())
                    result["score"] = decision.salience_score or 0.0
                    result["encoding"] = self._decision_metadata(decision, detection)
                    try:
                        from internal.service.memory import write_stats

                        write_stats.record_event(
                            "execute",
                            outcome="diary",
                            query=str((event.metadata or {}).get("query") or ""),
                            conversation_id=str(event.session_id or ""),
                            detail=f"{decision.reason}:{(decision.salience_score or 0):.2f}",
                        )
                    except Exception:
                        pass
                self._invalidate_digest_cache(owner_key, event)
                return result

            # ===== 长期记忆：写时冲突解决 =====
            conflict_result = self.conflict_resolver.resolve(event, detection)
            if conflict_result.conflict_detected:
                logger.info(
                    "写时冲突解决: type=%s resolved=%d superseded=%s",
                    conflict_result.conflict_type,
                    conflict_result.resolved_count,
                    conflict_result.superseded_ids,
                )

            # 种子提示注册（显式 capability 类陈述 → SkillEmergence 种子）
            if (
                detection.is_explicit
                and detection.category == ExplicitCategory.CAPABILITY
                and detection.subject
            ):
                self._register_capability_seed_hint(event, detection)

            salience_source = "explicit" if decision.explicit else "event"
            if decision.write_path == WritePath.FULL:
                result = self._write_full(
                    event,
                    detection,
                    owner_key=owner_key,
                    salience_score=decision.salience_score,
                    importance=decision.importance,
                    retention=decision.retention,
                    salience_source=salience_source,
                )
            else:  # SUMMARY（非显式只有 FULL 会走到这里）
                result = self._write_summary(
                    event,
                    owner_key=owner_key,
                    salience_score=decision.salience_score,
                    importance=decision.importance,
                    retention=decision.retention,
                    salience_source=salience_source,
                )

            if result is None:
                return None

            result.setdefault("status", decision.write_path.value)
            result.setdefault("created_at", datetime.now(UTC).isoformat())
            result["score"] = (
                decision.salience_score if decision.salience_score is not None else 1.0
            )
            result["encoding"] = self._decision_metadata(decision, detection)
            try:
                from internal.service.memory import write_stats

                write_stats.record_event(
                    "execute",
                    outcome="written",
                    query=str((event.metadata or {}).get("query") or ""),
                    conversation_id=str(event.session_id or ""),
                    detail=str(getattr(result, "get", lambda *_: "")("status") or "full"),
                )
            except Exception:
                pass
            result["conflict_resolution"] = {
                "conflict_detected": conflict_result.conflict_detected,
                "conflict_type": conflict_result.conflict_type,
                "resolved_count": conflict_result.resolved_count,
                "superseded_ids": conflict_result.superseded_ids,
            }
            # 写入成功后失效该主体的 Digest 缓存（变更驱动重建）。
            # 缺失这一步的实测后果：缓存里仍是写入前的旧摘要（TTL 最长 24h），
            # 用户紧接着问"我喜欢吃什么"会拿到"暂无"或旧值，表现为"刚说的话它不记得"。
            self._invalidate_digest_cache(owner_key, event)
            return result

        except Exception:
            logger.warning(
                "记忆写入失败，不影响主流程: user=%s",
                event.user_id,
                exc_info=True,
            )
            return None

    @staticmethod
    def _invalidate_digest_cache(owner_key, event: MemoryEvent) -> None:
        """写入成功后失效 Digest 缓存（失败不阻断写入）。

        主体键口径与读路径一致：显式传入的 ``owner_key`` 优先，否则按历史语义
        取 ``event.user_id``（用户主体为裸 UUID，见 ``MemoryOwnerKey``）。
        """
        try:
            from app.http.app import injector
            from internal.service.memory.digest_manager import DigestManager

            subject_key = owner_key.to_key() if owner_key is not None else str(event.user_id)
            injector.get(DigestManager).invalidate(subject_key)
        except Exception:
            logger.warning("写入后失效 Digest 缓存失败（不阻断写入）", exc_info=True)

    # =========================================================
    # 零成本门控与日记路径（2026-10-19 双维度重构）
    # =========================================================

    @staticmethod
    def _is_trivial_turn(event: MemoryEvent) -> bool:
        """寒暄/极短轮次：不写任何记忆，也不触发 4 次 LLM 评分。

        只拦「明确无信息量」的形态（问候、致谢、确认），宁漏不误杀：
        - 用户提问整句命中寒暄词表；且
        - 内容总长 < 60 字符（含回答）。
        """
        import re

        query = str((event.metadata or {}).get("query") or "").strip()
        if not query:
            return False
        trivial = re.compile(
            r"^(你好|您好|hi|hello|嗨|哈喽|早上好|中午好|晚上好|在吗|谢谢|多谢|好的|收到|明白|嗯+|ok)[!！。.,，\s]*$",
            re.IGNORECASE,
        )
        return bool(trivial.match(query)) and len(event.content or "") < 60

    def _write_diary(
        self,
        event: MemoryEvent,
        owner_key: Optional[MemoryOwnerKey] = None,
        salience_score: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """日记：记录「今天用户干了什么」，**不参与长期召回**。

        不进 LLM（摘要用确定性截断）、不抽实体、不生成向量——成本几乎为零；
        图节点独立标签 ``Diary``，常规记忆视图（Episode）搜不到它。
        """
        query = str((event.metadata or {}).get("query") or "").strip()
        answer = str((event.metadata or {}).get("answer") or "").strip()
        if not query or not answer:
            # 兼容未写 metadata.query/answer 的调用方：从 content 的对话结构里取
            raw = event.content or ""
            for user_marker, assistant_marker in (
                ("User:", "Assistant:"),
                ("用户：", "助手："),
            ):
                if assistant_marker not in raw:
                    continue
                head, tail = raw.split(assistant_marker, 1)
                if not answer:
                    answer = tail.strip()
                if not query:
                    query = head.replace(user_marker, "", 1).strip()
                break
            if not query:
                query = raw[:100].strip()
        # 系统失败/交接段落不是用户经历：日记只记用户目标与真实产出，
        # 否则「未选择设备」这类执行状态会被当成用户做过的事（2026-11-02 实测
        # 首页意图卡因此显示「因未选择设备中断」）。
        from internal.core.agent.failure_policy import strip_system_failure_text

        answer = strip_system_failure_text(answer)
        # 2026-11-15（NILL 实测缺陷）：日记此前写成「用户：query；助手：answer」。
        # 而日记会经 `_append_diary_recall` 参与召回、原样进 system prompt ——
        # 模型于是复述成「我记得你之前提到过：用户：…；助手：…」，人机感极强；
        # 更荒谬的是**助手回答是生成结果、不属于用户事实**（问「现在几点」，
        # 助手答「18:11」，这条流水被召回后模型就说「我记得你提过 18:11」）。
        # 日记只记**用户侧**（他说了什么/要什么）；助手结论若值得长期记住，
        # 由 EncodingPolicy 判成 FULL/SUMMARY 走长期记忆，不靠日记兜底。
        summary = _diary_summary(
            query,
            answer,
            (event.metadata or {}).get("image_captions"),
            (event.metadata or {}).get("audio_transcripts"),
            (event.metadata or {}).get("video_descriptions"),
        )
        try:
            embedding = self._embed_text(summary)
            result = self.ledger_writer.write_diary_path(
                event=event,
                content=summary,
                owner_key=owner_key,
                salience_score=salience_score,
                embedding=embedding or None,
            )
        except Exception:
            logger.warning("日记写入失败（不阻断主流程）", exc_info=True)
            return None
        # 日记也挂锚点（2026-11-10）：此前只有 FULL/SUMMARY 挂，而日常大多数轮次
        # 被 EncodingPolicy 短路进日记 → 用户当天说的事第二天换说法问就召不回
        # （实测三条口语 probe 全 miss）。用 summary 而不是 event.content：
        # summary 已 strip 系统失败段落并截断，更适合生成「用户可能怎么问」。
        self._attach_anchors(result, event, owner_key, text=summary)
        return result

    # =========================================================
    # 三条写入路径
    # =========================================================

    def _write_full(
        self,
        event: MemoryEvent,
        explicit_detection: Optional[ExplicitDetectionResult] = None,
        owner_key: Optional[MemoryOwnerKey] = None,
        salience_score: Optional[float] = None,
        importance: str = "normal",
        retention: str = "normal",
        salience_source: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """FULL 路径：**要点** + 原文留档 + 全量实体/关系 + 写入。

        2026-10-20 用户要求：「用户明确说了就记住内容核心点，不一定是全文，提炼要点即可」。
        因此 FULL 与 SUMMARY 一样，**召回读取的是提炼后的要点**；区别只在 FULL 额外
        保留原文（`raw_content` 属性）供审计/追溯，且实体/关系不截断。

        Args:
            event: 记忆事件
            explicit_detection: 显式陈述检测结果（可选），传递给 LedgerWriter
                用于实体种子注入与 explicit_* 属性写入
            owner_key: 可选主体键（ADMIN-P3c-2），透传给 LedgerWriter
            salience_score: 杏仁核显著性总分（0-1）；写入节点/投影供召回加权
        """
        # 1-3. 三路并行：摘要 / 实体关系 / 检索锚点（三者都只依赖原文）
        # 阶段剖析实测（2026-11-12，16 并发）：summary 8.8s + entities 26.4s +
        # anchor 48.2s，串行占单条 85s 的 88%；并行后单条 ≈ 最慢一路。
        summary, entities, relations, anchors = self._parallel_extract(event.content)
        if not summary:
            summary = self._points_fallback(event)

        # 4. 向量基于**要点**（依赖 summary，不能并行）
        # 召回质量取决于嵌入内容，嵌入全文会把无关细节带进相似度
        embedding = self._embed_text(summary)
        if not embedding:
            logger.warning("FULL 路径：向量生成失败，降级为空向量")
            embedding = []

        # 5. 写入：节点/投影内容 = 要点，原文进 raw_content 留档
        result = self.ledger_writer.write_full_path(
            event=event,
            entities=entities,
            relations=relations,
            embedding=embedding,
            explicit_detection=explicit_detection,
            owner_key=owner_key,
            summary=summary,
            salience_score=salience_score,
            importance=importance,
            retention=retention,
            salience_source=salience_source,
        )
        self._attach_anchors(result, event, owner_key, anchors=anchors)
        self._upgrade_to_profile_type(result, event, explicit_detection, owner_key)
        return result

    # ------------------------------------------------------------------
    # 并行抽取编排（单一权威：FULL/SUMMARY 都走这里，不各写一套）
    # ------------------------------------------------------------------
    # 单条记忆内三次 LLM 调用**互不依赖**（都只读原文），必须并行。串行时它们
    # 占单条写入 88% 的耗时（见 `scripts/memory_eval/profile_write_stages.py`）。
    _EXTRACT_WORKERS = 3

    def _parallel_extract(
        self, content: str, max_entities: Optional[int] = None
    ) -> tuple[str, list[dict], list[dict], dict]:
        """并行生成摘要 / 实体关系 / 检索锚点。

        每个子任务都包 ``run_in_app_context``：三者内部都要查 prompt 库（DB），
        若共享调用方的 scoped session，SQLAlchemy Session 非线程安全会让并发
        退化成串行（甚至破坏正在写的事务）。该包装器同时保证线程退出归还 session。

        Returns:
            ``(summary, entities, relations, anchors)``；任一路失败只让该路
            退化为空值，绝不影响其余两路与写入主流程。
        """
        from concurrent.futures import ThreadPoolExecutor

        from internal.config.memory_settings import settings as memory_settings
        from internal.lib.runtime_context import run_in_app_context
        from internal.service.memory.memory_anchor_service import MemoryAnchorService

        empty_anchors = {"aliases": [], "memory_point": "", "questions": []}
        anchor_service = MemoryAnchorService()
        # 锚点总开关关闭时不提交该路（`AnchorConfig.enabled`）：既省一个线程，
        # 也让测试可以全局关掉锚点 LLM（conftest `_disable_memory_anchors`），
        # 避免任何走 _write_full 的用例去打真实模型。
        anchor_cfg = getattr(memory_settings, "anchor", None)
        anchor_enabled = bool(getattr(anchor_cfg, "enabled", False))

        def _safe(fut, default):
            try:
                return fut.result()
            except Exception:
                logger.warning("记忆抽取子任务失败（该路退化为空，不影响写入）", exc_info=True)
                return default

        # ⚠️ 每个 submit 都必须新建 wrapper（run_in_app_context 在包装时快照
        # contextvars，且同一个 Context 不能被并发进入）。
        with ThreadPoolExecutor(
            max_workers=self._EXTRACT_WORKERS if anchor_enabled else 2,
            thread_name_prefix="mem-extract",
        ) as pool:
            f_summary = pool.submit(
                run_in_app_context(self.entity_extractor.generate_summary), content
            )
            f_entities = pool.submit(
                run_in_app_context(self.entity_extractor.extract_entities_and_relations),
                content,
                max_entities,
            )
            f_anchors = (
                pool.submit(run_in_app_context(anchor_service.extract), content)
                if anchor_enabled
                else None
            )

            summary = _safe(f_summary, "") or ""
            pair = _safe(f_entities, ())
            anchors = _safe(f_anchors, empty_anchors) if f_anchors else dict(empty_anchors)

        if isinstance(pair, tuple) and len(pair) == 2:
            entities, relations = pair[0] or [], pair[1] or []
        else:
            entities, relations = [], []
        if not isinstance(anchors, dict):
            anchors = dict(empty_anchors)
        else:
            anchors = {**empty_anchors, **(anchors or {})}
        return summary, list(entities), list(relations), anchors

    # 会被升级为画像 memory_type 的分类。
    #
    # **与 `encoding_policy._PROFILE_EXPLICIT_CATEGORIES` 必须同源**——后者决定
    # 「哪些类型值得走 FULL」，这里决定「哪些类型会被升级」。分裂会导致
    # 「升级了但没数据」或「有数据但没升级」。守卫见
    # `test_memory_encoding_policy.py::test_profile_categories_matches_write_service`。
    #
    # 2026-12-01 补 health/relationship/constraint：这三类同样是「关于这个人」的
    # 稳定事实，且比偏好更关键（记错健康/约束会直接造成伤害或事故）。
    _PROFILE_TYPES = frozenset(
        {
            "preference", "habit", "identity", "goal", "aversion", "capability",
            "health", "relationship", "constraint",
        }
    )

    def _upgrade_to_profile_type(
        self, result, event, explicit_detection, owner_key
    ) -> None:
        """显式画像陈述：把这条记忆的 ``memory_type`` 直接**升级**为画像类型。

        为什么（2026-11-09 实测）：对话写入路径只产 ``episode`` + ``diary``，画像类型
        只能由 Agent ``memory_add`` 产生——纯对话用户的 profile 视图永远是空的，而
        90% 的查询被判成 factual（视图=profile+knowledge），只能靠 episode 补召兜底。

        为什么是「改类型」而不是「再写一条画像记忆」：后者会给同一件事造出
        两个 Episode / 两行投影，形成两套并行表示（用户明确禁止）。视图层本来就支持
        「Episode 标签 + 画像 memory_type」（``PREDEFINED_VIEWS['profile']
        .episode_memory_types``），改类型即可被 profile 视图与向量分支命中，
        且 ProfileGraphService 仍会据此派生 Trait/Preference。

        失败静默，不影响写入主流程。
        """
        try:
            category = str(
                getattr(getattr(explicit_detection, "category", None), "value", "") or ""
            )
            if category not in self._PROFILE_TYPES:
                return
            if not isinstance(result, dict):
                return
            node_id = str(result.get("memory_id") or "")
            if not node_id:
                return

            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.database_extension import db
            from internal.extension.neo4j_extension import neo4j_driver
            from sqlalchemy import text as sql

            key = owner_key or MemoryOwnerKey.for_user(str(event.user_id))
            owner = MemoryOwnerKey.parse(key.to_key())

            if neo4j_driver is not None:
                cond = owner.neo4j_filter_condition("e") if owner else "true"
                with neo4j_driver.session() as session:
                    session.run(
                        f"""MATCH (e:Episode)
                            WHERE (e.node_id = $nid OR e.id = $nid) AND {cond}
                            SET e.memory_type = $t""",
                        nid=node_id,
                        t=category,
                        **(owner.neo4j_props() if owner else {}),
                    ).consume()

            db.session.execute(
                sql(
                    """UPDATE user_memory
                       SET memory_type = :t
                       WHERE id::text = :nid OR embedding_node_id = :nid"""
                ),
                {"t": category, "nid": node_id},
            )
            db.session.commit()
        except Exception:
            logger.warning("画像类型升级失败（忽略）", exc_info=True)
            try:
                db.session.rollback()
            except Exception:
                pass

    def _attach_anchors(
        self, result, event, owner_key, text: str = "", anchors: Optional[dict] = None
    ) -> None:
        """写入成功后补「触发词 + 记忆点 + 问法」（失败静默，不影响主流程）。

        Args:
            text: 锚点生成用的文本；为空时用 ``event.content``（FULL/SUMMARY），
                日记传已 strip 系统失败段落的 summary（见 ``_write_diary``）。
            anchors: **已生成**的锚点（``_parallel_extract`` 的产出）。传入时
                跳过 LLM 生成直接写入——这是把三次 LLM 并行的关键，不能再生成一次；
                ``None`` 时走 ``attach``（extract + 写入）。
        """
        try:
            if not isinstance(result, dict):
                return
            # FULL/SUMMARY 的返回里 memory_id 是**图节点 id**，projection_id 才是
            # user_memory 行 id；两者都试（attach 侧按 id OR embedding_node_id 匹配）。
            memory_id = result.get("projection_id") or result.get("memory_id")
            if not memory_id:
                return
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.memory_anchor_service import MemoryAnchorService

            key = owner_key or MemoryOwnerKey.for_user(str(event.user_id))
            service = MemoryAnchorService()
            if anchors is None:
                service.attach(str(memory_id), key.to_key(), text or event.content)
            else:
                service.attach_precomputed(str(memory_id), key.to_key(), anchors)
        except Exception:
            logger.warning("记忆锚点挂载失败（忽略）", exc_info=True)

    def _write_summary(
        self,
        event: MemoryEvent,
        owner_key: Optional[MemoryOwnerKey] = None,
        salience_score: Optional[float] = None,
        importance: str = "normal",
        retention: str = "normal",
        salience_source: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """SUMMARY 路径：生成摘要 + embed 摘要 + 截断实体/关系(≤5) + 写入。"""
        # 1-3. 三路并行（与 FULL 同一编排，仅实体截断为 5）
        summary, entities, relations, anchors = self._parallel_extract(
            event.content, max_entities=5
        )
        if not summary:
            summary = self._points_fallback(event)

        # 4. 生成摘要向量（依赖 summary）
        embedding = self._embed_text(summary)
        if not embedding:
            logger.warning("SUMMARY 路径：向量生成失败，降级为空向量")
            embedding = []

        # 5. 写入
        result = self.ledger_writer.write_summary_path(
            event=event,
            summary=summary,
            entities=entities,
            relations=relations,
            embedding=embedding,
            owner_key=owner_key,
            salience_score=salience_score,
            importance=importance,
            retention=retention,
            salience_source=salience_source,
        )
        self._attach_anchors(result, event, owner_key, anchors=anchors)
        return result

    @staticmethod
    def _points_fallback(event: MemoryEvent) -> str:
        """摘要生成失败/为空时的确定性兜底：优先用户原话。

        对话事件的 content 是「User: … Assistant: …」，直接截断会把助手解释
        当作用户要点；metadata.query 才是"用户说了什么"。
        """
        query = str((event.metadata or {}).get("query") or "").strip()
        return (query or str(event.content or ""))[:200]

    def _embed_text(self, text: str) -> list[float]:
        """调用 EmbeddingsService 生成文本向量。

        失败时返回空列表（LedgerWriter 会跳过向量写入）。
        """
        if not text:
            return []
        try:
            return self.embeddings_service.embeddings.embed_query(text)
        except Exception:
            logger.warning("向量生成失败，返回空列表", exc_info=True)
            return []

    def _register_capability_seed_hint(
        self,
        event: MemoryEvent,
        detection: ExplicitDetectionResult,
    ) -> None:
        """显式 capability 类陈述 → SkillEmergence 种子提示（不创建 Skill 节点）。

        通过 current_app 获取 Neo4j 驱动与 Redis 客户端，懒构造 SkillEmergence
        实例并调用 register_seed_hint()。任一环节失败仅记 warning，不影响主流程。

        设计参考: docs/prd/memory-write-optimization-design.md §5.7
        """
        try:
            from internal.context import current_app

            from internal.service.memory.skill_emergence import SkillEmergence

            neo4j_driver = current_app.extensions.get("neo4j")
            redis_client = current_app.extensions.get("redis")
            if redis_client is None:
                logger.warning("种子提示注册跳过: Redis 不可用")
                return

            emergence = SkillEmergence(
                neo4j_driver=neo4j_driver,
                redis_client=redis_client,
            )
            polarity = detection.polarity.value if detection.polarity else "positive"
            emergence.register_seed_hint(
                owner_key=event.user_id,
                skill_name=detection.subject or "",
                polarity=polarity,
                source="explicit_statement",
            )
        except Exception:
            logger.warning(
                "种子提示注册失败，不影响主流程: user=%s subject=%s",
                event.user_id,
                detection.subject,
                exc_info=True,
            )
