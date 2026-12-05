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
