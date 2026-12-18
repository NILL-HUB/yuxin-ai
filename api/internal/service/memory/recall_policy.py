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

DEFAULT_MIN_SCORE = 0.20
# 相对门槛 0.95 → 0.80（2026-11-06）：0.95 只留「几乎同分」的 top1，
# 多相关画像（「文件名固定」+「不重建已有文件」）会被截掉。0.80 保留 top
# 附近的相关条目；更远的噪声仍由 min_score 与 top_k 挡住。
DEFAULT_SCORE_RATIO = 0.80
# 外部资讯的绝对门槛保持 0.35：记忆只是画像增强，宁可不用也不要注入无关画像。
EXTERNAL_MIN_SCORE = 0.35
# 对话召回总预算（从召回启动时刻算起，下游指挥/装配耗时自动抵扣）：
# - 开放式记忆追问：记忆就是答案，允许更长等待；
# - 外部资讯：记忆只是画像增强，短预算避免拖慢；
# - 普通任务：居中。
# 固定 2.5s 的历史问题：记忆变多、深检变慢后，每次都在预算内完不成 → 永远注入空。
# 2026-12-19 调整：memory_query_rewrite 改绑 deepseek-v4.1-flash（查询理解超时 12s），
# 同步放宽各档预算，否则外层等待会先于查询理解超时截断（普通 6→18s、开放式 10→20s、
# 外部 5→14s、深回忆 20→30s）；实际完成即返回，不增加正常路径延迟。
MEMORY_CENTRIC_RECALL_BUDGET_SECONDS = 20.0
GENERAL_RECALL_BUDGET_SECONDS = 18.0
EXTERNAL_RECALL_BUDGET_SECONDS = 14.0
# 「无预算深检」：用户**明确**要求回头翻记忆（"你是不是忘了""再仔细想想"）时，
# 允许一次全域检索（hot+warm+cold），并把命中的冷层记忆抽回 hot。
DEEP_RECALL_BUDGET_SECONDS = 30.0
# 外部资讯的「无字面命中」语义兜底。2026-10-27 真机复测：无关组合
# （「上海周末天气怎么样」× 新闻偏好）实测相似度 0.551，旧的 0.55 门槛会把
# 完全不相关的偏好放进来；因此与一般查询统一采用 0.65 高置信门槛。
# 字面主题命中（如「新闻」出现在偏好里）不受该门槛影响。
EXTERNAL_SEMANTIC_FLOOR = 0.65
# 非外部查询的「无字面命中」语义兜底：高于无关偏好的实测区间（0.44~0.58），
# 又低于真正同义表述的相似度，避免无关查询整批注入。
GENERAL_SEMANTIC_FLOOR = 0.65

