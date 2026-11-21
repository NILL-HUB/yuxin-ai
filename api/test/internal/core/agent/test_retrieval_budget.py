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


def test_search_budget_stops_when_no_progress():
    """无新进展（空结果/报错，不调用 credit）→ 基础额度用尽即停（保留防刷意图）。

    2026-11-21 起预算改为进展驱动：基础 3 次，拿到有效结果会自动追加；
    这里只验证"空转"路径，故不调用 credit_retrieval_progress。
    """
    from internal.core.agent.retrieval_budget import BASE_SEARCH_CALLS

    allowed, counts = _consume({}, "web_search", BASE_SEARCH_CALLS + 2)

    assert allowed == BASE_SEARCH_CALLS


def test_extract_budget_stops_when_no_progress():
    from internal.core.agent.retrieval_budget import BASE_EXTRACT_CALLS

    allowed, counts = _consume({}, "web_extract", BASE_EXTRACT_CALLS + 2)

    assert allowed == BASE_EXTRACT_CALLS


def test_total_budget_stops_mixed_calls():
    counts: dict[str, int] = {}
    allowed_total = 0
    for tool_name in ["web_search", "web_extract"] * 10:
        allowed, counts = evaluate_retrieval_budget(counts, tool_name)
        if allowed:
            allowed_total += 1

    # 无进展场景：搜索先到 3、提取到 4、总量到 8 后全部停止（取三者最先到者）
    from internal.core.agent.retrieval_budget import BASE_TOTAL_CALLS

    # 交替调用时先撞到"搜索 3 次"或"提取 4 次"，总量不一定刚好等于 8 ——
    # 断言的是"被拦在基础预算内，且计数与实际放行次数一致"。
    assert allowed_total <= BASE_TOTAL_CALLS
    assert counts["total"] == allowed_total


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


def test_budget_rolls_forward_on_progress():
    """进展驱动：拿到有效新结果 → 预算滚动追加（不再是固定 3 次硬顶）。

    实测 2026-11-21：创作任务在检索阶段被 3 次硬顶掐断（要多次 list/analyze 素材）。
    真实问题不是"次数多"，而是"反复搜却拿不到新东西"。
    """
    from internal.core.agent.retrieval_budget import credit_retrieval_progress

    counts = {}
    # 只有"空结果/报错"时不追加：3 次后熔断（保留原防刷意图）
    for _ in range(3):
        allowed, counts = evaluate_retrieval_budget(counts, "web_search")
        assert allowed is True
    allowed, counts = evaluate_retrieval_budget(counts, "web_search")
    assert allowed is False

    # 每拿到一个有效结果，追加额度 → 可以继续深挖
    counts = {}
    for i in range(12):
        allowed, counts = evaluate_retrieval_budget(counts, "web_search")
        assert allowed is True, f"第 {i + 1} 次被拦，预算未滚动"
        counts = credit_retrieval_progress(
            counts, "web_search", "有效结果：" + "内容" * 60
        )


def test_progress_not_credited_for_empty_or_error():
    from internal.core.agent.retrieval_budget import credit_retrieval_progress

    counts = {"search": 1, "total": 1}
    assert credit_retrieval_progress(counts, "web_search", "") == counts
    assert credit_retrieval_progress(counts, "web_search", '{"ok": false, "error": "x"}') == counts
    short = credit_retrieval_progress(counts, "web_search", "空")
    assert short == counts
