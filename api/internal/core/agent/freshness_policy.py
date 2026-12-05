"""实时信息需求判定（单一权威）。

为什么需要这层确定性判定：指挥官是 LLM，可能把「今天的新闻」判成
``direct_answer``（常识问答）。直答路径没有可靠的检索保证，模型只能用训练
数据回答，用户会拿到过时信息（实测把 2026 年问题答成 2024 年知识截止）。
路由层在规划前用本策略兜底：**时效性查询必须走带工具的 Agent**。

判定原则：
- 明确的联网/搜索动作 → 需要实时信息；
- 今天/现在/最新/最近 + 新闻/天气/价格/赛事等时效域 → 需要实时信息；
- 单纯「今天心情不好」「最近怎么样」等闲聊 → 不触发；
- 用户明确说「不用搜索/凭你的知识回答」→ 尊重用户，不强制联网。

本模块只做纯文本判定，不访问数据库、不调用模型，便于路由层在异常回退路径
（Conductor 不可用）复用同一份规则，避免出现第二套关键词表。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["FreshnessDecision", "classify_freshness", "requires_live_information"]


@dataclass(frozen=True)
class FreshnessDecision:
    """一次查询的实时性判定结果。"""

    requires_live_info: bool
    category: str = ""
    reason: str = ""
    #: 用户**明确要求不联网**（「不用搜索/凭你的知识回答」）。
    #: 与「不需要实时信息」区分：前者要求**主动不挂检索工具**，
    #: 后者只是"没这个需求"（工具选择仍可自由选）。
    #: 2026-12-05 加：工具选择层曾因关键词表里有「搜索」而把
    #: 「不用搜索」的查询硬塞 web_search，与用户指令相反。
    opted_out_search: bool = False


# 用户主动放弃联网：命中后不强制搜索，尊重“凭你的知识回答”的明确指令。
_NO_SEARCH_RE = re.compile(
    r"(不用|不要|无需|不需要|别|甭)(联网|搜索|搜|上网|查)"
    r"|(凭|用)(你自己的|你的|自己)?(知识|记忆|训练数据)"
    r"|(不要|别|不用|无需)查|不查"
)

# 明确的联网/搜索动作。
_EXPLICIT_SEARCH_RE = re.compile(
    r"(搜索|搜一下|搜下|搜搜|搜一搜|联网|上网|网上查|查新闻|查天气|查股价|查汇率|查政策|查最新)"
)

# 在问“搜索功能本身怎么用/怎么关”，不是要检索内容；无时效域时不强制联网。
_META_ABOUT_SEARCH_RE = re.compile(
    r"(怎么|如何|为什么|是什么|原理|设置|开启|关闭|配置).{0,8}(联网|搜索|搜)"
)

# 搜索动作（较宽）：与时效域组合时才算，避免「查一下这个单词」被误判。
_SEARCH_VERB_RE = re.compile(r"(搜索|搜一下|搜下|搜搜|搜一搜|联网|上网|网上查|查一下|查下|查查|查询|找一下|找找)")

# 时效标记。
_TIME_MARK_RE = re.compile(
    r"(今天|今日|现在|目前|当前|最近|最新|实时|刚刚|本周|这周|这几天|眼下)"
)

# 时效敏感域：只有这些域才值得强制联网；泛化闲聊不触发。
_FRESH_DOMAIN_RE = re.compile(
    r"(新闻|头条|要闻|快讯|热搜|消息|动态|进展|政策|公告|价格|股价|汇率|油价|金价|房价|票价"
    r"|天气|气温|温度|降雨|台风|空气质量|比分|赛程|赛事|比赛|排行|榜单|版本|发布"
    r"|融资|财报|营收|数据|统计|人口|GDP|CPI|利率|行情|事件|情况|资讯"
    r"|股市|大盘|基金|黄金|比特币|加密货币|多少钱|售价|报价|电影|演出|展览|航班|车次)"
)

# 直接问日期/时间。
_TIME_QUESTION_RE = re.compile(r"(几号|几月几号|星期几|周几|几点|什么时间|当前日期|今天日期)")

# 新闻类请求（不要求出现“今天”，如“来点新闻”“播报三条要闻”）。
_NEWS_RE = re.compile(
    r"(新闻|头条|要闻|快讯|热搜)"
    r".{0,8}(今天|今日|最新|最近|实时|现在|当前|有什么|来点|看看|播报|汇报|整理|汇总|三条|几条)"
    r"|(今天|今日|最新|最近|实时|现在|当前|有什么|来点|看看|播报|汇报|整理|汇总|三条|几条)"
    r".{0,8}(新闻|头条|要闻|快讯|热搜)"
)

# “今天发生了什么 / 今天有什么大事”这类当前事件询问。
_CURRENT_EVENT_RE = re.compile(
    r"(今天|今日|现在|当前|最近).{0,10}(发生|出了|有什么|有哪些|大事|要闻|动态)"
)

# 英文查询的基础覆盖（用户也可能用英文提问）。
_EN_TIME_RE = re.compile(r"\b(today|now|current|latest|recent|real[- ]?time)\b", re.IGNORECASE)
_EN_DOMAIN_RE = re.compile(
    r"\b(news|headline|weather|temperature|stock|price|exchange rate|score|schedule|release|version)\b",
    re.IGNORECASE,
)


def _decision(
    flag: bool,
    category: str = "",
    reason: str = "",
    *,
    opted_out_search: bool = False,
) -> FreshnessDecision:
    return FreshnessDecision(
        requires_live_info=flag,
        category=category,
        reason=reason,
        opted_out_search=opted_out_search,
    )


def classify_freshness(query: str) -> FreshnessDecision:
    """判断查询是否依赖实时信息。

    返回 ``FreshnessDecision``；``category`` 用于日志与提示词选择，不参与执行分支。
    """
    text = str(query or "").strip()
    if not text:
        return _decision(False)
    if _NO_SEARCH_RE.search(text):
        return _decision(False, reason="用户明确要求不联网", opted_out_search=True)

    if _META_ABOUT_SEARCH_RE.search(text) and not _FRESH_DOMAIN_RE.search(text):
        return _decision(False, reason="在询问搜索功能本身，不是检索内容")

    if _EXPLICIT_SEARCH_RE.search(text):
        return _decision(True, "search", "用户明确要求联网/搜索")

    if _TIME_QUESTION_RE.search(text) and _TIME_MARK_RE.search(text):
        return _decision(True, "time", "查询当前日期/时间")

    if _TIME_MARK_RE.search(text) and _FRESH_DOMAIN_RE.search(text):
        return _decision(True, "fresh_domain", "时效词 + 时效敏感域")

    if _SEARCH_VERB_RE.search(text) and _FRESH_DOMAIN_RE.search(text):
        return _decision(True, "search_domain", "搜索动作 + 时效敏感域")

    if _NEWS_RE.search(text):
        return _decision(True, "news", "新闻/要闻类请求")

    if _CURRENT_EVENT_RE.search(text):
        return _decision(True, "current_event", "当前事件询问")

    if _EN_TIME_RE.search(text) and _EN_DOMAIN_RE.search(text):
        return _decision(True, "english_fresh", "英文时效查询")

    return _decision(False)


def requires_live_information(query: str) -> bool:
    """便捷入口：只需要布尔结果时使用。"""
    return classify_freshness(query).requires_live_info
