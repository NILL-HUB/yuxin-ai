"""查询意图判定：自我指涉记忆类查询的唯一判定入口。

为什么单独收敛：这类问题（「你记得我在做抄经视频吗」「我最近在做什么项目」）
应优先走用户记忆/会话历史，而不是知识库或文件中心。历史实现把「项目」当成
知识库检索信号，导致老账号触发全库检索、几十秒不返回，用户既拿不到答案也
无法纠正记忆。判定必须可测试、可复用，禁止在工具选择、定时任务建议等入口
各自维护一份关键词表。
"""

from __future__ import annotations

import re

# 明确的检索对象：用户确实在问知识库/文件/素材内容，此时不能走「只查记忆」。
_EXPLICIT_RETRIEVAL_TERMS: tuple[str, ...] = (
    "知识库",
    "文档",
    "资料",
    "文件",
    "素材",
    "附件",
    "表格",
    "图片",
    "视频文件",
    "音频文件",
    "搜索",
    "搜一下",
    "查一下",
    "检索",
    "上传",
)

# 自我指涉的记忆问法。模式只覆盖「问我本人记得/在做什么/偏好」，
# 不覆盖「我的文件」「我的知识库」这类明确检索对象。
_SELF_REFERENTIAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(你|您)?(还|是否|能|会)?记得我"),
    re.compile(
        r"我(最近|近期|这阵子|目前|现在|之前|上次|刚才)?"
        r"(在|正在|一直)?(做|忙|搞|弄|研究|写|拍|剪|准备|推进)(什么|啥|哪些)"
    ),
    re.compile(r"我(最近|近期|目前|现在|之前|上次)?(在)?忙(什么|啥)"),
    re.compile(
        r"我(最近|近期|目前|现在|之前|上次)?的?"
        r"(项目|工作|任务|计划|方向|进展|偏好|习惯|画像|记忆|兴趣)"
        r".{0,8}(是什么|有哪些|怎么样|到哪|如何|吗|呢|？|\?)"
    ),
    re.compile(r"你(对|关于)我(知道|记得|了解)(什么|哪些)"),
    re.compile(r"我是谁|你知道我是谁"),
)


def is_self_referential_memory_query(query: str) -> bool:
    """判断查询是否在问「你记得我/我最近在做什么」类个人记忆。

    命中后调用方应只挂载记忆类能力，排除知识库与文件中心工具；若查询同时
    明确提到知识库/文件/素材等检索对象，则不算自我指涉，保留检索能力。
    """
    normalized = re.sub(r"\s+", "", query or "")
    if not normalized:
        return False
    if any(term in normalized for term in _EXPLICIT_RETRIEVAL_TERMS):
        return False
    return any(pattern.search(normalized) for pattern in _SELF_REFERENTIAL_PATTERNS)


_KNOWLEDGE_TOOL_NAMES = frozenset(
    {
        "search_knowledge_base",
        "recall_dataset",
        "dataset_retrieval",
        "list_knowledge_base_documents",
    }
)
_KNOWLEDGE_PROVIDER_NAMES = frozenset({"knowledge_base", "knowledge_base_tools"})


def is_knowledge_or_file_tool(candidate: dict[str, object]) -> bool:
    """候选工具是否属于知识库/文件中心（自我指涉查询应排除）。"""
    source_type = str(candidate.get("source_type") or "")
    provider_name = str(candidate.get("provider_name") or "")
    tool_name = str(candidate.get("tool_name") or candidate.get("name") or "")

    # 用户记忆也是 knowledge source_type，必须保留（provider_name=user_memory）。
    if source_type == "knowledge" and provider_name != "user_memory":
        return True
    if tool_name in _KNOWLEDGE_TOOL_NAMES:
        return True
    if provider_name in _KNOWLEDGE_PROVIDER_NAMES:
        return True
    if tool_name == "file_center" or provider_name == "file_center":
        return True
    return False


def filter_tools_for_query_intent(
    query: str, candidates: list[dict[str, object]]
) -> list[dict[str, object]]:
    """按查询意图过滤候选：自我指涉记忆查询排除知识库/文件中心工具。"""
    if not is_self_referential_memory_query(query):
        return candidates
    return [item for item in candidates if not is_knowledge_or_file_tool(item)]
