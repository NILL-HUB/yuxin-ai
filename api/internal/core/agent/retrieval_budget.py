"""同轮检索预算（单一权威）。

**问题**：模型在新闻/资料类问题上会反复「换关键词搜一遍 + 抓页面」，实测
「找 3 条 AI 新闻」触发 4 次搜索与多次网页提取，55 秒没有给出答案、扣 67 算力
（2026-11-02 真实走查）。工具层重试守卫（failure_policy）只拦「同一动作签名
重复」，每次 query 都不同就绕过去了。

**策略**：按「任务」计数（task_id 维度，checkpoint 跨轮恢复时用 task 标记复位），
搜索与网页提取分别限额、并有总限额。用尽后不再发起网络请求，而是回灌一条
结构化工具结果，明确要求「基于已有结果作答」——模型仍可继续，但拿不到新数据，
从机制上终止无上限检索，而不是靠提示词自觉。

阈值是安全上限而非产品参数：正常新闻/资料任务（1 次搜索 + 3 次抓取）不会触发；
需要更大范围调研时，用户在后续消息里追加即可（新任务重新计数）。
"""

from __future__ import annotations

from typing import Any

# 一次任务内允许的检索调用上限：搜索 3 次、网页提取 4 次、合计 6 次。
# 参考真实任务形态：3 条新闻 = 1 次搜索 + 3 次抓取；多主题对比通常 ≤ 3+4。
MAX_SEARCH_CALLS = 3
MAX_EXTRACT_CALLS = 4
MAX_TOTAL_RETRIEVAL_CALLS = 6

# 家族划分：新增检索类工具时在此登记（未登记的工具不受预算约束）。
_SEARCH_TOOL_NAMES = frozenset({
    "web_search",
    "search_knowledge_base",
    "dataset_retrieval",
    "recall_dataset",
})
_EXTRACT_TOOL_NAMES = frozenset({
    "web_extract",
    "read_url",
    "fetch_url",
})


def retrieval_family(tool_name: str) -> str:
    """工具名 → 检索家族（search / extract）；非检索工具返回空串。"""
    name = str(tool_name or "").strip()
    if name in _SEARCH_TOOL_NAMES:
        return "search"
    if name in _EXTRACT_TOOL_NAMES:
        return "extract"
    return ""


def is_retrieval_tool(tool_name: str) -> bool:
    return bool(retrieval_family(tool_name))


def evaluate_retrieval_budget(
    counts: dict[str, int],
    tool_name: str,
) -> tuple[bool, dict[str, str]]:
    """判断本次调用是否仍有预算。

    返回 ``(allowed, counts)``：allowed=False 表示已到上限、不应执行；counts 是
    调用后的新计数（allowed=True 时已自增，调用方需写回 state）。
    """
    family = retrieval_family(tool_name)
    if not family:
        return True, counts
    updated = {
        "search": int(counts.get("search", 0)),
        "extract": int(counts.get("extract", 0)),
        "total": int(counts.get("total", 0)),
    }
    if (
        updated["total"] >= MAX_TOTAL_RETRIEVAL_CALLS
        or (family == "search" and updated["search"] >= MAX_SEARCH_CALLS)
        or (family == "extract" and updated["extract"] >= MAX_EXTRACT_CALLS)
    ):
        return False, updated
    updated[family] += 1
    updated["total"] += 1
    return True, updated


def build_budget_exhausted_payload(tool_name: str, counts: dict[str, int]) -> dict[str, Any]:
    """预算用尽的工具结果：让模型停止检索、用已有材料作答。"""
    family = retrieval_family(tool_name)
    limit_text = (
        f"本轮搜索已达 {MAX_SEARCH_CALLS} 次上限"
        if family == "search" and int(counts.get("search", 0)) >= MAX_SEARCH_CALLS
        else (
            f"本轮网页提取已达 {MAX_EXTRACT_CALLS} 次上限"
            if family == "extract" and int(counts.get("extract", 0)) >= MAX_EXTRACT_CALLS
            else f"本轮检索总量已达 {MAX_TOTAL_RETRIEVAL_CALLS} 次上限"
        )
    )
    return {
        "ok": False,
        "error_code": "retrieval_budget_exhausted",
        "error": (
            f"{limit_text}，本次调用未执行（不产生新数据）。"
            "请立即基于已经拿到的结果回答用户：说明已确认的事实、标注不确定处，"
            "不要再次检索，也不要把「还没查到」当成最终答案。"
        ),
        "retryable": False,
        "agent_directive": {
            "kind": "stop_tool_family",
            "stop_tool": str(tool_name or ""),
            "reason": "retrieval_budget_exhausted",
        },
    }
