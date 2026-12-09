"""工具选择器（方案A）：关键词快通道 + 向量召回 + LLM 语义兜底。

设计哲学：
- 关键词优先（零成本，毫秒级）：匹配 task_keywords + tool_name + description 子串
- 向量召回（2026-10-15 新增）：走 LLM 前先用 embedding 相似度把候选缩到 top-K——
  全量候选（当前 ~285）进 LLM prompt 既贵又稀释注意力；缩窄后选择更准、成本更低。
  embedding 走 Redis 缓存（CacheBackedEmbeddings），描述不变不重算；任何失败
  自动回退全量候选（fail-open）。开关与 top_k 由 admin「全局控制配置 → 工具选择器」控制。
- LLM 兜底（覆盖模糊 query）：当关键词未命中或命中不足时，对（缩窄后的）全 source_type
  候选做语义选择
- 全 source_type 覆盖：builtin + api_tool + mcp + skill + workflow + knowledge

替代之前的 _filter_builtin_candidates 仅 builtin 过滤，让 MCP/Skill/Workflow
也能被 LLM 选中，配合 task_keywords 实现两层快速路径。

使用 get_feature_model("tool_selection") 获取模型，fallback 到 cheap tier。
"""
import json
import logging
import math
import re
from typing import Any

from injector import inject
from langchain_core.messages import HumanMessage, SystemMessage

from internal.core.agent.query_intent import filter_tools_for_query_intent

from .builtin_tool_service import BuiltinToolService
from .embeddings_service import EmbeddingsService
from .language_model_service import LanguageModelService

logger = logging.getLogger(__name__)

# 向量召回的内置默认（admin 读不到时使用；admin tool_selector 板块同默认）。
# top_k=80 依据 golden 集实测 k 曲线：recall@40=54.5% → recall@80=90.9%
# （见 docs/prd/modules/01-agent-tool-pool.md §9A.6 与 scripts/evaluate_tool_recall.py）。
_DEFAULT_VECTOR_RECALL_ENABLED = True
_DEFAULT_VECTOR_TOP_K = 80

#: 「实时信息检索」能力由哪些工具提供（与 Conductor `_live_info_plan` 的
#: `required_capabilities=["web_search"]` 对齐）。
#: 只回答「谁提供这个能力」，不参与「是否需要实时信息」的判定——那个判定
#: 的唯一权威是 `internal/core/agent/freshness_policy.classify_freshness()`。
_RETRIEVAL_TOOL_NAMES = frozenset({"web_search"})

#: 向量缩窄的**来源配额**（2026-12-05 修「web_search 被第三方工具挤出」）。
#:
#: ## 为什么必须按来源分（实测数据）
#:
#: 全局取前 K 时，数量多、描述泛化的第三方工具会占满名额：
#:
#: | 查询 | top80 里 mcp | skill | builtin |
#: |---|---|---|---|
#: | 看看今天的热搜 | 36 | 28 | **16** |
#: | 今天上海天气怎么样 | 28 | 29 | **23** |
#:
#: builtin（80 个）只拿到 16~23 个位子，而 `web_search` 在 builtin 内部排
#: 第 19/42 → 第二个查询直接被砍，搜索能力从候选里消失。
#:
#: ## 配额口径
#:
#: 比例 × top_k 算名额，**每个来源至少 1 个**；未用满的配额按剩余候选的
#: 相似度回流（避免小来源把名额浪费掉）。
#:
#: 说明：这些比例是「保证各来源都有发言权」的下限保护，不是精度裁剪线——
#: 真正的精度由向量相似度 + LLM 语义判断决定。
_SOURCE_QUOTA_RATIO: dict[str, float] = {
    "builtin": 0.40,   # 系统内置：搜索/文件/OS/视频等核心能力
    "skill": 0.30,     # 技能：用户/平台的作业手册
    "mcp": 0.25,       # MCP 第三方工具
    "knowledge": 0.05,  # 知识库检索（通常只有个位数候选）
}
#: 未在表里声明的来源（api_tool / workflow / 未来新增）的兜底比例
_SOURCE_QUOTA_DEFAULT_RATIO = 0.15


def _get_vector_recall_settings() -> tuple[bool, int]:
    """读取向量召回开关与 top_k（admin 权威 → 内置默认）。

    读取失败（DB 不可用/异常）按内置默认处理——向量通道是增强项，不应因配置
    读取问题让工具选择整体降级；真正的可用性判断在 _get_cached_embeddings。
    """
    try:
        from .global_control_config_service import GlobalControlConfigService

        section = GlobalControlConfigService.get_tool_selector()
    except Exception:
        section = None
    if not isinstance(section, dict):
        return _DEFAULT_VECTOR_RECALL_ENABLED, _DEFAULT_VECTOR_TOP_K
    enabled = section.get("vector_recall_enabled", _DEFAULT_VECTOR_RECALL_ENABLED)
    top_k = section.get("vector_top_k", _DEFAULT_VECTOR_TOP_K)
    enabled = enabled if isinstance(enabled, bool) else _DEFAULT_VECTOR_RECALL_ENABLED
    try:
        top_k = int(top_k)
    except (TypeError, ValueError):
        top_k = _DEFAULT_VECTOR_TOP_K
    if top_k <= 0:
        top_k = _DEFAULT_VECTOR_TOP_K
    return enabled, top_k

# 关键词快速匹配的最小查询长度（短查询留给 LLM）
_MIN_QUERY_LEN_FOR_KEYWORD = 4
# 关键词快速匹配的最大命中数（避免过选；与档位上限取 min，档位高时可多给）
_MAX_KEYWORD_HITS = 6
# 工具名直接出现的最小长度（避免短名误命中，如 "t" / "ai"）
_MIN_TOOL_NAME_LEN_FOR_SUBSTRING = 4
# 描述子串匹配的最小长度（避免短子串误命中）
_MIN_DESC_SUBSTRING_LEN = 6


