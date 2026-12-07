"""实时信息判定矩阵（Conductor / Orchestrator 回退共用同一权威）。"""
import pytest

from internal.core.agent.freshness_policy import (
    classify_freshness,
    requires_live_information,
)


@pytest.mark.parametrize(
    "query",
    [
        "今天的新闻",
        "今天有什么新闻",
        "最近有什么新闻",
        "来点新闻",
        "搜新闻并汇报三条",
        "今天天气怎么样",
        "现在几点了",
        "今天几号",
        "最新版本的 Rust 有什么变化",
        "查一下今天的金价",
        "今天股市怎么样",
        "最新的 iPhone 多少钱",
        "what's the latest news today",
    ],
)
def test_time_sensitive_queries_require_live_info(query):
    decision = classify_freshness(query)
    assert decision.requires_live_info, query
    assert decision.reason, query


@pytest.mark.parametrize(
    "query",
    [
        "你好",
        "什么是 RPC",
        "帮我写一段 Python 冒泡排序",
        "今天心情不好",
        "最近怎么样",
        "把这段话润色一下",
        "如何关闭联网搜索",
        "不用搜索，凭你的知识回答什么是 RPC",
        "新闻学是什么",
    ],
)
def test_non_time_sensitive_queries_do_not_force_search(query):
    assert requires_live_information(query) is False, query


def test_explicit_no_search_wins_over_freshness_words():
    """用户明确拒绝联网时，尊重用户选择，不强制检索。"""
    assert requires_live_information("不用搜索，直接告诉我今天的新闻") is False


@pytest.mark.parametrize(
    "query",
    [
        "不用搜索，凭你的知识回答什么是 RPC",
        "不用搜索，直接告诉我今天的新闻",
        "别联网，就说说明天上海天气",
        "无需查，凭你的记忆说一下最近的 AI 进展",
    ],
)
def test_opt_out_flag_is_exposed(query):
    """主动拒绝联网必须**可区分**于「只是不需要实时信息」（2026-12-05 加）。

    为什么需要这个字段：工具选择层的关键词通道会把「不用**搜索**」里的
    「搜索」当成命中，从而**硬塞 web_search**，与用户指令正好相反。
    只靠 `requires_live_info=False` 无法区分「没需求」和「明确拒绝」，
    工具层就没法纠正——所以判定结果必须显式暴露 `opted_out_search`。
    """
    decision = classify_freshness(query)

    assert decision.requires_live_info is False
    assert decision.opted_out_search is True, f"「{query}」应标记为主动拒绝联网"


@pytest.mark.parametrize(
    "query",
    [
        "今天上海天气怎么样",
        "看看今天的热搜",
        "帮我写个快速排序",
        "你好",
    ],
)
def test_opt_out_flag_false_for_other_queries(query):
    decision = classify_freshness(query)

    assert decision.opted_out_search is False


class TestSingleFactClassification:
    """`single_fact`：区分「一问一值」与「需要多源研究」（2026-12-08 AB 归因）。

    为什么需要这个字段：`fresh_domain` 把「今天天气」和「今天有什么新闻」混为
    一类，两者都被派给 research 垂类（提示词要求拆 2–4 个检索点 + 关键事实
    至少两源）。实测问一句天气发出两次 web_search、两次计费。时效 ≠ 需多源研究。
    """

    @pytest.mark.parametrize(
        "query",
        [
            "今天上海天气怎么样",
            "杭州现在气温多少",
            "今天空气质量如何",
            "现在股价多少",
            "今天美元汇率",
            "明天上海飞北京的航班有延误吗",
            "今天限行尾号是什么",
            "现在几点了",
        ],
    )
    def test_single_fact_queries_are_flagged(self, query):
        decision = classify_freshness(query)

        assert decision.requires_live_info is True, f"「{query}」仍是时效查询"
        assert decision.single_fact is True, f"「{query}」应判定为单一事实查询"

    @pytest.mark.parametrize(
        "query",
        [
            "今天有什么 AI 新闻",
            "看看今天的热搜",
            "最近新能源汽车政策有什么变化",
            "帮我分析一下今天股市行情",   # "分析" 是多源研究信号
            "今天有哪些公司发布财报",
            "总结一下最近的行业动态",
        ],
    )
    def test_research_queries_are_not_single_fact(self, query):
        decision = classify_freshness(query)

        assert decision.requires_live_info is True, f"「{query}」是时效查询"
        assert decision.single_fact is False, (
            f"「{query}」需要多源交叉验证，不该被当成单一事实查询"
        )

    def test_weather_with_followup_still_single_fact(self):
        """「今天天气 + 要带伞吗」仍是同一对象的一个问题，算单一事实。"""
        assert classify_freshness("今天杭州天气怎么样，要带伞吗").single_fact is True

    def test_news_mentioning_weather_is_research(self):
        """同时含研究信号时按研究处理（「最近天气相关的政策新闻」）。"""
        assert classify_freshness("最近天气相关的政策新闻有哪些").single_fact is False

    def test_non_freshness_query_is_not_single_fact(self):
        assert classify_freshness("帮我写个快速排序").single_fact is False
