"""记忆召回策略（单一权威）。

为什么需要这个模块
------------------
历史上「外部资讯召回错记忆」的修复散落在 retriever、AssistantAgentService、
前端叙述三处：先按查询词跳过、再按视图收窄、再在展示层隐藏。每加一种查询
类型就要改多处，正是「单点打补丁」的温床。

本模块把「一次查询该怎么召回」收敛为一个不可变的 ``MemoryRecallPlan``：
意图、允许视图、是否只走画像、主题词、相关性门槛、是否注入目标、是否允许
Digest 兜底。所有入口（对话召回、目标上下文、未来的 admin/应用调试）都只
消费同一份 plan，禁止再各自写一套 query 判断。

设计约束
--------
- 纯规则、无 IO、无 LLM 调用，可在毫秒级构建；异常时 fail-open 到默认路由。
- 外部资讯（新闻/天气/搜索）不是「无记忆」：只允许 profile 层，并保留
  「新闻要简洁三条 / 优先 AI / 深度解读」这类偏好；episode/diary/knowledge
  不进入，避免视频/周报等无关画像污染。
- 用户明确回忆过去（「你记得/上次/之前说」）时放开全视图，因为这时
  episode/diary 才是正确来源。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from internal.service.memory.policy_router import PolicyRouter

logger = logging.getLogger(__name__)

DEFAULT_MIN_SCORE = 0.35
DEFAULT_SCORE_RATIO = 0.95
EXTERNAL_SEMANTIC_FLOOR = 0.55

_EXTERNAL_INFO_MARKERS = (
    "新闻", "资讯", "头条", "日报", "要闻", "快讯", "热搜", "大事件", "大事",
    "天气", "股价", "汇率", "比分", "最新", "搜一下", "搜索一下", "查一下",
    "帮我查", "帮我搜",
)
_HISTORY_REFERENCE_MARKERS = (
    "你记得", "你还记得", "记得我", "我上次", "之前说", "我说过", "历史",
    "上次让", "上次查", "上次看", "我最近看", "我最近听", "我最近关注",
)
_TOPIC_STOPWORDS = frozenset({
    "帮我", "帮忙", "我查", "查一", "一下", "什么", "怎么", "怎样", "如何",
    "今天", "最近", "汇报", "三条", "搜索", "搜一", "可以", "告诉", "看看",
    "有什", "哪些", "多少", "一个", "能否", "给我", "请", "我的", "我要",
})
_CJK_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TERM_RE = re.compile(r"[a-z0-9_]{2,}")


@dataclass(frozen=True)
class MemoryRecallPlan:
    """一次查询的记忆召回计划（不可变；所有入口共用）。"""

    query: str
    intent: str
    views: tuple[str, ...]
    prefer_deep: bool
    profile_only: bool
    topic_terms: frozenset[str] = field(default_factory=frozenset)
    min_score: float = DEFAULT_MIN_SCORE
    score_ratio: float = DEFAULT_SCORE_RATIO
    include_goals: bool = True
    allow_digest_fallback: bool = True

    def matches_external_topic(self, content: str, score: float) -> bool:
        """外部资讯的画像候选是否与查询主题相关。

        - 非 profile-only：不额外过滤；
        - profile-only：必须命中主题词，或语义分达到高置信兜底；
        - 没有主题词（例如只说了「搜一下」）：宁可不用记忆。
        """
        if not self.profile_only:
            return True
        if not self.topic_terms:
            return False
        text = str(content or "").lower()
        return (
            any(term in text for term in self.topic_terms)
            or float(score or 0.0) >= EXTERNAL_SEMANTIC_FLOOR
        )


class MemoryRecallPolicy:
    """把 query 编译为 ``MemoryRecallPlan``（唯一决策入口）。"""

    @classmethod
    def build(cls, query: str, owner_key: str = "") -> MemoryRecallPlan:
        text = str(query or "").strip()
        if not text:
            return MemoryRecallPlan(
                query="",
                intent="unknown",
                views=(),
                prefer_deep=False,
                profile_only=False,
                include_goals=False,
                allow_digest_fallback=False,
            )

        try:
            router = PolicyRouter(llm_available=False)
            intent = router.classify_query(text)
            intent_value = str(getattr(intent.intent, "value", intent.intent))
            base_views = tuple(router.select_views(intent, owner_key))
            prefer_deep = bool(router.should_use_system2(intent))
        except Exception:
            logger.warning("MemoryRecallPolicy: 意图分类失败，退化为默认路由", exc_info=True)
            intent_value = "unknown"
            base_views = ()
            prefer_deep = False

        profile_only = cls._is_external_info_query(text)
        if profile_only:
            return MemoryRecallPlan(
                query=text,
                intent=intent_value,
                views=("profile",),
                prefer_deep=True,
                profile_only=True,
                topic_terms=frozenset(cls._query_topic_terms(text)),
                include_goals=False,
                allow_digest_fallback=False,
            )

        return MemoryRecallPlan(
            query=text,
            intent=intent_value,
            views=base_views,
            prefer_deep=prefer_deep,
            profile_only=False,
            include_goals=True,
            allow_digest_fallback=True,
        )

    @staticmethod
    def _is_external_info_query(text: str) -> bool:
        if not any(marker in text for marker in _EXTERNAL_INFO_MARKERS):
            return False
        # 明确回忆过去时，episode/diary 才是正确来源，不能只看画像。
        return not any(marker in text for marker in _HISTORY_REFERENCE_MARKERS)

    @staticmethod
    def _query_topic_terms(text: str) -> set[str]:
        lowered = text.lower()
        terms: set[str] = {
            token for token in _ASCII_TERM_RE.findall(lowered)
            if token not in _TOPIC_STOPWORDS
        }
        for block in _CJK_BLOCK_RE.findall(lowered):
            for index in range(len(block) - 1):
                term = block[index:index + 2]
                if term not in _TOPIC_STOPWORDS:
                    terms.add(term)
        return terms


__all__ = ["MemoryRecallPlan", "MemoryRecallPolicy"]
