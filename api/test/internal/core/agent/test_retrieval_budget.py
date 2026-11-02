"""同轮检索预算（防止模型无限换词重查）。

真实走查（2026-11-02）：「找 3 条 AI 新闻」触发 4 次搜索 + 多次页面提取，
55 秒没有答案、扣 67 算力。工具层重试守卫只拦同签名重复，不同 query 绕得过去。
"""

from internal.core.agent.retrieval_budget import (
    MAX_EXTRACT_CALLS,
    MAX_SEARCH_CALLS,
    MAX_TOTAL_RETRIEVAL_CALLS,
    build_budget_exhausted_payload,
    evaluate_retrieval_budget,
    is_retrieval_tool,
    retrieval_family,
)


def _consume(counts, tool_name, times):
    allowed_count = 0
    for _ in range(times):
        allowed, counts = evaluate_retrieval_budget(counts, tool_name)
        if allowed:
            allowed_count += 1
    return allowed_count, counts


def test_retrieval_families_are_classified():
    assert retrieval_family("web_search") == "search"
    assert retrieval_family("search_knowledge_base") == "search"
    assert retrieval_family("web_extract") == "extract"
    assert retrieval_family("browser_action") == ""
    assert is_retrieval_tool("web_search") is True
    assert is_retrieval_tool("todo") is False


def test_search_budget_is_capped_per_task():
    allowed, counts = _consume({}, "web_search", MAX_SEARCH_CALLS + 2)

    assert allowed == MAX_SEARCH_CALLS
    assert counts["search"] == MAX_SEARCH_CALLS


def test_extract_budget_is_capped_per_task():
    allowed, counts = _consume({}, "web_extract", MAX_EXTRACT_CALLS + 2)

    assert allowed == MAX_EXTRACT_CALLS
    assert counts["extract"] == MAX_EXTRACT_CALLS


def test_total_budget_stops_mixed_calls():
    counts: dict[str, int] = {}
    allowed_total = 0
    for tool_name in ["web_search", "web_extract"] * 10:
        allowed, counts = evaluate_retrieval_budget(counts, tool_name)
        if allowed:
            allowed_total += 1

    assert allowed_total == MAX_TOTAL_RETRIEVAL_CALLS
    assert counts["total"] == MAX_TOTAL_RETRIEVAL_CALLS


def test_non_retrieval_tool_never_consumes_budget():
    counts = {"total": 999}

    allowed, updated = evaluate_retrieval_budget(counts, "todo")

    assert allowed is True
    assert updated == counts


def test_exhausted_payload_tells_model_to_answer_now():
    payload = build_budget_exhausted_payload(
        "web_search", {"search": MAX_SEARCH_CALLS, "extract": 0, "total": MAX_SEARCH_CALLS}
    )

    assert payload["ok"] is False
    assert payload["error_code"] == "retrieval_budget_exhausted"
    assert "基于已经拿到的结果回答用户" in payload["error"]
    assert payload["retryable"] is False
    assert payload["agent_directive"]["stop_tool"] == "web_search"
