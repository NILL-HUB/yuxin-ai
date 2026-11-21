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

# 预算模型（2026-11-21 重构：固定硬顶 → 进展驱动的滚动预算）：
#   原实现是「搜索 3 次 / 提取 4 次 / 合计 6 次」的固定上限，真实工作里会锁死能力：
#   实测「把知识库两条素材做成小红书成片」在检索阶段就被掐断（要多次 list/analyze/
#   检索素材），研究型任务同样 3 次搜索就断。问题本质是「反复搜却拿不到新东西」，
#   不是「次数多」。
#   现模型：
#     - BASE_* 是起步额度（不调也够做 3 条新闻这类常规任务）；
#     - **每次拿到有效新结果（非空、非报错）→ 该家族 +BONUS_*（total 同步 +）**，
#       滚动放开，直到 HARD_CEILING（防死循环烧钱，正常研究任务远达不到）；
#     - 一直空转（连续空结果）则只消耗不增长，等价于很快熔断。
BASE_SEARCH_CALLS = 3
BASE_EXTRACT_CALLS = 4
BASE_TOTAL_CALLS = 8
BONUS_SEARCH_CALLS = 2
BONUS_EXTRACT_CALLS = 2
BONUS_TOTAL_CALLS = 3
HARD_SEARCH_CEILING = 20
HARD_EXTRACT_CEILING = 20
HARD_TOTAL_CEILING = 30

# 兼容旧名（其他模块/测试可能引用）
MAX_SEARCH_CALLS = HARD_SEARCH_CEILING
MAX_EXTRACT_CALLS = HARD_EXTRACT_CEILING
MAX_TOTAL_RETRIEVAL_CALLS = HARD_TOTAL_CEILING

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
        # 进展奖励额度（credit_progress 累加，随状态持久化）
        "bonus_search": int(counts.get("bonus_search", 0)),
        "bonus_extract": int(counts.get("bonus_extract", 0)),
        "bonus_total": int(counts.get("bonus_total", 0)),
    }
    search_budget = min(BASE_SEARCH_CALLS + updated["bonus_search"], HARD_SEARCH_CEILING)
    extract_budget = min(BASE_EXTRACT_CALLS + updated["bonus_extract"], HARD_EXTRACT_CEILING)
    total_budget = min(BASE_TOTAL_CALLS + updated["bonus_total"], HARD_TOTAL_CEILING)
    if (
        updated["total"] >= total_budget
        or (family == "search" and updated["search"] >= search_budget)
        or (family == "extract" and updated["extract"] >= extract_budget)
    ):
        return False, updated
    updated[family] += 1
    updated["total"] += 1
    return True, updated


def credit_retrieval_progress(
    counts: dict[str, int],
    tool_name: str,
    observation: str,
) -> dict[str, int]:
    """检索拿到**有效新结果**时滚动追加额度（无进展则不追加，等价快速熔断）。

    判定"有效"：结果为非空、非错误串、长度超过最小信息量阈值。宁可少给额度
    （误判为空 → 更快停下来问用户），也不要把报错当进展继续刷。
    """
    family = retrieval_family(tool_name)
    if not family:
        return counts
    text = str(observation or "")
    if len(text.strip()) < 80:
        return counts
    lowered = text[:400].lower()
    if '"ok": false' in lowered or '"error"' in lowered or "失败" in text[:120]:
        return counts
    updated = dict(counts)
    if family == "search":
        updated["bonus_search"] = int(updated.get("bonus_search", 0)) + BONUS_SEARCH_CALLS
    else:
        updated["bonus_extract"] = int(updated.get("bonus_extract", 0)) + BONUS_EXTRACT_CALLS
    updated["bonus_total"] = int(updated.get("bonus_total", 0)) + BONUS_TOTAL_CALLS
    return updated


def build_budget_exhausted_payload(tool_name: str, counts: dict[str, int]) -> dict[str, Any]:
    """预算用尽的工具结果：让模型停止检索、用已有材料作答。"""
    family = retrieval_family(tool_name)
    search_budget = min(BASE_SEARCH_CALLS + int(counts.get("bonus_search", 0)), HARD_SEARCH_CEILING)
    extract_budget = min(BASE_EXTRACT_CALLS + int(counts.get("bonus_extract", 0)), HARD_EXTRACT_CEILING)
    total_budget = min(BASE_TOTAL_CALLS + int(counts.get("bonus_total", 0)), HARD_TOTAL_CEILING)
    limit_text = (
        f"本轮搜索已达当前预算 {search_budget} 次（拿到有效结果会自动追加额度）"
        if family == "search" and int(counts.get("search", 0)) >= search_budget
        else (
            f"本轮网页提取已达当前预算 {extract_budget} 次（拿到有效结果会自动追加额度）"
            if family == "extract" and int(counts.get("extract", 0)) >= extract_budget
            else f"本轮检索总量已达当前预算 {total_budget} 次"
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