_EXTERNAL_INFO_MARKERS = (
    "新闻", "资讯", "头条", "日报", "要闻", "快讯", "热搜", "大事件", "大事",
    "天气", "股价", "汇率", "比分", "最新", "搜一下", "搜索一下", "查一下",
    "帮我查", "帮我搜",
)
_HISTORY_REFERENCE_MARKERS = (
    "你记得", "你还记得", "记得我", "我上次", "之前说", "我说过", "历史",
    "上次让", "上次查", "上次看", "我最近看", "我最近听", "我最近关注",
)
# 自我指涉（问的是「关于我」）：这类查询即使主题词没直接出现在 Digest 里，
# 整份画像摘要仍然是合适答案。反之「量子纠缠退相干」这类外部事实问题没有
# 任何自我指涉，不得把同一份 Digest 当成命中（P1：System1 曾对所有查询恒返回摘要）。
# 注意**不包含裸「我」**：「我想了解量子纠缠」的「我」只是主语，并不代表问题
# 关于用户自己；否则任何第一人称提问都会绕过主题相关性。
_SELF_REFERENCE_MARKERS = (
    "我的", "自己", "你记得", "你还记得", "我记得", "记得我", "记得", "上次",
    "之前", "刚才", "刚刚", "前面说", "历史", "上周", "上个月", "昨天", "前天",
    "我最近", "我今天", "我这周", "我计划", "我打算", "我做", "我写", "我说过",
    "我喜欢", "我最", "我住", "我叫", "我有",
    "你好", "hello", "hi", "嗨", "在吗",
)
# 明确的「回忆/检索记忆」cue：这类查询是开放式自我追问，"整份画像/全部相关记忆"
# 就是答案，允许绕过主题相关性（见 matches_query_topic）。
# 与裸第一人称（「我最」「我写」）区分开：后者只是句子主语，仍需题材过滤。
_OPEN_ENDED_RECALL_MARKERS = (
    "你记得", "你还记得", "记得我", "我记得", "记住我", "我说过",
    "我上次", "上次", "之前说", "前面说", "刚才说", "刚刚说", "历史",
    "我最近看", "我最近听", "我最近关注",
    "关于我", "我的偏好", "我的画像", "我的资料", "我的目标", "我的习惯",
    "我是谁", "我叫什么", "我住哪",
)
# 冷层深回忆（2026-11-05）：明确指向远期记忆的 cue 视为 cold_priority，
# 即使 hot/warm 有结果也要查冷层；其余回忆类 query 只在首轮结果不足时兜底。
_COLD_PRIORITY_MARKERS = (
    "很久以前", "很久之前", "多年前", "小时候", "去年", "前年", "过去", "从前", "曾经",
)
_COLD_ALLOW_MARKERS = _COLD_PRIORITY_MARKERS + (
    "以前", "还记得", "记得", "上次", "当年", "早年",
)
# 「无预算深检」的显式指令（2026-11-14；2026-12-19 预算 20→30s）：用户**直接指出系统没记住**、
# 要求回头找。这类请求不能用 14–20s 的常规预算截断——截断就等于
# 「用户让你好好想，你只想了十几秒」。命中的冷层记忆会被抽回 hot（见 retriever）。
# 注意与 `_COLD_ALLOW_MARKERS` 的区别：那里是「提到了过去」，这里是
# **对遗忘的元指涉**（"你忘了""再想想"），强度更高。
_DEEP_RECALL_MARKERS = (
    # ⚠️ 词表必须**强指涉遗忘**。历史上「翻一下」「想一下」「我说过」这类通用
    # 动词会把普通提问误判成深回忆（实测 test_memory_cold_and_timeline 直接红：
    # tier_mode 被提到 all），所以只保留明确指向「你没记住/回头找」的表达。
    "你是不是忘了", "你忘了", "忘了吗", "忘了什么", "没记住", "记错了",
    "再想想", "仔细想想", "好好想想",
    "之前说过", "我提过", "翻翻以前", "找找以前",
)
# 任务型祈使句（「帮我写一个快速排序」）：句中的「我写」只是主语，不是
# 「关于我的记忆」——不得因此放行整份 Digest（P1 真机缺陷：无关任务查询
# 命中 "我写" 被判为自我指涉，System1 直接把整份摘要当召回结果返回）。
_TASK_REQUEST_MARKERS = (
    "帮我", "帮忙", "请帮", "给我写", "给我做", "写一个", "写个",
    "实现一个", "生成一个", "做一个",
)
_TOPIC_STOPWORDS = frozenset({
    "帮我", "帮忙", "我查", "查一", "一下", "什么", "怎么", "怎样", "如何",
    "今天", "最近", "汇报", "三条", "搜索", "搜一", "可以", "告诉", "看看",
    "有什", "哪些", "多少", "一个", "能否", "给我", "请", "我的", "我要",
})
_CJK_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TERM_RE = re.compile(r"[a-z0-9_]{2,}")
# 枚举/汇总型提问（「我有哪些偏好」「总结一下我的装修要求」「列出所有目标」）：
# 需要把同一主题的多条证据尽量齐全地注入，而不是只取 top-12 的局部片段。
_ENUMERATION_RECALL_RE = re.compile(
    r"(有哪些|哪些(?:偏好|要求|习惯|目标|喜好|特点|方面|记忆|事项|内容)|"
    r"所有(?:的)?(?:偏好|要求|习惯|目标|喜好)|列(?:出|一下|一下我的)|列举|"
    r"总结(?:一下)?|汇总|分别(?:有|是|是什么)|都有(?:什么|哪些)|全部|清单)"
)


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
    self_reference: bool = False
    # 开放式记忆追问（「你记得我什么」「我上次说的新闻」）：允许不做题材过滤，
    # 因为答案本来就是"关于我的所有相关记忆"。普通第一人称属性问句
    # （「我最喜欢喝什么」）仍要过主题相关性，否则同一批偏好会被整批注入。
    open_ended_recall: bool = False
    # 冷层深回忆（2026-11-05）：默认不召回 cold；显式回忆过去或首轮结果不足时，
    # 允许第二段 cold-only 检索。cold_priority=True 表示「很久以前/曾经」这类
    # 明确指向远期记忆的查询，即使首轮有结果也要查冷层。
    allow_cold: bool = False
    cold_priority: bool = False
    cold_min_results: int = 2
    cold_top_k: int = 3
    # 无预算深检（2026-11-14）：用户显式要求「回头翻记忆」时为 True。
    # 效果：不做预算截断、tier 扩到 cold、冷层召回量放大、命中冷层抽回 hot。
    deep_recall: bool = False
    # 枚举/汇总型提问（「我有哪些偏好」「总结装修要求」）：装配层放宽条数上限
    # （最多 32 条，仍受 max_chars 约束），避免「清单只列到一半」。
    enumeration_recall: bool = False

    def digest_allowed(self, digest_text: str) -> bool:
        """整份 Digest 是否可作为本次查询的命中（System 1 闸门）。

        只有 plan 允许兜底、且查询确实是「关于用户自己」或 Digest 命中查询主题
        时才放行；否则退到 System 2（主题/语义/图召回去找具体片段），避免
        「量子纠缠退相干」也返回同一份「偏好：每天早上喝温水」。
        """
        if not self.allow_digest_fallback:
            return False
        if not digest_text:
            return False
        if self.intent in ("greeting", "meta") or self.self_reference:
            return True
        # 查询没有可提取的主题词（如单字符/纯符号）时无法判断相关性，保持兜底。
        if not self.topic_terms:
            return True
        lowered = str(digest_text).lower()
        return any(term in lowered for term in self.topic_terms)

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

    def matches_query_topic(self, content: str, score: float) -> bool:
        """非外部资讯查询的「主题相关性」判定。

        - 寒暄/元问题、以及**开放式记忆追问**（``open_ended_recall``）不做主题
          限制——"你记得我什么"本来就应该拿到画像；
        - 其余查询（含「我最喜欢喝什么」这种第一人称属性问句）必须命中查询
          主题词，或语义分达到高置信兜底。否则向量召回会给任何查询都返回
          同一批「最相近」的偏好，表现为「量子纠缠退相干 → 每天早上喝温水」
          或「我最喜欢喝什么 → 顺带把新闻偏好也注入」。
        """
        if self.intent in ("greeting", "meta") or self.open_ended_recall or self.enumeration_recall:
            return True
        if not self.topic_terms:
            return True
        text = str(content or "").lower()
        return (
            any(term in text for term in self.topic_terms)
            or float(score or 0.0) >= GENERAL_SEMANTIC_FLOOR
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
            router = PolicyRouter()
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
        self_reference = cls._is_self_referential(text)
        open_ended_recall = cls._is_open_ended_recall(text)
        enumeration_recall = bool((not profile_only) and cls._is_enumeration_recall(text))
        lowered = text.lower()
        deep_recall = cls.is_deep_recall(lowered)
        # 深回忆必然要求冷层优先（否则「仔细想想」只翻了 hot/warm）
        cold_priority = deep_recall or any(
            marker in lowered for marker in _COLD_PRIORITY_MARKERS
        )
        allow_cold = bool(
            cold_priority
            or intent_value in ("reflection", "meta")
            or any(marker in lowered for marker in _COLD_ALLOW_MARKERS)
        )
        if profile_only:
            return MemoryRecallPlan(
                query=text,
                intent=intent_value,
                # 外部资讯只从「画像证据」取主题相关偏好：profile 视图
                # （User/Trait/Preference）+ Episode 中带 explicit_category 的
                # 显式偏好陈述。普通 Episode（视频/周报流水）由 retriever 的
                # evidence 过滤挡掉，因此放开 episodes 不会污染；Digest 兜底关闭。
                views=("profile", "episodes"),
                prefer_deep=True,
                profile_only=True,
                topic_terms=frozenset(cls._query_topic_terms(text)),
                include_goals=False,
                allow_digest_fallback=False,
                self_reference=self_reference,
                open_ended_recall=open_ended_recall,
                enumeration_recall=False,
                # 外部资讯不需要翻冷层：5s 预算优先保证画像响应。
                # 但「你是不是忘了…」这类深回忆即使命中外部资讯词，也必须能翻冷层。
                allow_cold=deep_recall,
                cold_priority=cold_priority,
                deep_recall=deep_recall,
                cold_top_k=10 if deep_recall else 3,
                min_score=EXTERNAL_MIN_SCORE,
            )

        return MemoryRecallPlan(
            query=text,
            intent=intent_value,
            views=base_views,
            prefer_deep=prefer_deep,
            profile_only=False,
            # 普通查询同样需要主题词：System1 的 Digest 闸门与 System2 的
            # 主题相关性过滤都依赖它（缺失会让无关查询整批注入）。
            topic_terms=frozenset(cls._query_topic_terms(text)),
            include_goals=True,
            allow_digest_fallback=True,
            self_reference=self_reference,
            open_ended_recall=open_ended_recall,
            enumeration_recall=enumeration_recall,
            allow_cold=allow_cold,
            cold_priority=cold_priority,
            deep_recall=deep_recall,
            # 深回忆时放大冷层召回量（默认 3 太少，「仔细想想」要翻得动）
            cold_top_k=10 if deep_recall else 3,
        )

    @staticmethod
    def _is_self_referential(text: str) -> bool:
        lowered = str(text or "").lower()
        # 任务型祈使句里的第一人称只是主语（「帮我写一个快速排序」），不是
        # 「关于我的记忆」；除非句中有明确的回忆 cue（「帮我查一下我上次说的」）。
        if any(marker in lowered for marker in _TASK_REQUEST_MARKERS) and not any(
            marker in lowered for marker in _OPEN_ENDED_RECALL_MARKERS
        ):
            return False
        return any(marker in lowered for marker in _SELF_REFERENCE_MARKERS)

    @classmethod
    def with_query(cls, plan: "MemoryRecallPlan", query: str) -> "MemoryRecallPlan":
        """把 plan 的「查询侧判定」切到更完整的查询（追问经指代消解后的句子）。

        为什么需要（2026-11-10 实测）：追问「那它多少钱？」本身没有主题词，
        ``topic_terms`` 只剩「钱」这类泛词甚至为空，``matches_query_topic`` 会把
        真正相关的记忆按「无字面命中」整批挡掉——followup 候选级能到 81.6%，
        端到端却只有 52.6%，差距全在 plan 过滤。

        只重算**依赖查询文本**的判定（topic_terms / self_reference /
        open_ended_recall），保留调用方显式指定的 views / min_score /
        profile_only 等——那些是入口语义，不能被一次消解改写。
        """
        from dataclasses import replace

        text = str(query or "").strip()
        if not text:
            return plan
        return replace(
            plan,
            query=text,
            topic_terms=frozenset(cls._query_topic_terms(text)),
            self_reference=cls._is_self_referential(text),
            open_ended_recall=cls._is_open_ended_recall(text),
            deep_recall=cls.is_deep_recall(text),
            enumeration_recall=bool(
                (not plan.profile_only) and cls._is_enumeration_recall(text)
            ),
        )

    @classmethod
    def recall_budget_for_plan(cls, plan: "MemoryRecallPlan") -> float:
        """按已构建的 plan 取预算，避免调用方重复 build。"""
        if plan.deep_recall:
            # 用户明确要求翻记忆：不做常规截断（见常量注释）
            return DEEP_RECALL_BUDGET_SECONDS
        if plan.open_ended_recall or plan.enumeration_recall:
            return MEMORY_CENTRIC_RECALL_BUDGET_SECONDS
        if plan.profile_only:
            return EXTERNAL_RECALL_BUDGET_SECONDS
        return GENERAL_RECALL_BUDGET_SECONDS

    @staticmethod
    def is_deep_recall(text: str) -> bool:
        """用户是否**显式**要求回头翻记忆（"你是不是忘了""再仔细想想""我说过什么"）。

        单一权威：`build()`、`with_query()`、对话入口的等待预算都用它，
        禁止在别处再维护一份关键词表。
        """
        lowered = str(text or "").strip().lower()
        return bool(lowered) and any(m in lowered for m in _DEEP_RECALL_MARKERS)

    @staticmethod
    def _is_open_ended_recall(text: str) -> bool:
        lowered = str(text or "").lower()
        return any(marker in lowered for marker in _OPEN_ENDED_RECALL_MARKERS)

    @staticmethod
    def _is_enumeration_recall(text: str) -> bool:
        return bool(_ENUMERATION_RECALL_RE.search(str(text or "")))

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