@inject
class ToolSelectorService:
    """工具选择器（方案A）：关键词快通道 + LLM 语义兜底。

    架构：
    1. 关键词快通道（_fast_keyword_match）：零成本，毫秒级
       - 匹配 task_keywords（用户配置的关键词列表）
       - 匹配 tool_name 直接出现（如 query="current_time" 直接命中工具名）
       - 匹配 description 子串（如 query="天气" 命中 description 含"天气"的工具）
    2. LLM 语义兜底（_select_with_llm）：覆盖全 source_type
       - 当关键词未命中或命中数 < max_tools 时调用
       - LLM 对 builtin + mcp + skill + workflow + api_tool 候选做语义选择
       - 使用 probe-based 活性检测，避免 LLM 死机
    """

    def __init__(
        self,
        builtin_tool_service: BuiltinToolService | None = None,
        language_model_service: LanguageModelService | None = None,
        embeddings_service: EmbeddingsService | None = None,
    ):
        self.builtin_tool_service = builtin_tool_service
        self.language_model_service = language_model_service
        self.embeddings_service = embeddings_service

    def select_tools(
        self,
        query: str,
        *,
        candidates: list[dict[str, object]] | None = None,
        max_tools: int = 5,
    ) -> list[dict[str, str]]:
        """按查询语义选择工具（只返回挂载用的选中列表）。"""
        return self.select_tools_with_ranking(
            query, candidates=candidates, max_tools=max_tools,
        ).get("selected", [])

    def select_tools_with_ranking(
        self,
        query: str,
        *,
        candidates: list[dict[str, object]] | None = None,
        max_tools: int = 5,
        near_miss_limit: int = 6,
        required_capabilities: list[str] | None = None,
    ) -> dict[str, list[dict[str, str]]]:
        """选择工具，并额外返回「近失候选」（语义排名紧随其后但未挂载的工具）。

        为什么要披露近失候选：只挂载 top-N 时，Agent 看不到"平台还有什么"，
        缺能力时不会申请，而是用通用工具（沙箱/终端）绕远路。近失候选以一行一条
        附在系统提示词里（约百 token），让预算从"硬天花板"变成"软提示"。

        Args:
            required_capabilities: 指挥官声明的**必备能力**（如时效查询的
                `["web_search"]`）。命中的候选**免于向量缩窄**并保证进入
                selected——这是「指挥官定契约、工具层执行契约」的落地口
                （2026-12-05 修：此前该参数在 `build_tool_subset` 签名处就断了）。

        Returns:
            {"selected": [...挂载用...], "near_miss": [...仅披露...]}
        """
        """根据查询语义选择最相关的工具（方案A：关键词优先 + LLM 兜底）。

        Args:
            query: 用户查询文本
            candidates: 工具候选列表（来自 ToolCandidateCollector），若为 None 则自动收集 builtin
            max_tools: 最多选择的工具数量

        Returns:
            工具列表，每个元素包含 source_type, provider_id, tool_name, reason, match_type
            - match_type: "keyword"（关键词命中）或 "llm"（LLM 语义选择）
        """
        if not query or not query.strip():
            return {"selected": [], "near_miss": []}

        normalized_query = query.strip()
        normalized_lower = normalized_query.lower()

        # 1. 规范化候选列表（全 source_type，不再过滤 builtin）
        all_candidates = self._normalize_candidates(candidates)
        if not all_candidates:
            return {"selected": [], "near_miss": []}

        # 1.1 查询意图过滤：自我指涉记忆查询不挂载知识库/文件中心。
        # 否则「你记得我在做抄经视频吗」会被「项目/视频」带进全库检索，
        # 老账号几十秒拿不到答案，用户也无法确认/纠正记忆。
        filtered_candidates = filter_tools_for_query_intent(normalized_query, all_candidates)
        if len(filtered_candidates) != len(all_candidates):
            logger.info(
                "ToolSelector 自我指涉查询排除知识库/文件工具 query=%s excluded=%d",
                normalized_query[:50], len(all_candidates) - len(filtered_candidates),
            )
            all_candidates = filtered_candidates
            if not all_candidates:
                return {"selected": [], "near_miss": []}

        # 2. 关键词快通道：优先匹配 task_keywords + tool_name + description 子串
        keyword_hits = self._fast_keyword_match(normalized_lower, all_candidates, max_tools=max_tools)
        # 强弱分离：task_keywords / tool_name 命中是高精度（强）；description 子串是宽松兜底（弱）。
        # 为什么必须区分：弱命中若占满 max_tools 会**完全跳过 LLM 语义兜底**
        # （实测 max_tools=3、查询「天气查询后整理成交付材料」→ 两个天气工具被弱/强关键词占位，
        # 语义通道只剩 1 个名额且补的是 web_search，真正的文档工具被挤掉）。
        strong_hits = [h for h in keyword_hits if h.get("reason") != "description_substring_hit"]
        weak_hits = [h for h in keyword_hits if h.get("reason") == "description_substring_hit"]

        if strong_hits:
            if len(strong_hits) >= max_tools:
                logger.info(
                    "ToolSelector 关键词快通道命中已满 query=%s hits=%d",
                    normalized_query[:50], len(strong_hits),
                )
                ordered = self._prioritize_native_tools(strong_hits)
                return self._finalize_selection(
                    ordered, max_tools, near_miss_limit,
                    query=normalized_query, all_candidates=all_candidates,
                    required_capabilities=required_capabilities,
                )

            logger.info(
                "ToolSelector 关键词快通道部分命中 query=%s strong=%d weak=%d，补充 LLM 选择",
                normalized_query[:50], len(strong_hits), len(weak_hits),
            )
            llm_selected = self._select_with_llm(
                normalized_query, all_candidates,
                max_tools=max_tools + max(0, near_miss_limit),
                exclude_keys={self._candidate_key(h) for h in keyword_hits},
                required_capabilities=required_capabilities,
            )
            merged = list(strong_hits) + list(llm_selected) + list(weak_hits)
            return self._finalize_selection(
                self._prioritize_native_tools(merged), max_tools, near_miss_limit,
                query=normalized_query, all_candidates=all_candidates,
                required_capabilities=required_capabilities,
            )

        if weak_hits:
            logger.info(
                "ToolSelector 仅宽松关键词命中 query=%s weak=%d，LLM 语义选择优先",
                normalized_query[:50], len(weak_hits),
            )
            llm_selected = self._select_with_llm(
                normalized_query, all_candidates,
                max_tools=max_tools + max(0, near_miss_limit),
                exclude_keys={self._candidate_key(h) for h in keyword_hits},
                required_capabilities=required_capabilities,
            )
            merged = list(llm_selected) + list(weak_hits)
            return self._finalize_selection(
                self._prioritize_native_tools(merged), max_tools, near_miss_limit,
                query=normalized_query, all_candidates=all_candidates,
                required_capabilities=required_capabilities,
            )

        # 3. 关键词完全未命中，走 LLM 语义兜底（覆盖全 source_type）
        logger.info(
            "ToolSelector 关键词快通道未命中 query=%s，进入 LLM 语义选择",
            normalized_query[:50],
        )
        selected = self._select_with_llm(
            normalized_query, all_candidates,
            max_tools=max_tools + max(0, near_miss_limit),
            required_capabilities=required_capabilities,
        )
        return self._finalize_selection(
            self._prioritize_native_tools(selected), max_tools, near_miss_limit,
            query=normalized_query, all_candidates=all_candidates,
            required_capabilities=required_capabilities,
        )

    def _finalize_selection(
        self,
        hits: list[dict[str, str]],
        max_tools: int,
        near_miss_limit: int,
        *,
        query: str,
        all_candidates: list[dict[str, object]],
        required_capabilities: list[str] | None = None,
    ) -> dict[str, list[dict[str, str]]]:
        """最终切分（单一收口）：必备能力工具前置 + 挂载/近失分段。

        为什么收口在最后而不是塞进上面 4 条返回分支：分支内各加一次判断就是
        4 份重复逻辑，后续改口径必然漏一处（本仓库历史高发）。
        """
        hits = self._ensure_retrieval_tool(
            hits, query=query, all_candidates=all_candidates,
            required_capabilities=required_capabilities,
        )
        return self._split_selection(hits, max_tools, near_miss_limit)

    def _ensure_retrieval_tool(
        self,
        hits: list[dict[str, str]],
        *,
        query: str,
        all_candidates: list[dict[str, object]],
        required_capabilities: list[str] | None = None,
    ) -> list[dict[str, str]]:
        """必备能力工具 / 时效检索工具必须挂载并排在最前（2026-12-05）。

        ## 两条判定来源（优先级从高到低）

        1. **指挥官声明的 `required_capabilities`**（契约优先）：这是路由层的
           明确意图，工具层必须执行。例如时效查询的 `["web_search"]`。
        2. **`classify_freshness(query)`**（隐含意图）：用户没被路由层识别为
           时效查询、但句子本身明显要实时信息时，仍兜底前置检索工具。

        两者都收敛到本方法，输出同一个结果形状（`match_type` 区分来源）。
        契约路径命中时记为 `match_type="required_capability"`，
        兜底路径记为 `"freshness"`，便于观测「正常通道 vs 安全网」的占比。

        ## 断的是什么

        `internal/core/agent/freshness_policy.classify_freshness()` 是
        「这条查询是否需要实时信息」的**单一权威**；路由层（Conductor
        `_live_info_plan`）已用它强制 `required_capabilities=["web_search"]`。
        但工具挂载层完全没消费它，于是路由层说「必须联网」，工具层只按
        task_keywords 碰运气：

        - 「看看今天的热搜」→ 关键词未命中（web_search 的关键词表里有「新闻」
          没有「热搜」），LLM 语义通道返回 `[]` → 一个检索工具都没挂；
        - 「今天上海天气怎么样」→ LLM 选了 `web_extract` / `browser_action`
          （只能打开**已知 URL**，不能搜索）→ Agent 无从下手。

        结果 Agent 要么用训练知识冒充实时信息，要么绕远路。

        ## 为什么前置而不是"选得不够就补"

        名额有限时排在后面的检索工具会被近失切掉；而用户明确问实时信息时，
        搜索工具就是**主工具**，不该给别的工具让位。

        判定权威仍是 `classify_freshness`（不在此新写关键词表）；
        `_RETRIEVAL_TOOL_NAMES` 只回答「该能力由哪个工具提供」，与 Conductor 的
        `required_capabilities=["web_search"]` 对齐。
        """
        try:
            from internal.core.agent.freshness_policy import classify_freshness

            decision = classify_freshness(query)
        except Exception:
            logger.debug("时效性判定失败，跳过检索工具前置", exc_info=True)
            decision = None

        # ⚠️ 用户明确拒绝联网时**无条件**摘除（优先于必备能力）：
        # 这是用户指令，高过任何路由层契约。关键词通道会把「不用搜索」里的
        # 「搜索」当命中（实测），与用户意图正好相反，必须在这里纠正。
        if decision is not None and decision.opted_out_search:
            kept = [
                h for h in hits
                if str(h.get("tool_name") or "") not in _RETRIEVAL_TOOL_NAMES
            ]
            if len(kept) != len(hits):
                logger.info(
                    "用户明确拒绝联网，摘除检索工具 query=%s", str(query or "")[:50]
                )
            return kept

        # ── 路径 1：指挥官声明的必备能力（契约优先）───────────────────
        if required_capabilities:
            pinned = self._pin_required_capabilities(
                hits, all_candidates, required_capabilities
            )
            if pinned is not None:
                return pinned

        # ── 路径 2：时效性兜底（隐含意图）─────────────────────────────
        if decision is None or not decision.requires_live_info:
            return hits

        # 已在选中/近失列表里 → 只把它拎到最前（保留原 reason，便于观测来源）
        retrieval = [
            h for h in hits if str(h.get("tool_name") or "") in _RETRIEVAL_TOOL_NAMES
        ]
        if retrieval:
            others = [
                h for h in hits
                if str(h.get("tool_name") or "") not in _RETRIEVAL_TOOL_NAMES
            ]
            return retrieval + others

        # 完全没被选中 → 从候选池强制取一个（不依赖关键词/LLM 是否看好它）
        for cand in all_candidates:
            name = str(cand.get("tool_name") or "")
            if name not in _RETRIEVAL_TOOL_NAMES:
                continue
            forced = {
                "source_type": str(cand.get("source_type", "")),
                "provider_id": str(cand.get("provider_id", "")),
                "tool_name": name,
                "reason": f"freshness_forced:{decision.category or decision.reason}",
                "match_type": "freshness",
                "executor_type": str(cand.get("executor_type", "") or ""),
                    # 用户私有技能判据：_prioritize_native_tools 据此决定是否降权
                    "owner_account_id": str(cand.get("owner_account_id") or ""),
            }
            logger.info(
                "时效性查询确定性挂载检索工具 query=%s tool=%s reason=%s",
                str(query or "")[:50], name, decision.reason,
            )
            return [forced] + list(hits)

        # 候选池里没有检索工具（租户未配置搜索供应商）：安静降级，不抛错
        logger.info(
            "时效性查询但候选池无检索工具，按原选择继续 query=%s", str(query or "")[:50]
        )
        return hits

    def _pin_required_capabilities(
        self,
        hits: list[dict[str, str]],
        all_candidates: list[dict[str, object]],
        required_capabilities: list[str],
    ) -> list[dict[str, str]] | None:
        """把**指挥官声明的必备能力**对应工具钉在最前（契约执行）。

        ## 为什么需要（断链修复 2026-12-05）

        `ConductorService._live_info_plan()` 写死
        `required_capabilities=["web_search"]`，该值进入
        `RoutingDecision.agent_subset["selected_agents"][0]`，但
        `build_tool_subset()` 签名不接收它——**契约在路由层与装配层之间断了**。
        工具层于是只能靠关键词/向量碰运气，或者靠 `classify_freshness` 兜底。

        现在契约接上了：命中必备能力的工具**无条件**进入 selected 且排最前。

        ## 返回值语义

        - `None`：必备能力在候选池里**一个都没有**（如租户未配搜索供应商）→
          调用方继续走时效性兜底，给用户一个可用的替代路径（如 `browser_action`）
        - `list`：已处理完毕，直接作为最终顺序返回

        ## 为什么钉最前而不是"补到末尾"

        名额有限（simple 档 `max_tool_count=3`）时排在后面会被近失切掉；
        而指挥官说「必须有它」时，它就是**主工具**，不该给别的工具让位。
        """
        matched = self._match_required_capabilities(all_candidates, required_capabilities)
        if not matched:
            return None

        matched_names = {
            str(c.get("tool_name") or c.get("name") or "") for c in matched
        } - {""}
        if not matched_names:
            return None

        # 已在 hits 里的（关键词/LLM 已选中）→ 提位并保留其原始 reason
        pinned = [h for h in hits if str(h.get("tool_name") or "") in matched_names]
        others = [h for h in hits if str(h.get("tool_name") or "") not in matched_names]

        # hits 里没有但候选池里有的必备工具 → 从候选池补进（不管关键词/LLM 看法）
        present = {str(h.get("tool_name") or "") for h in pinned}
        for cand in matched:
            name = str(cand.get("tool_name") or cand.get("name") or "")
            if not name or name in present:
                continue
            pinned.append({
                "source_type": str(cand.get("source_type", "")),
                "provider_id": str(cand.get("provider_id", "")),
                "tool_name": name,
                "reason": (
                    "required_capability:"
                    + ",".join(str(c) for c in required_capabilities)
                ),
                "match_type": "required_capability",
                "executor_type": str(cand.get("executor_type", "") or ""),
                    # 用户私有技能判据：_prioritize_native_tools 据此决定是否降权
                    "owner_account_id": str(cand.get("owner_account_id") or ""),
            })
            present.add(name)

        logger.info(
            "必备能力确定性钉位 required=%s pinned=%s",
            list(required_capabilities), sorted(present),
        )
        return pinned + others

    # ------------------------------------------------------------------
    # 关键词快通道
    # ------------------------------------------------------------------

    def _fast_keyword_match(
        self,
        query_lower: str,
        candidates: list[dict[str, object]],
        *,
        max_tools: int = 5,
    ) -> list[dict[str, str]]:
        """关键词快速匹配：零成本，毫秒级。

        匹配优先级（从高到低，**顺序即权威**）：
        1. tool_name 直接出现在 query 中（如 query="os_terminal 帮我执行…"）
        2. task_keywords 精确包含（用户显式配置的关键词）
        3. description 子串匹配（最宽松，仅兜底）

        ## 为什么 tool_name 必须早于 task_keywords（2026-12-09 修）

        此前提名与泛化词同权、且 task_keywords 先跑，导致「精确点名」被
        「泛化词命中」抢先标记。实测 `request_more_tools` 的申请描述

            "os_terminal 在用户电脑上执行 CMD/GitBash 命令，统计磁盘目录文件数量"

        返回 `os_terminal: keyword_hit:cmd`（而不是 `tool_name_hit`），同时把
        `github-auth` / `llama-cpp` / `ascii-video` 一起拉进来——这三个技能的
        task_keywords 都含泛化的 `terminal`（它们确实要在终端跑东西）。
        结果申请 os_terminal 时授了一堆无关技能（另一条样本表现为授成 os_elevated）。

        模型明确写出工具名是最强的意图信号，必须压过泛化关键词。

        Args:
            query_lower: 已小写化的查询文本
            candidates: 规范化后的候选列表
            max_tools: 最多返回数量

        Returns:
            命中的工具列表，每个元素含 match_type="keyword"
        """
        if len(query_lower) < _MIN_QUERY_LEN_FOR_KEYWORD:
            return []

        hits: list[dict[str, str]] = []
        seen_keys: set[str] = set()

        # 关键词在候选池内的出现次数（document frequency）：用于「稀有度」排序。
        # 泛化词（如「视频」被多个外部生成工具共享）df 高 → 具体度低；专用词（如「字幕」
        # 只属于字幕工具）df 低 → 具体度高。见 _rank_keyword_hits。
        keyword_df: dict[str, int] = {}
        for cand in candidates:
            kws = cand.get("task_keywords") or []
            if not isinstance(kws, list):
                continue
            for kw in {str(k).lower() for k in kws if isinstance(k, str) and len(k) >= 2}:
                keyword_df[kw] = keyword_df.get(kw, 0) + 1

        # Pass 0（最高优先级）: tool_name 直接出现在 query 中。
        # 必须早于 task_keywords —— 精确点名不能被泛化词抢先标记。
        for cand in candidates:
            tool_name = str(cand.get("tool_name", "")).strip()
            if len(tool_name) < _MIN_TOOL_NAME_LEN_FOR_SUBSTRING:
                continue
            if tool_name.lower() in query_lower:
                key = self._candidate_key(cand)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                hits.append({
                    "source_type": str(cand.get("source_type", "")),
                    "provider_id": str(cand.get("provider_id", "")),
                    "tool_name": tool_name,
                    "reason": f"tool_name_hit:{tool_name}",
                    "match_type": "keyword",
                    "executor_type": str(cand.get("executor_type", "") or ""),
                    # 用户私有技能判据：_prioritize_native_tools 据此决定是否降权
                    "owner_account_id": str(cand.get("owner_account_id") or ""),
                    # 工具名命中：具体度按名字长度（通常最长，自然排最前）
                    "_kw_len": len(tool_name),
                })

        # Pass 1: task_keywords 精确匹配
        for cand in candidates:
            task_keywords = cand.get("task_keywords") or []
            if not isinstance(task_keywords, list):
                continue
            for kw in task_keywords:
                if not isinstance(kw, str) or len(kw) < 2:
                    continue
                if not self._keyword_hits_query(kw, query_lower):
                    continue
                key = self._candidate_key(cand)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                hits.append({
                    "source_type": str(cand.get("source_type", "")),
                    "provider_id": str(cand.get("provider_id", "")),
                    "tool_name": str(cand.get("tool_name", "")),
                    "reason": f"keyword_hit:{kw}",
                    "match_type": "keyword",
                    "executor_type": str(cand.get("executor_type", "") or ""),
                    # 用户私有技能判据：_prioritize_native_tools 据此决定是否降权
                    "owner_account_id": str(cand.get("owner_account_id") or ""),
                    # 具体度：命中关键词的长度 + 池内稀有度（见 _rank_keyword_hits）
                    "_kw_len": len(kw),
                    "_kw": kw.lower(),
                })
                break  # 同一工具只命中一次

        # Pass 3: description 子串匹配（最宽松，仅当查询足够长时启用）
        if len(query_lower) >= _MIN_DESC_SUBSTRING_LEN:
            for cand in candidates:
                desc = str(cand.get("description", "")).strip().lower()
                if not desc or len(desc) < _MIN_DESC_SUBSTRING_LEN:
                    continue
                # 查询的关键子串出现在 description 中
                # 取查询的前 8 个字符作为匹配窗口（避免整句匹配失败）
                match_window = query_lower[: min(len(query_lower), 12)]
                if len(match_window) >= _MIN_DESC_SUBSTRING_LEN and match_window in desc:
                    key = self._candidate_key(cand)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    hits.append({
                        "source_type": str(cand.get("source_type", "")),
                        "provider_id": str(cand.get("provider_id", "")),
                        "tool_name": str(cand.get("tool_name", "")),
                        "reason": "description_substring_hit",
                        "match_type": "keyword",
                        "_kw_len": 1,  # 描述兜底命中：最低具体度
                    })

        return self._rank_keyword_hits(hits, max_tools=max_tools, keyword_df=keyword_df)

    @staticmethod
    def _rank_keyword_hits(
        hits: list[dict[str, str]], *, max_tools: int, keyword_df: dict[str, int] | None = None
    ) -> list[dict[str, str]]:
        """关键词命中按**具体度**排序后截断（同一工具去重已在收集阶段完成）。

        为什么必须排序而不是「先到先得」：关键词通道此前一旦凑满 `max_tools` 就返回，
        而候选池顺序与语义无关——泛化关键词（如外部 AI 生成工具的「视频」）会先占满名额，
        把真正的专用工具挤出去。实测（2026-10-13）：「帮我剪一条短视频并配上字幕」选出的
        全是 atlascloud_*（文生视频）与 youtube_search，`video_subtitle` 的「字幕」明明命中
        却进不来 → 小钰拿不到剪辑工具、连按需申请也被同一逻辑挡住，最终无法出片。
        现按「命中关键词长度」降序（越长越具体），同长度再按**池内稀有度**（df 越小越具体，
        IDF 思路）：泛化词「视频」被多个外部生成工具共享，不该挤掉只属于字幕工具的「字幕」。
        """
        ordered = sorted(
            hits,
            key=lambda item: (
                -int(item.get("_kw_len") or 0),
                keyword_df.get(str(item.get("_kw") or ""), 0),
            ),
        )
        limit = min(max_tools, _MAX_KEYWORD_HITS)
        result = []
        for item in ordered[:limit]:
            cleaned = dict(item)
            cleaned.pop("_kw_len", None)
            cleaned.pop("_kw", None)
            result.append(cleaned)
        return result

    @staticmethod
    def _prioritize_native_tools(hits: list[dict[str, str]]) -> list[dict[str, str]]:
        """同能力时让**原生工具**排在提示词型技能之前（稳定排序，不打乱各自内部顺序）。

        为什么：`executor_type=prompt` 的技能没有真实执行体，本质是"教模型自己写脚本"，
        模型照做就落到沙箱/本机命令（实测：说「导出成 Word」命中 docx 提示词技能，
        Agent 于是用 execute_code 绕远路，而平台其实有原生 export_document）。
        原生工具（builtin/api_tool/mcp/workflow/cli）与可执行型技能（scf）保持在前。

        ## 用户私有技能不降权（2026-12-09 修）

        降权的理由是「有原生工具能干同样的事，别走教程」。但**用户自己沉淀的资产**
        （如 `style__*` 内容风格技能）没有等价原生工具——它是参数与风格的唯一来源，
        排在最后会直接掉出 selected（实测：风格技能在关键词通道排第 1，重排后落到
        near_miss → 加载器不装配 → 模型拿不到，只能去搜画像文档）。

        判据用 `owner_account_id` 非空（用户私有）而非 skill 名猜：
        平台教程类（owner 为空）仍降权，用户资产保序。
        """

        def _rank(item: dict[str, str]) -> int:
            if str(item.get("source_type", "")).lower() != "skill":
                return 0
            if str(item.get("executor_type", "")).lower() == "prompt":
                # 用户私有 prompt 技能（owner 非空）不降权：它是用户资产而非平台教程
                if str(item.get("owner_account_id") or "").strip():
                    return 0
                return 2
            return 1

        return sorted(hits, key=_rank)

    @staticmethod
    def _split_selection(
        hits: list[dict[str, str]],
        max_tools: int,
        near_miss_limit: int,
    ) -> dict[str, list[dict[str, str]]]:
        """按预算切分为「挂载用」与「仅披露」两段（近失候选带 near_miss 标记）。"""
        limit = max(0, int(max_tools))
        selected = list(hits[:limit])
        remainder = list(hits[limit:limit + max(0, int(near_miss_limit))])
        near_miss = [
            {**item, "match_type": "near_miss"} for item in remainder
        ]
        return {"selected": selected, "near_miss": near_miss}

    @staticmethod
    def _keyword_hits_query(keyword: str, query_lower: str) -> bool:
        """关键词是否命中查询（**中文用子串、英文用词边界**）。

        ## 为什么英文必须加词边界（2026-12-05 实测事故）

        「帮我查一下最新的 iPhone 价格」召回了 3 个无关工具：

        | 工具 | 命中关键词 | 机制 |
        |---|---|---|
        | `ip_lookup` | `IP` | `ip` ⊂ `iPhone` |
        | `imessage` | `phone` | `phone` ⊂ `iPhone` |
        | `findmy` | `iphone` | 字面命中但能力不同（定位 vs 查价格） |

        `IP` 只有 2 个字母，裸子串几乎命中任何含该组合的词
        （`iPhone`/`ship`/`clip`/`skip` 全中）。

        ## 为什么中文继续用子串

        中文没有词边界概念，且中文子串匹配**就是正确做法**：
        「记笔记」⊂「帮我记笔记一下」是真实语义命中。给中文加边界会
        直接把有效召回挡掉。

        ## 判定口径

        关键词是**纯 ASCII**（字母/数字/空格/连字符）时按词边界；
        含任何非 ASCII（汉字等）时按子串。
        """
        kw = str(keyword or "").strip().lower()
        if not kw:
            return False
        is_ascii = all(ord(ch) < 128 for ch in kw)
        if not is_ascii:
            return kw in query_lower
        # 英文：前后必须是词边界（非字母数字），避免 ip ⊂ iPhone
        pattern = r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"
        return re.search(pattern, query_lower) is not None

    @staticmethod
    def _candidate_key(cand: dict[str, object]) -> str:
        """生成候选唯一键，用于去重。"""
        return f"{cand.get('source_type', '')}:{cand.get('provider_id', '')}:{cand.get('tool_name', '')}"

    # ------------------------------------------------------------------
    # LLM 语义兜底
    # ------------------------------------------------------------------

    def _select_with_llm(
        self,
        query: str,
        candidates: list[dict[str, object]],
        *,
        max_tools: int = 5,
        exclude_keys: set[str] | None = None,
        required_capabilities: list[str] | None = None,
    ) -> list[dict[str, str]]:
        """LLM 语义选择：覆盖全 source_type。

        Args:
            query: 用户查询文本
            candidates: 规范化后的候选列表
            max_tools: 最多返回数量
            exclude_keys: 已被关键词命中的工具 key 集合，LLM 不再重复选择
        """
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        # 过滤掉已命中的候选
        exclude = exclude_keys or set()
        llm_candidates = [
            c for c in candidates
            if self._candidate_key(c) not in exclude
        ]
        if not llm_candidates:
            return []

        # 向量召回通道：缩窄 LLM 候选集（fail-open，不可用时原样返回全量）。
        # required_capabilities 透传：必备能力对应的工具免于缩窄，
        # 否则指挥官说「必须有 web_search」也救不回被余弦相似度砍掉的它。
        llm_candidates = self._narrow_candidates_by_vector(
            query, llm_candidates, required_capabilities=required_capabilities,
        )

        # 构造工具列表文本（全 source_type）
        tools_text = self._format_tools_for_llm(llm_candidates)
        if not tools_text:
            return []

        try:
            llm = self._get_selector_llm()
            if llm is None:
                logger.warning("工具选择器 LLM 不可用，跳过 LLM 工具选择")
                return []

            messages = [
                SystemMessage(content=SystemPromptLibraryService().get_prompt_or_default("tool_selector_prompt").format(max_tools=max_tools)),
                HumanMessage(content=f"## 用户查询\n{query}\n\n## 可用工具列表\n{tools_text}\n\n{SystemPromptLibraryService().get_prompt_or_default('tool_selector_output_instruction')}"),
            ]

            # 使用 probe 监控 LLM 活性，避免死机
            response_text = self._invoke_with_probe(llm, messages)
            if not response_text:
                return []

            # 解析 LLM 输出
            selected = self._parse_selection(response_text, llm_candidates, max_tools)
            logger.info(
                "LLM 工具选择完成 query=%s selected=%s",
                query[:50], [t.get("tool_name") for t in selected],
            )
            return selected

        except Exception:
            logger.warning("LLM 工具选择失败，返回空列表", exc_info=True)
            return []

    # ------------------------------------------------------------------
    # 向量召回通道（2026-10-15）
    # ------------------------------------------------------------------

    def _narrow_candidates_by_vector(
        self,
        query: str,
        candidates: list[dict[str, object]],
        *,
        required_capabilities: list[str] | None = None,
        top_k: int | None = None,
    ) -> list[dict[str, object]]:
        """向量粗召回：把 LLM 候选缩到 top-K（未启用/失败时原样返回，fail-open）。

        为什么在 LLM 选择前缩窄：全量候选（当前 ~261）进 LLM prompt 既贵又稀释
        注意力；向量按语义相似度取出 top-K 后，LLM 在更小的集合里精挑——选择更准、
        成本更低。缩窄只影响「LLM 看到的候选」，关键词通道与最终挂载不受影响；
        若缩窄导致漏召回，管理员可在 admin 调大 top_k 或关闭该通道。

        ## 三个收口（2026-12-05，修「web_search 被挤出」根因）

        **1. 必备能力免缩窄**（`required_capabilities`）

        指挥官已声明「这个任务必须有 web_search」时，它不该再参与 261 个候选的
        余弦竞争。实测：「今天上海天气怎么样」时 `web_search` 相似度 0.4339，
        排第 115/261，被 top_k=80 砍掉；而指挥官早就说了必须有它——
        契约断在 `build_tool_subset` 签名（不接收该参数）。

        **2. 来源配额**（`_SOURCE_QUOTA_RATIO`）

        实测 top80 的来源分布：`mcp 36 + skill 28 + builtin 16`。
        第三方工具占掉 60%+ 名额，builtin 只剩 16~23 个位子，
        而 `web_search` 在 builtin 内部排第 19/42——第一个查询勉强能进，
        第二个直接被砍。配额保证每种来源都有发言权。

        **3. 未用满的配额回流**

        小来源（如只有 1 个 knowledge 候选）用不完配额时，剩余名额回流给
        其他来源，避免「按比例分配」变成「按比例浪费」。
        """
        enabled, configured_top_k = _get_vector_recall_settings()
        if top_k is None:
            top_k = configured_top_k
        if not enabled or top_k <= 0:
            return candidates
        if len(candidates) <= top_k:
            # 候选已经少于目标 → 无需缩窄（但必备能力无需处理，它们本来就在）
            return candidates
        # ⚠️ 缩窄幅度太小就别做：向量缩窄的成本是**全量候选的 embedding 计算**
        # （实测 83 个候选 = 6.27s），若只砍掉寥寥几个候选，纯属净亏损。
        # 实测（2026-11-30 生产）：候选 83、top_k=80 → 花 6.27s 只从 83 筛到 80，
        # 而后续 LLM 选择也就 7.76s——等于白扔一半时间。
        # top_k=80 是「候选 285 个」时代按 golden 集曲线定的（见 DEFAULT_CONFIGS 注释），
        # 候选数下降后这个阈值就不再有缩窄意义了。
        #
        # 判据：能砍掉的比例 ≥ 20% 才值得做（按比例而非绝对数——绝对值下限会让
        # 小规模候选集永远跳过，但那恰恰是 embedding 最便宜、也没必要做的时候；
        # 反过来 5 个里砍 3 个这种高比例场景仍应执行）。
        removable = len(candidates) - top_k
        if removable < len(candidates) * 0.2:
            logger.info(
                "ToolSelector 跳过向量缩窄（收益不足）：candidates=%d top_k=%d 仅可砍 %d 个",
                len(candidates),
                top_k,
                removable,
            )
            return candidates

        embeddings = self._get_cached_embeddings()
        if embeddings is None:
            return candidates

        try:
            candidate_vectors = embeddings.embed_documents(
                [self._candidate_embedding_text(c) for c in candidates]
            )
            query_vector = embeddings.embed_query(query)
            scored = sorted(
                zip(candidates, candidate_vectors),
                key=lambda item: self._cosine_similarity(query_vector, item[1]),
                reverse=True,
            )
            narrowed = self._allocate_by_source_quota(scored, top_k)
            # 必备能力最后强制并入（即便配额内也没轮到它）
            narrowed = self._ensure_required_capabilities_present(
                narrowed, scored, required_capabilities
            )
            logger.info(
                "ToolSelector 向量召回缩窄候选 query=%s candidates=%d->%d"
                " required_caps=%s",
                str(query or "")[:50], len(candidates), len(narrowed),
                list(required_capabilities or []),
            )
            return narrowed
        except Exception:
            logger.warning("ToolSelector 向量召回失败，回退全量候选", exc_info=True)
            return candidates

    @staticmethod
    def _candidate_source_type(candidate: dict[str, object]) -> str:
        return str(candidate.get("source_type") or "unknown")

    def _allocate_by_source_quota(
        self,
        scored: list[tuple[dict[str, object], Any]],
        top_k: int,
    ) -> list[dict[str, object]]:
        """按来源配额从已按相似度降序的候选里取名额（未用满的配额回流）。

        ## 为什么必须按来源配额（2026-12-05 实测）

        | 查询 | top80 里 mcp | skill | builtin |
        |---|---|---|---|
        | 看看今天的热搜 | 36 | 28 | **16** |
        | 今天上海天气怎么样 | 28 | 29 | **23** |

        全局取前 K 时，数量多且描述泛化的第三方工具会占满名额，
        内置工具（80 个）只拿到 16~23 个位子。而 `web_search` 在 builtin
        内部排第 19/42 → 第二个查询直接被砍，搜索能力不可用。

        ## 配额口径

        `_SOURCE_QUOTA_RATIO` 给出各来源的**名额比例**；按「该来源在候选池里的
        实际条数 × 比例」算配额，但**每个来源至少 1 个**（不能因为池大就完全饿死）。
        未用满的配额按「剩余候选的相似度」回流，保证总名额尽量填满 top_k。
        """
        from collections import defaultdict

        if top_k <= 0 or not scored:
            return []

        groups: dict[str, list[dict[str, object]]] = defaultdict(list)
        for candidate, _vector in scored:
            groups[self._candidate_source_type(candidate)].append(candidate)

        selected: list[dict[str, object]] = []
        used: set[str] = set()   # 用对象 id 去重（候选可能同名字段重复）
        quotas: dict[str, int] = {}
        for source_type, items in groups.items():
            ratio = _SOURCE_QUOTA_RATIO.get(source_type, _SOURCE_QUOTA_DEFAULT_RATIO)
            quota = max(1, int(round(top_k * ratio)))
            quotas[source_type] = quota
            take = items[:quota]
            for item in take:
                used.add(str(id(item)))
                selected.append(item)

        # 未用满的配额回流：按原始相似度顺序补齐（跳过已选）
        if len(selected) < top_k:
            for candidate, _vector in scored:
                if len(selected) >= top_k:
                    break
                if str(id(candidate)) in used:
                    continue
                used.add(str(id(candidate)))
                selected.append(candidate)

        # 回到相似度序（配额只决定「谁入选」，不改变 LLM 看到的排序口径）
        order = {str(id(candidate)): rank for rank, (candidate, _) in enumerate(scored)}
        selected.sort(key=lambda c: order.get(str(id(c)), 0))
        logger.info(
            "ToolSelector 来源配额分配 top_k=%d quotas=%s 实际=%s",
            top_k, quotas,
            {k: sum(1 for c in selected if self._candidate_source_type(c) == k)
             for k in groups},
        )
        return selected

    def _ensure_required_capabilities_present(
        self,
        narrowed: list[dict[str, object]],
        scored: list[tuple[dict[str, object], Any]],
        required_capabilities: list[str] | None,
    ) -> list[dict[str, object]]:
        """把必备能力对应的候选强制并入缩窄结果（已在其中则不动）。

        这是 ③「接上 required_capabilities 契约」的落地点：指挥官声明
        「必须有 web_search」后，它就**不再参与余弦竞争**，直接被保送到
        LLM 可见候选里。
        """
        if not required_capabilities:
            return narrowed
        present_ids = {str(id(c)) for c in narrowed}
        present_names = {str(c.get("tool_name") or "") for c in narrowed}
        for candidate, _vector in scored:
            name = str(candidate.get("tool_name") or "")
            if not name or name in present_names:
                continue
            if not self._candidate_matches_capabilities(candidate, required_capabilities):
                continue
            if str(id(candidate)) in present_ids:
                continue
            logger.info(
                "ToolSelector 必备能力保送进候选 tool=%s required=%s",
                name, list(required_capabilities),
            )
            narrowed = [candidate] + narrowed
            present_ids.add(str(id(candidate)))
            present_names.add(name)
        return narrowed

    def _match_required_capabilities(
        self,
        candidates: list[dict[str, object]],
        required_capabilities: list[str] | None,
    ) -> list[dict[str, object]]:
        """筛选出满足必备能力的候选（供上面保送与外部诊断复用）。"""
        if not required_capabilities:
            return []
        return [
            c for c in candidates
            if self._candidate_matches_capabilities(c, required_capabilities)
        ]

    @staticmethod
    def _candidate_matches_capabilities(
        candidate: dict[str, object],
        required_capabilities: list[str],
    ) -> bool:
        """候选是否提供任一必备能力。

        能力标识有两个来源（都认，避免中间层丢字段）：
        - `metadata.capabilities`（builtin 候选在这里写 `[tool.name]`）
        - `task_keywords`（工具/技能自带的关键词）

        刻意**不看 description 子串**：能力声明是结构化契约，
        description 是给人看的文案，用后者匹配会把语义判断变成打地鼠。
        """
        wanted = {str(c).strip().lower() for c in required_capabilities if str(c).strip()}
        if not wanted:
            return False
        metadata = candidate.get("metadata")
        caps: list[str] = []
        if isinstance(metadata, dict):
            caps = [str(c) for c in (metadata.get("capabilities") or []) if c]
        keywords = candidate.get("task_keywords") or []
        if isinstance(keywords, list):
            caps.extend(str(k) for k in keywords if k)
        tool_name = str(candidate.get("tool_name") or candidate.get("name") or "")
        if tool_name:
            caps.append(tool_name)
        return any(str(c).strip().lower() in wanted for c in caps)

    def _get_cached_embeddings(self) -> Any | None:
        """获取带缓存的 embedding 实例。

        来源：DI 注入优先（主链路）→ 容器获取兜底（home_service 等手工构造路径）。
        任一环节不可用返回 None——调用方回退全量候选。
        """
        service = self.embeddings_service
        if service is None:
            try:
                from app.http.module import injector

                from .embeddings_service import EmbeddingsService

                service = injector.get(EmbeddingsService)
            except Exception:
                logger.debug("ToolSelector embedding 服务不可用，向量召回跳过", exc_info=True)
                return None
        try:
            return service.cache_backed_embeddings
        except Exception:
            logger.warning("ToolSelector 构建缓存 embedding 失败，向量召回跳过", exc_info=True)
            return None

    @staticmethod
    def _candidate_embedding_text(candidate: dict[str, object]) -> str:
        """候选的向量化文本（**唯一口径**，向量召回全靠它）。

        2026-12-04 加入能力指纹：此前只向量化 `tool_name + description +
        task_keywords`，而技能包的 description 是技术语言
        （"Notion API + ntn CLI: pages, databases..."）——用户问
        「帮我把这些整理成笔记」时，语义距离依然很远。

        指纹的 `positioning` 与 `capabilities` 是**用户视角的白话**，
        正是语义匹配该对齐的口径。`boundaries` 不进向量（它是排除条件，
        放进向量反而会让"发邮件"这类不该命中的查询产生相似度）。
        """
        parts: list[str] = []

        fingerprint = candidate.get("fingerprint")
        if isinstance(fingerprint, dict):
            positioning = str(fingerprint.get("positioning") or "").strip()
            if positioning:
                parts.append(positioning)
            capabilities = [
                str(item).strip()
                for item in (fingerprint.get("capabilities") or [])
                if str(item).strip()
            ]
            if capabilities:
                parts.append(" ".join(capabilities))

        keywords = candidate.get("task_keywords") or []
        parts.extend(
            [
                str(candidate.get("tool_name") or ""),
                str(candidate.get("description") or ""),
                " ".join(str(k) for k in keywords if k),
                str(candidate.get("provider_name") or ""),
            ]
        )
        return " ".join(part for part in parts if part).strip()

    @staticmethod
    def _cosine_similarity(left: Any, right: Any) -> float:
        try:
            left_values = [float(v) for v in left]
            right_values = [float(v) for v in right]
            dot = sum(a * b for a, b in zip(left_values, right_values))
            left_norm = math.sqrt(sum(a * a for a in left_values))
            right_norm = math.sqrt(sum(b * b for b in right_values))
            if left_norm <= 0 or right_norm <= 0:
                return 0.0
            return dot / (left_norm * right_norm)
        except Exception:
            return 0.0

    # ------------------------------------------------------------------
    # 候选规范化
    # ------------------------------------------------------------------

    def _normalize_candidates(
        self, candidates: list[dict[str, object]] | None
    ) -> list[dict[str, object]]:
        """规范化候选列表：全 source_type，统一字段名。

        不再过滤 builtin，让 MCP/Skill/Workflow/API 都能进入 LLM 选择。
        当 candidates 为 None 时，自动收集 builtin 工具（向后兼容）。
        """
        if candidates is None:
            # 自动收集 builtin 工具（向后兼容无候选传入的场景）
            if self.builtin_tool_service is None:
                return []
            result = []
            for provider in self.builtin_tool_service.get_builtin_tools():
                for tool in provider.get("tools", []):
                    # builtin 工具的 task_keywords 来自 YAML 配置（ToolEntity.task_keywords）
                    # + tool.name（兜底），与 _collect_builtin_tools 保持一致
                    tool_keywords = list(tool.get("task_keywords") or [])
                    tool_name = tool.get("name", "")
                    if tool_name and tool_name not in tool_keywords:
                        tool_keywords.append(tool_name)
                    result.append({
                        "source_type": "builtin",
                        "provider_id": provider.get("name", ""),
                        "provider_name": provider.get("label") or provider.get("name", ""),
                        "tool_name": tool_name,
                        "description": tool.get("description", ""),
                        "task_keywords": tool_keywords,
                    })
            return result

        # 规范化传入的候选（全 source_type）
        #
        # ⚠️ 这里是**白名单式重建**——新字段必须显式透传，否则会在这一层被静默丢弃。
        # 2026-12-05 事故：`fingerprint` 没加进来，导致技能包的能力指纹
        # （用户视角的 positioning/capabilities）到不了 LLM 提示，
        # 实测「记录一下这个想法」无法召回 notion（LLM 只看到
        # "Notion API + ntn CLI: pages, databases..."这种技术描述）。
        # 自重：本仓库「中间层丢字段」是高频失效模式，新增字段先检查这里。
        normalized = []
        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            source_type = str(cand.get("source_type", ""))
            if not source_type:
                continue
            # 工具名兼容两种形态：原始候选用 `name`，已归一化的用 `tool_name`。
            # **幂等性**（2026-12-05 修）：外部调用方可能先把候选过一遍本函数再传进来
            # （如 `select_tools_with_ranking(candidates=norm)`），而内部还会再归一化一次。
            # 若只读 `name`，第二次会拿到空串 → 所有候选的 tool_name 变 ''，
            # 实测表现为 `SELECTED=['', '']`（选什么都没名字，等于全废）。
            tool_name = str(cand.get("name") or cand.get("tool_name") or "")
            # 以**原始候选为基底**（不再空 dict 白名单重填）：本函数只是字段名归一，
            # 不该顺手丢掉下游要用的字段。历史在此丢过两次：
            #   - 2026-12-05 `fingerprint` 丢失 → 技能指纹到不了 LLM，
            #     用户换个说法就召不回技能；
            #   - 2026-12-09 `executor_type` / `owner_account_id` 丢失
            #     → `_prioritize_native_tools` 把用户私有的风格技能误判成
            #     「平台教程类 prompt 技能」降到末尾，直接掉出 selected；
            #     实测风格技能在关键词通道排第 1，却从未被装配、模型也没拿到过。
            entry: dict[str, object] = dict(cand)
            entry.update(
                {
                    "source_type": source_type,
                    "provider_id": str(cand.get("provider_id", "")),
                    "provider_name": str(cand.get("provider_name", "")),
                    "tool_name": tool_name,
                    "description": str(cand.get("description", "")),
                    "task_keywords": list(cand.get("task_keywords") or []),
                    # 显式归一（缺省时给空串，避免下游 `item.get(...)` 拿到 None 类型歧义）
                    "executor_type": str(cand.get("executor_type") or ""),
                    "owner_account_id": str(cand.get("owner_account_id") or ""),
                }
            )
            # 技能包专有字段（选择器需要，见 _format_tools_for_llm / 排序）
            fingerprint = cand.get("fingerprint")
            if isinstance(fingerprint, dict) and fingerprint:
                entry["fingerprint"] = fingerprint
            executor_type = str(cand.get("executor_type", "") or "")
            if executor_type:
                entry["executor_type"] = executor_type
            category = str(cand.get("category", "") or "")
            if category:
                entry["category"] = category
            normalized.append(entry)
        return normalized

    @staticmethod
    def _format_tools_for_llm(tools: list[dict[str, object]]) -> str:
        """将工具列表格式化为 LLM 可读的文本（含 source_type 信息）。

        **有指纹的候选额外披露 `positioning` / `can` / `cannot`**（2026-12-03）。

        为什么改：此前只给 `description`，而技能包的 description 是技术语言
        （"Notion API + ntn CLI: pages, databases..."）——LLM 无从判断
        「用户说『帮我把这些整理成笔记』该不该选它」。指纹是**用户视角**的
        能力描述，直接决定选择准确率。

        体积控制：`can` 取前 6、`cannot` 取前 3。实测漏选都落在第 4 条之后，
        完整指纹反而稀释注意力。
        """
        if not tools:
            return ""
        lines = []
        for tool in tools:
            payload: dict[str, object] = {
                "source_type": tool.get("source_type", ""),
                "provider_id": tool.get("provider_id", ""),
                "tool_name": tool.get("tool_name", ""),
                "description": tool.get("description", ""),
            }
            fingerprint = tool.get("fingerprint")
            if isinstance(fingerprint, dict):
                positioning = str(fingerprint.get("positioning") or "").strip()
                capabilities = [
                    str(item).strip()
                    for item in (fingerprint.get("capabilities") or [])
                    if str(item).strip()
                ][:6]
                boundaries = [
                    str(item).strip()
                    for item in (fingerprint.get("boundaries") or [])
                    if str(item).strip()
                ][:3]
                if positioning:
                    payload["positioning"] = positioning
                if capabilities:
                    payload["can"] = capabilities
                if boundaries:
                    payload["cannot"] = boundaries
            lines.append(json.dumps(payload, ensure_ascii=False))
        return "\n".join(lines)

    def _get_selector_llm(self):
        """获取工具选择器使用的 LLM

        优先使用 get_feature_model("tool_selection")，fallback 到 cheap tier。
        """
        if self.language_model_service is None:
            return None
        try:
            if hasattr(self.language_model_service, "get_feature_model"):
                llm = self.language_model_service.get_feature_model("tool_selection")
                if llm is not None:
                    return llm
            if hasattr(self.language_model_service, "get_cheap_chat_model"):
                return self.language_model_service.get_cheap_chat_model()
        except Exception:
            logger.warning("获取工具选择器 LLM 失败", exc_info=True)
        return None

    def _invoke_with_probe(self, llm, messages) -> str:
        """调用 LLM 并监控活性，60s 无 token 产出则终止"""
        try:
            if hasattr(self.language_model_service, "invoke_messages_with_probe"):
                return self.language_model_service.invoke_messages_with_probe(
                    llm, messages, timeout_seconds=60,
                )
            response = llm.invoke(messages)
            return getattr(response, "content", str(response))
        except Exception:
            logger.warning("LLM invoke 失败", exc_info=True)
            return ""

    @staticmethod
    def _parse_selection(
        response_text: str,
        candidates: list[dict[str, object]],
        max_tools: int,
    ) -> list[dict[str, str]]:
        """解析 LLM 输出，返回选中的工具列表

        只返回候选列表中存在的工具，过滤 LLM 编造的工具名。
        """
        text = response_text.strip()
        start = text.find("[")
        end = text.rfind("]")
        if start == -1 or end == -1 or end <= start:
            return []

        try:
            selected = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            logger.warning("LLM 工具选择输出 JSON 解析失败: %s", text[:200])
            return []

        if not isinstance(selected, list):
            return []

        # 构建候选工具的查找表：(source_type, provider_id, tool_name) -> candidate
        candidate_map: dict[str, dict[str, object]] = {}
        for cand in candidates:
            key = f"{cand.get('source_type', '')}:{cand.get('provider_id', '')}:{cand.get('tool_name', '')}"
            candidate_map[key] = cand

        result: list[dict[str, str]] = []
        seen_keys: set[str] = set()
        for item in selected:
            if not isinstance(item, dict):
                continue
            source_type = str(item.get("source_type", "")).strip()
            provider_id = str(item.get("provider_id", "")).strip()
            tool_name = str(item.get("tool_name", "")).strip()
            if not provider_id or not tool_name:
                continue
            key = f"{source_type}:{provider_id}:{tool_name}"
            if key not in candidate_map:
                continue
            if key in seen_keys:
                continue
            seen_keys.add(key)
            result.append({
                "source_type": source_type,
                "provider_id": provider_id,
                "tool_name": tool_name,
                "reason": str(item.get("reason", "")),
                "match_type": "llm",
                # 技能执行类型随结果透传（原生工具优先排序据此判定）
                "executor_type": str((candidate_map.get(key) or {}).get("executor_type", "") or ""),
            })
            if len(result) >= max_tools:
                break

        return result
