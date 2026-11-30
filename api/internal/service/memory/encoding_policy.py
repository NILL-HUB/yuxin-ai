"""记忆编码策略（EncodingPolicy）——「什么值得记」的单一权威。

背景（2026-11-05 审计）：
- `SalienceScorer.route()` 本身支持「非显式高显著 → FULL」，但
  `MemoryWriteService` 在评分之前把所有非显式轮次短路进日记；
- 结果是「丢手机 / 中彩票」这类高情绪事件只要没被显式检测命中，就只活 30 天。

本模块把「是否进长期记忆 / 是否里程碑 / 存多少天」收敛成一个决策对象：

    EncodingDecision(write_path, salience_score, importance, retention, ...)

所有写入入口（用户对话 / admin / 未来事件源）只消费它，禁止在调用点再写
`if is_explicit` 或第二套阈值。

成本控制：
- 非显式轮次先跑**零成本规则预筛**；无信号直接进日记，不调用 LLM；
- 有信号才调用 `SalienceScorer`（4 个 LLM 因子并发），并按会话限流
  （`encoding.event_salience_max_per_session`），防止刷屏式开销。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional

from internal.config.memory_settings import settings
from internal.model.memory_models import (
    ExplicitCategory,
    MemoryEvent,
    WritePath,
)
from internal.service.memory.salience_scorer import SalienceScorer

logger = logging.getLogger(__name__)

# 任务配置类请求（「帮我设每天 9 点的提醒」「创建一个定时推送」）是**操作指令**，
# 不是用户画像/事实：它们由定时任务系统管理，写进长期记忆只会在召回时变成
# 「每天 9 点提醒喝水」这类自然问句永远命中不了的噪声（2026-11-07 实测：
# 943 条评估集里 16 条完全召不回的记忆，一半是任务配置）。
# 保守判定：祈使词 + 任务词同时出现才命中，避免误伤「我喜欢每天 9 点被提醒」。
_TASK_CONFIG_RE = re.compile(
    r"(帮我|请|设置|创建|添加|开启|关闭|设个|设一个|定个).{0,16}"
    r"(提醒|定时|推送|站内信|每天.{0,4}点|每周.{0,4}|每月.{0,4})"
)

# 带内部标识的执行指令（用户把工具入参原文发给系统）也不是用户画像：
# `entry_id` / UUID / `upload_file_id` 等只对本次执行有意义，写进长期记忆会变成
# 「视频生成：用文件中心视频素材（entry_id: …）」这类召回永远用不上的噪声
# （2026-11-14 实测：摘要里出现该条，来自一次口播视频指令）。
_INTERNAL_ID_RE = re.compile(
    r"(\bentry_id\b|\bupload_file_id\b|\bknowledge_base_id\b|\bconversation_id\b|"
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)",
    re.IGNORECASE,
)


# 零成本预筛：命中任一信号才值得花 LLM 评分。
# 注意只匹配**用户侧文本**（metadata.query），不匹配助手回答，避免把助手的
# 解释性长文误判为用户经历。
_SIGNAL_MARKERS: tuple[str, ...] = (
    # 损失 / 获得
    "丢了", "丢了手机", "丢手机", "被偷", "被盗", "被骗", "亏了", "亏损", "赔了",
    "中奖", "中彩票", "赚了", "涨了", "拿到", "拿下", "签了", "录取", "通过",
    # 身份 / 关系 / 健康 / 安全
    "离职", "被裁", "辞职", "入职", "升职", "加薪", "结婚", "离婚", "分手",
    "怀孕", "生了", "生病", "住院", "手术", "事故", "车祸", "报警", "去世",
    "我爸", "我妈", "我老婆", "我老公", "我儿子", "我女儿", "我朋友",
    # 强情绪 / 意外 / 第一次
    "崩溃", "害怕", "生气", "开心", "难过", "焦虑", "惊喜", "震惊", "后悔",
    "第一次", "终于", "竟然", "没想到", "太惨", "太好了",
    # 目标结果
    "完成了", "搞定了", "失败了", "放弃了", "决定了", "承诺",
)

_EXPLICIT_MILESTONE_CATEGORIES = {
    ExplicitCategory.IDENTITY.value,
    ExplicitCategory.AVERSION.value,
}

# 画像类显式陈述：必须落 FULL（进而由 `_upgrade_to_profile_type` 提升 memory_type）。
#
# **与 `MemoryWriteService._PROFILE_TYPES` 必须同源**——后者决定「哪些类型会被
# 升级为画像 memory_type」，这里决定「哪些类型值得走 FULL」。两处分裂会导致
# 「升级了但没数据」或「有数据但没升级」。守卫见
# `test_encoding_policy.py::test_profile_categories_matches_write_service`。
_PROFILE_EXPLICIT_CATEGORIES = frozenset(
    {
        ExplicitCategory.PREFERENCE.value,
        ExplicitCategory.HABIT.value,
        ExplicitCategory.IDENTITY.value,
        ExplicitCategory.GOAL.value,
        ExplicitCategory.AVERSION.value,
        ExplicitCategory.CAPABILITY.value,
        # 2026-12-01 新增三类：健康/关系/约束同样是「关于这个人」的稳定事实，
        # 必须落 FULL 才能进画像与被召回。
        ExplicitCategory.HEALTH.value,
        ExplicitCategory.RELATIONSHIP.value,
        ExplicitCategory.CONSTRAINT.value,
    }
)


@dataclass(frozen=True)
class EncodingDecision:
    """一次写入的完整编码决策（不可变）。"""

    write_path: WritePath
    salience_score: Optional[float]
    salience_reasons: str
    importance: str  # normal | milestone
    retention: str  # normal | permanent
    explicit: bool
    reason: str

    @property
    def is_milestone(self) -> bool:
        return self.importance == "milestone"


class EncodingPolicy:
    """编码闸门：显式/非显式统一决策。

    `SalienceScorer` 由调用方注入（复用其 Redis 客户端做会话限流）。
    """

    def __init__(self, salience_scorer: SalienceScorer) -> None:
        self._scorer = salience_scorer

    def assess(
        self,
        event: MemoryEvent,
        detection,
        *,
        allow_long_term: bool = True,
    ) -> EncodingDecision:
        """评估一次事件，返回唯一决策。"""
        if not allow_long_term:
            return EncodingDecision(
                write_path=WritePath.DIARY,
                salience_score=0.0,
                salience_reasons="background_event",
                importance="normal",
                retention="normal",
                explicit=bool(getattr(detection, "is_explicit", False)),
                reason="background_event_only_diary",
            )

        # 任务配置/带内部标识的执行指令只进日记：操作指令不是用户画像/事实，
        # 不该进长期记忆（「帮我设每天 9 点的提醒」「用 entry_id: … 生成口播」
        # 写进长期记忆后，自然问句永远召不回，还会污染摘要）。
        user_text = self._user_text(event)
        instruction_reason = ""
        if _TASK_CONFIG_RE.search(user_text):
            instruction_reason = "task_config_only_diary"
        elif _INTERNAL_ID_RE.search(user_text):
            instruction_reason = "execution_instruction_only_diary"
        if instruction_reason:
            return EncodingDecision(
                write_path=WritePath.DIARY,
                salience_score=0.0,
                salience_reasons=instruction_reason,
                importance="normal",
                retention="normal",
                explicit=bool(getattr(detection, "is_explicit", False)),
                reason=instruction_reason,
            )

        if getattr(detection, "is_explicit", False):
            return self._assess_explicit(event, detection)
        return self._assess_implicit(event, detection)

    # ------------------------------------------------------------------
    # 显式陈述：沿用既有阈值语义
    # ------------------------------------------------------------------

    def _assess_explicit(self, event: MemoryEvent, detection) -> EncodingDecision:
        cfg = settings.explicit_detection
        category = getattr(getattr(detection, "category", None), "value", None)
        # 画像类显式陈述（preference/habit/identity/goal/aversion/capability）
        # 不许被显著性打分降级为日记（2026-12-01 生产实测缺陷）。
        #
        # ## 缺陷链
        #
        # 原逻辑只在 `confidence >= fast_path_threshold (0.85)` 时给 FULL，
        # 否则交给 SalienceScorer 决定——而它按「情绪强度/结果影响」打分，
        # 「我很爱吃辣」「我姓李」这类陈述情感中性、结果无关，分数低 → DIARY。
        #
        # 后果：`_upgrade_to_profile_type` 只在 FULL 路径调用，画像类型永不落地。
        # 生产实测：`user_memory` 里 diary 525 条(96%)、preference 仅 4 条、
        # habit/goal 各 1 条 → profile 视图长期几乎为空 → 图扩散无原料可扩。
        #
        # ## 为什么在策略层修而不是在 diary 路径补调用
        #
        # 「显式画像陈述是否值得长期记忆」是编码决策，属本策略的唯一职责。
        # 在 `_write_diary` 里补 `_upgrade_to_profile_type` 属于在下游打补丁：
        # 既违背「日记不参与常规召回」的既定语义（见 policy_router），
        # 又会让任何新写入路径继续漏掉升级。收敛在策略层后，下游无需知晓。
        #
        # 语义边界：只提升**显式画像陈述**。非显式事件、任务指令、后台事件
        # 仍然照旧走 SalienceScorer / 直接 DIARY，不受影响。
        profile_explicit = bool(
            getattr(detection, "is_explicit", False)
            and category in _PROFILE_EXPLICIT_CATEGORIES
        )
        if detection.confidence >= cfg.fast_path_threshold:
            score = 1.0
            reasons = "explicit_fast_path"
            write_path = WritePath.FULL
        else:
            result = self._scorer.score(event, explicitness=0.8, explicit=True)
            score = float(result.total_score)
            reasons = result.reasoning
            write_path = (
                WritePath.FULL if profile_explicit else result.write_path
            )
            if profile_explicit and result.write_path != WritePath.FULL:
                reasons = f"{reasons}; profile_explicit_force_full"

        milestone = bool(
            category in _EXPLICIT_MILESTONE_CATEGORIES
            and score >= settings.encoding.explicit_milestone_threshold
        )
        return EncodingDecision(
            write_path=write_path,
            salience_score=score,
            salience_reasons=reasons,
            importance="milestone" if milestone else "normal",
            retention="permanent" if milestone else "normal",
            explicit=True,
            reason="explicit",
        )

    # ------------------------------------------------------------------
    # 非显式：规则预筛 → 仅候选调 LLM
    # ------------------------------------------------------------------

    def _assess_implicit(self, event: MemoryEvent, detection) -> EncodingDecision:
        cfg = settings.encoding
        text = self._user_text(event)
        if not cfg.event_salience_enabled:
            return self._implicit_decision(detection, "event_salience_disabled")
        if not self._has_signal(text):
            return self._implicit_decision(detection, "no_signal")
        if not self._consume_session_quota(event):
            return self._implicit_decision(detection, "session_quota_exceeded")

        result = self._scorer.score(event, explicitness=0.0, explicit=False)
        score = float(result.total_score)
        factors = result.factors
        strong_factor = (
            float(factors.emotion_intensity) >= cfg.milestone_factor_threshold
            or float(factors.outcome_impact) >= cfg.milestone_factor_threshold
        )
        milestone = bool(score >= cfg.milestone_salience_threshold and strong_factor)
        # 非显式：高显著因子（丢手机/中彩票）或综合分过 FULL 线 → 长期记忆；
        # 其余落日记（原始流水保留，摘要阶段按 salience 加权）。
        write_path = (
            WritePath.FULL
            if milestone or result.write_path == WritePath.FULL
            else WritePath.DIARY
        )
        return EncodingDecision(
            write_path=write_path,
            salience_score=score,
            salience_reasons=result.reasoning,
            importance="milestone" if milestone else "normal",
            retention="permanent" if milestone else "normal",
            explicit=False,
            reason="implicit_signal",
        )

    @staticmethod
    def _implicit_decision(detection, reason: str) -> EncodingDecision:
        return EncodingDecision(
            write_path=WritePath.DIARY,
            salience_score=0.0,
            salience_reasons=reason,
            importance="normal",
            retention="normal",
            explicit=False,
            reason=reason,
        )

    @staticmethod
    def _user_text(event: MemoryEvent) -> str:
        query = str((event.metadata or {}).get("query") or "").strip()
        return query or str(event.content or "")

    @staticmethod
    def _has_signal(text: str) -> bool:
        lowered = str(text or "").lower()
        return any(marker in lowered for marker in _SIGNAL_MARKERS)

    def _consume_session_quota(self, event: MemoryEvent) -> bool:
        """会话级 LLM 评分限流（Redis 不可用时 fail-open）。"""
        max_per_session = int(
            getattr(settings.encoding, "event_salience_max_per_session", 5) or 5
        )
        if max_per_session <= 0:
            return True
        redis_client = getattr(self._scorer, "redis_client", None)
        if redis_client is None:
            return True
        session = str(event.session_id or "global")
        key = f"memory:encoding_salience:{event.user_id}:{session}"
        try:
            count = int(redis_client.incr(key))
            if count == 1:
                redis_client.expire(key, 86400)
            return count <= max_per_session
        except Exception:
            logger.debug("EncodingPolicy 会话限流失败（fail-open）", exc_info=True)
            return True
