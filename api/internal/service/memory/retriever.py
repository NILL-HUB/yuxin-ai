"""混合检索器（MemoryRetriever）。

融合语义/关键词/图/主题多通道，实现 System 1（Digest 缓存快速路径）与
System 2（TKG 粗召回 + 向量精召回 + Community 主题召回 + 图扩展 +
混合评分 + 早停）的双路架构。

双路架构:
    - System 1: Digest 缓存命中时直接返回，不触发深度搜索
    - System 2: TKG BM25 粗召回 → pgvector 向量精召回 → Community 主题召回
                → SpreadActivation 图扩展 → 混合评分 → 时间衰减 → 早停截断

Community 主题召回（P5 新皮层）:
    巩固阶段的 Community 归纳产出高层主题节点；检索时经 communityFullText
    命中主题，主题本身作为候选、其成员（语义/实体）由图扩展沿
    TOPIC_OF/MEMBER_OF 边拉起，形成「主题→成员」间接证据链。

策略路由（D1 PolicyRouter 接线，2026-10-04）:
    ``route_policy`` 用规则分类（纯规则分类，微秒级、不占对话预算）
    得到意图 → ``select_views`` 视图子集 + ``should_use_system2`` 选路；
    ``retrieve_for_chat`` 是用户侧与 admin 侧**共用的对话召回入口**：
    prefer_deep 时「深检优先、空则摘要兜底」，否则「摘要优先、空则深检」。
    视图子集经 ``RetrievalOptions.view_names`` 下推到四个召回分支
    （TKG 标签谓词 / pgvector memory_type / Community 标签 / 图扩展节点标签），
    不允许任何分支绕过。

机密记忆闸门（2026-10-05 结构化）:
    ``_split_confidential`` 是**唯一**的机密切分点：普通记忆直接注入；机密记忆按
    ``ConfidentialAccess``（对话中明确确认 → 全部放行；确认卡片授权 → id 白名单）
    决定是否注入，未放行的条目以结构化形式回填 ``status["withheld"]``，供上层发
    确认卡片（见 ``internal/entity/memory_recall_entity.py``）。

降级策略:
    - Neo4j 不可用时 TKG 召回返回空列表
    - pgvector 不可用时向量召回返回空列表
    - EmbeddingsService 不可用时向量召回跳过
    - System 1 未命中时自动降级到 System 2
    - 意图分类失败时退化为「不限视图 + 摘要优先」（与接线前行为一致）

设计参考:
    docs/prd/memory-system/02-storage-and-retrieval.md §6.2
    docs/prd/memory-system/03-consolidation-skill-policy-api.md §9.1
    docs/prd/memory-system/execution/03-track-b-storage-retrieval.md B3
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timezone
from typing import Callable, Optional

from internal.config.memory_settings import settings
from internal.entity.memory_owner_entity import MemoryOwnerKey, MemoryOwnerKeyError
from internal.entity.memory_recall_entity import ConfidentialAccess, WithheldConfidential
from internal.model.memory_models import (
    RetrievalConfig,
    RetrievalOptions,
    RetrievalResult,
    RetrievalScore,
    SpreadConfig,
)
from internal.service.memory.sensitivity import (
    PII_TYPE_LABELS,
    redacted_preview,
    sensitivity_label,
)
from internal.service.memory.spread_activation import SpreadActivation
from internal.service.memory.metrics import MetricsCollector
from internal.service.memory.ledger_writer import touch_memory_access

logger = logging.getLogger(__name__)

from internal.service.memory.fulltext_query import (
    sanitize_fulltext_phrase,
    sanitize_fulltext_query,
)
from internal.service.memory.recall_policy import MemoryRecallPlan, MemoryRecallPolicy


@dataclass
class RetrievalRoute:
    """一次查询的选路决策（规则分类，LLM 不参与）。"""

    intent: str
    views: list[str] = field(default_factory=list)
    prefer_deep: bool = False


# 相关性门槛、外部资讯画像层与主题词统一由 MemoryRecallPolicy 产出；
# retriever 只执行 plan，不再维护第二套 query 判断。



def digest_has_substance(text: str) -> bool:
    """Digest 是否有实质内容（全"暂无/无"的占位摘要视为未命中）。

    依据真实样本：占位摘要形如「用户画像：暂无  已习得技能：暂无 …」——没有任何
    列表/表格行；有内容的摘要会出现以 "-" 或 "|" 开头的条目。占位摘要若被当作命中，
    会把「用户画像：暂无」注入提示词，反而诱导模型回答"我没有你的记录"。

    ⚠️ **元数据行不算实质**：旧模板会渲染成 `- 更新时间：2026-10-05 18:13`（带 `-`
    前缀），若被当作内容，占位摘要就会被误判为命中——真机缺陷（2026-10-05）：
    摘要优先的意图因此**不再深检**，记忆读回只拿到占位文本、机密确认卡片也拿不到。
    故按三类跳过：① 键名属元数据（更新/时间/规则/…）；② 值只是日期或数字；
    ③ 值只是 PII 类型枚举（模板固定的「机密记忆：身份证/手机号/…」说明行）。

    ③ 用 ``PII_TYPE_LABELS`` 判定而非再列关键词：模板改版时说明行的取值必然仍是
    这几个标签的组合，不会因为措辞变化而漏判（避免"加不完的关键词表"）。
    """
    if not text:
        return False
    meta_keys = ("更新", "时间", "日期", "版本", "规则", "说明", "总计", "统计", "date", "update", "version")
    # 模板说明行里的简称（身份证 / 银行卡）与标签（身份证号 / 银行卡号）不同形，
    # 故按「标签原子 + 去尾号 + 补尾号」三态展开后比对。
    label_atoms: set[str] = set()
    for label in PII_TYPE_LABELS.values():
        for atom in label.replace("、", "/").split("/"):
            atom = atom.strip()
            if not atom:
                continue
            label_atoms.update({atom, atom.rstrip("号"), f"{atom}号"})
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#=【>":
            continue
        if line[0] not in "-*|":
            continue
        body = line.lstrip("-*| ").strip()
        key, value = "", body
        for sep in ("：", ":"):
            if sep in body:
                key, value = body.split(sep, 1)
                break
        if any(token in key.lower() for token in meta_keys):
            continue
        residue = value.strip().strip("-—|* ").strip()
        for token in ("暂无", "无", "空", "None", "none"):
            residue = residue.replace(token, "")
        if len(residue) < 4:
            continue
        # 纯日期/时间/数字（如 2026-10-05 18:13）不是内容
        digits_only = (
            residue.replace("-", "")
            .replace(":", "")
            .replace("/", "")
            .replace(".", "")
            .replace(" ", "")
            .replace("T", "")
        )
        if digits_only.isdigit():
            continue
        # 只是 PII 类型枚举（如「身份证/手机号/银行卡/密码/验证码/密钥」）→ 模板说明行
        fragments = residue.replace("、", "/").replace("，", "/").replace(",", "/").split("/")
        fragments = [fragment.strip() for fragment in fragments if fragment.strip()]
        if fragments and all(fragment in label_atoms for fragment in fragments):
            continue
        return True
    return False


#: 纯问句日记前缀（与 `MemoryWriteService._diary_summary` 同源）
_QUESTION_DIARY_PREFIXES = ("用户问过：", "用户问过:", "用户问：")


def _is_pure_question_diary(content: str) -> bool:
    """判断一条日记是否只是「用户问过 X」的纯问句流水。

    ## 为什么必须排除（2026-12-01 生产实测）

    日记把用户提问原样存成向量化记忆（`用户问过：我团队几个人？`）。用户
    重复问同一件事时，旧问句与查询**几乎同字面**，向量/词面得分接近 1.0，
    必然排第一，占满召回名额；而真正能回答的画像记忆（`relationship`：
    「手底下带了六个人」）字面不同、排名靠后。

    生产实测（qaclean5）：「团队」相关日记 5 条 vs relationship 记忆 1 条，
    召回第一条就是 `用户问过：我团队几个人？靠谱吗？`，Agent 据此回答
    「查不到你团队的记录」——**记忆明明在库里**。

    ## 判据

    以「用户问过：」开头且**没有**图片/语音/视频附注。带附注的日记必须保留：
    那是用户发来的真实内容（「这张图里是什么」+ 图片描述），换说法还要召回。
    历史缺陷（2026-11-28）正是这类带图日记被误删导致图片信息丢失。
    """
    text = str(content or "").strip()
    if not text:
        return False
    if not any(text.startswith(prefix) for prefix in _QUESTION_DIARY_PREFIXES):
        return False
    # 带媒体附注的是真实内容，必须保留
    for marker in ("[图片]", "[语音]", "[视频]"):
        if marker in text:
            return False
    return True


# ---------------------------------------------------------------------------
# 多通道候选融合（2026-12-19 修复：通道证据不得在去重时被静默丢弃）
# ---------------------------------------------------------------------------
def _clamp01(value) -> float:
    try:
        return max(0.0, min(1.0, float(value or 0.0)))
    except (TypeError, ValueError):
        return 0.0


#: 信息更新句式（只做确定性标注，不调模型）：把「原来A…现在改成B」标成
#: 「（当前）B；（原为）A（已作废）」。此前只存在于评测脚本 qa_eval 的
#: `--annotate`；生产注入也做同一标注，避免模型在旧值/新值间选错。
_UPDATE_STATEMENT_RE = re.compile(
    r"原来(?P<old>[^，。；]{2,20})[，,]?(?:现在)?(?:改成|改为|变成|是|用)(?P<new>[^。；]{2,30})"
)


def _annotate_update_statements(text: str) -> str:
    if not text or "原来" not in text:
        return text

    def _sub(match: re.Match) -> str:
        old = match.group("old").strip()
        new = match.group("new").strip()
        return f"（当前）{new}；（原为）{old}（已作废）"

    return _UPDATE_STATEMENT_RE.sub(_sub, str(text))


def _channel_scores_from_result(result) -> dict[str, float]:
    """读取候选在各证据通道上的得分（semantic / keyword / graph，0–1）。

    多通道候选统一用 metadata["channel_scores"] 保存「每个通道看到它时给的最大分」；
    没有该键的历史/测试调用按 source + score_breakdown 推导，保持行为等价。
    """
    meta = getattr(result, "metadata", None) or {}
    raw = meta.get("channel_scores") if isinstance(meta, dict) else None
    if isinstance(raw, dict) and raw:
        return {
            key: _clamp01(raw.get(key))
            for key in ("semantic", "keyword", "graph")
            if key in raw and raw.get(key) is not None
        }

    source = str(getattr(result, "source", "") or "")
    score = _clamp01(getattr(result, "score", 0.0))
    breakdown = getattr(result, "score_breakdown", None)
    semantic_b = _clamp01(getattr(breakdown, "semantic", 0.0))
    keyword_b = _clamp01(getattr(breakdown, "keyword", 0.0))
    graph_b = _clamp01(getattr(breakdown, "graph", 0.0))

    if source == "hybrid":
        out = {"semantic": semantic_b, "keyword": keyword_b, "graph": graph_b}
        if not any(out.values()) and score > 0:
            out["semantic"] = score
        return {k: v for k, v in out.items() if v > 0}
    if source in ("semantic", "question_vector"):
        return {"semantic": score} if score > 0 else {}
    if source in ("bm25", "lexical"):
        return {"keyword": score} if score > 0 else {}
    if source in ("graph_spread", "graph"):
        return {"graph": score} if score > 0 else {}
    if source == "community_theme":
        out = {
            "keyword": keyword_b or score,
            "graph": graph_b,
        }
        return {k: v for k, v in out.items() if v > 0}
    out = {"semantic": semantic_b, "keyword": keyword_b, "graph": graph_b}
    return {k: v for k, v in out.items() if v > 0}


def _merge_channel_scores(left: dict[str, float], right: dict[str, float]) -> dict[str, float]:
    keys = set(left) | set(right)
    return {
        key: max(_clamp01(left.get(key)), _clamp01(right.get(key)))
        for key in keys
    }


def _apply_merged_scores(item, scores: dict[str, float], sources: list[str]) -> None:
    meta = dict(getattr(item, "metadata", None) or {})
    meta["channel_scores"] = dict(scores)
    meta["retrieval_sources"] = list(dict.fromkeys(s for s in sources if s))
    if scores.get("semantic", 0.0) > 0:
        meta.setdefault("semantic_score", scores["semantic"])
    item.metadata = meta
    item.source = (
        "hybrid"
        if len([v for v in scores.values() if v > 0]) > 1 or len(meta["retrieval_sources"]) > 1
        else (item.source or (meta["retrieval_sources"][0] if meta["retrieval_sources"] else ""))
    )
    item.score_breakdown = RetrievalScore(
        semantic=scores.get("semantic", 0.0),
        keyword=scores.get("keyword", 0.0),
        graph=scores.get("graph", 0.0),
        time_decay=getattr(getattr(item, "score_breakdown", None), "time_decay", 1.0) or 1.0,
        total=max(float(getattr(item, "score", 0.0) or 0.0), max(scores.values() or [0.0])),
    )


def _accumulate_channel_candidate(
    candidates: dict[str, RetrievalResult],
    result: RetrievalResult,
) -> RetrievalResult:
    """把某通道候选合并进候选池：同 ID 时取各通道分最大、保留更完整字段。

    ## 为什么必须合并而不是跳过（2026-12-19 实测缺陷）

    原实现各通道统一写 ``if mem_id in all_candidates: continue``。当语义通道先
    返回了某个候选（top600 向量里很常见），随后词面通道把它排到 top1 时，词面
    证据会被整个丢弃——``_hybrid_score`` 的 keyword 权重无从生效，目标反而在
    hybrid 排序里被挤出 top300。实测 1000 条语料：词面 top1 的「青禾小馆29号店」
    因此不进候选池前端，否定题 pool_hit 只有 80%。

    现在每个候选保存 ``metadata.channel_scores``（semantic/keyword/graph 各通道
    最大分），同一候选被多个通道命中时按通道取最大并保留全部证据，供
    ``_hybrid_score`` 按主配置权重融合。
    """
    existing = candidates.get(result.memory_id)
    incoming_scores = _channel_scores_from_result(result)
    if existing is None:
        item = result.model_copy(deep=True)
        sources = [result.source] if result.source else []
        _apply_merged_scores(item, incoming_scores, sources)
        candidates[item.memory_id] = item
        return item

    existing_scores = _channel_scores_from_result(existing)
    existing_meta = dict(existing.metadata or {})
    existing_sources = list(existing_meta.get("retrieval_sources") or [])
    if not existing_sources and existing.source:
        existing_sources.append(str(existing.source))
    incoming_meta = dict(result.metadata or {})
    incoming_sources = [result.source] if result.source else []

    # 时间戳：词面通道不返回记录时间，其 timestamp 是「现在」的估算值，
    # 不得覆盖语义/BM25 返回的真实时间。
    existing_was_estimated = bool(existing_meta.get("timestamp_estimated"))
    if existing_was_estimated and not incoming_meta.get("timestamp_estimated"):
        existing.timestamp = result.timestamp
        existing_meta.pop("timestamp_estimated", None)
    if incoming_meta.get("timestamp_estimated") and not existing_meta.get("timestamp_estimated"):
        incoming_meta.pop("timestamp_estimated", None)

    # 内容：保留更完整的那份；空则补空。
    if not existing.content and result.content:
        existing.content = result.content
    elif (
        result.content
        and len(result.content) > len(existing.content)
        and existing_was_estimated
    ):
        existing.content = result.content

    merged_meta = {**existing_meta, **incoming_meta}
    existing.metadata = merged_meta
    if result.memory_id and str(result.memory_id) != str(existing.memory_id):
        existing.memory_id = result.memory_id
    merged_scores = _merge_channel_scores(existing_scores, incoming_scores)
    existing.score = max(float(existing.score or 0.0), float(result.score or 0.0))
    _apply_merged_scores(existing, merged_scores, existing_sources + incoming_sources)
    return existing


class MemoryRetriever:
    """混合检索器 System 1/2 双路。

    不使用 ``@inject``：无注入依赖，配置从 ``settings.retrieval`` 读取，
    Neo4j 驱动与 SQLAlchemy db 由构造函数传入或运行时获取。
    EmbeddingsService 通过 ``current_app.injector`` 获取。
    """

    def __init__(
        self,
        neo4j_driver=None,
        db=None,
        config: Optional[RetrievalConfig] = None,
        embeddings_service=None,
        digest_manager=None,
    ) -> None:
        """初始化混合检索器。

        Args:
            neo4j_driver: Neo4j 驱动
            db: SQLAlchemy 实例
            config: RetrievalConfig 实例，None 时使用 settings.retrieval
            embeddings_service: EmbeddingsService 实例（用于查询向量化）
            digest_manager: DigestManager 实例（System 1 快速路径用）
        """
        self._driver = neo4j_driver
        self._db = db
        self._config = config or settings.retrieval
        self._embeddings_service = embeddings_service
        self._digest_manager = digest_manager
        # 重排器（模型/凭证来自模型池；未配置或失败时自动跳过）
        self._reranker = None
        # 查询改写器（多查询并集召回；未配置/超时/失败时退回单查询）
        self._query_rewriter = None
        # 查询向量实例缓存：一次 retrieval 内主检索 + episode/diary 补召共用同一
        # 查询句；每次补召都重新请求 embedding API 是 2026-12-19 实测的主要延迟
        # （3.06 次/查询，均值 3.8s）。缓存只在当前 retriever 实例生命周期内有效。
        self._query_embedding_cache: dict[str, Optional[list[float]]] = {}
        # 二跳桥接提取出的稀有词（供 rerank 查询增强，多跳 A→B 时把 B 的实体
        # 也放进交叉编码器的查询侧，B 才能稳定排到注入窗口内）。
        self._bridge_tokens_for_rerank: list[str] = []

    # =========================================================
    # 主入口
    # =========================================================

    def retrieve(
        self,
        query: str,
        owner_key: str,
        options: Optional[RetrievalOptions] = None,
        plan: Optional[MemoryRecallPlan] = None,
        extra_query_provider: Optional[Callable[[], Optional[list[str]]]] = None,
        extra_queries: Optional[list[str]] = None,
        status: Optional[dict] = None,
    ) -> list[RetrievalResult]:
        """主检索入口，先尝试 System 1 快速路径，未命中则走 System 2 深度搜索。

        Args:
            query: 查询文本
            owner_key: 记忆主体键（用户主体为裸 UUID，见 MemoryOwnerKey）
            options: 检索选项，None 时使用默认值
            plan: ``MemoryRecallPolicy.build`` 产出的召回计划。**REST 与对话入口
                必须传入**：视图子集、System1 闸门、主题相关性、评分门槛都来自
                这份 plan（单一权威）；不传时保持历史直连语义（内部/测试调用）。
            extra_query_provider: 额外检索查询的**惰性提供者**（多查询级联召回）。
                只有当原查询「没有一条像样命中」时才会被调用——避免每次召回都付
                改写模型的延迟。返回的查询各自深检后按 ``memory_id`` 并集进候选池，
                再由原查询统一 rerank（只做加法，不改排序权威）。
                2026-11-08 实测：常开并集在真实数据上净收益为负（噪声候选挤掉真目标），
                级联只在「本来就要空注入」时升级，合成语料 98.6%、真实集不掉。

        Returns:
            检索结果列表
        """
        import time as _time

        start = _time.perf_counter()

        if not query or not query.strip():
            MetricsCollector.record_retrieve(_time.perf_counter() - start, 0)
            return []

        if options is None:
            options = RetrievalOptions()
        if plan is not None and not options.view_names and plan.views:
            # 视图限制由 plan 下推；显式 view_names 保留「召回测试探针」语义。
            options = options.model_copy(update={"view_names": list(plan.views)})

        # System 1 快速路径（``prefer_deep`` 时跳过：调用方已决定直连深检，
        # 避免重复读一次 Digest 缓存）。plan 不允许时（外部资讯 / 无关主题）
        # 一律跳过，防止 System1 对所有查询返回同一份 Digest。
        if not options.prefer_deep:
            fast_result = (
                self._system1_fast_path(query, owner_key, plan)
                if plan is not None
                else self._system1_fast_path(query, owner_key)
            )
            if fast_result is not None:
                results = [
                    RetrievalResult(
                        memory_id="digest",
                        content=fast_result,
                        score=1.0,
                        source="digest_cache",
                    )
                ]
                MetricsCollector.record_retrieve(_time.perf_counter() - start, len(results))
                return results

        # System 2 深度搜索
        #
        # 带 plan 时先扩大候选再过滤（2026-11-06 实测缺陷）：原实现先按
        # ``top_k`` 截断、再执行 plan 过滤。高分但无关的候选会占满名额，
        # 把相关但分数略低的目标挤到 top_k 之外；随后 plan 又把无关的滤掉，
        # 最终返回 0 条。正确顺序：扩候选 → plan 过滤 → 截断回调用方 top_k。
        requested_top_k = options.top_k
        search_options = options
        if plan is not None and getattr(plan, "deep_recall", False):
            # 无预算深检：tier 扩到 cold（hot+warm+cold 全域），
            # 配合 plan.cold_top_k=10 把冷层召回量放大。
            search_options = search_options.model_copy(update={"tier_mode": "all"})
        if plan is not None:
            # 候选池大小：`top_k×8` 与 **500** 取大（2026-11-13 再次上调）。
            #
            # 历史：40 → 200（2026-11-09，269 条记忆实测 26.6%→52.5%）。但 200 在
            # **500 条规模**下不够：针毡测试实测，一条在问法通道排第 1 的目标记忆，
            # 混合分（非权威打分器，0.36–0.56 窄带）只排到第 185 名，恰好在 200 的
            # 边界附近——排序稍有波动（attention/时间衰减微差）就掉到 201+，
            # 于是「有时命中有时不命中」，针召回率停在 ~70%。
            #
            # 关键：**候选池不得大于 rerank 的 top_n**。此前池子固定 500、top_n=300，
            # 池尾 301–500 名不进 rerank、无 rerank 分，随后被 apply_recall_plan 的
            # rerank 门槛整批丢弃——「扩池」在端到端上完全无效（2026-11-28 审计）。
            # 现在让池子上限 = top_n：不变量满足，且不增加 rerank 成本。
            from internal.config.memory_settings import settings as _memory_settings

            search_options = search_options.model_copy(
                update={
                    "top_k": max(
                        requested_top_k * 8,
                        int(getattr(_memory_settings.rerank, "top_n", 300) or 300),
                    )
                }
            )
        # 追问的「有效查询」：指代消解产出的句子才是本轮真正该检索的那一句。
        # 原句（「那它多少钱？」）没有内容词——既召不回目标，也会让 plan 的主题
        # 判定把相关记忆整批当「无字面命中」挡掉（2026-11-10 实测：followup
        # 候选级 81.6%，端到端只有 52.6%）。消解句由 ``extra_queries`` 唯一提供，
        # 只有追问场景才存在，普通查询不受影响。
        # 一次 retrieve 开始：清空桥接查询词，避免跨 query 残留。
        self._bridge_tokens_for_rerank = []
        effective_query = query
        if extra_queries:
            effective_query = next((q for q in extra_queries if q), query) or query
        if plan is not None and effective_query != query:
            plan = MemoryRecallPolicy.with_query(plan, effective_query)
        results = self._system2_deep_search(effective_query, owner_key, search_options)
        if plan is not None:
            # 补召 episode 必须发生在 rerank **之前**：补召的候选若在 rerank 之后
            # 追加，就永远不会被重排，目标即使被补进来也排不进 top_k
            # （2026-11-07 实测：总是补 3 条后命中率只 +0.3pp，抽样发现补召的
            # 3 条都没经过 rerank、全是无关 episode）。
            # 补召要用**扩过的** search_options（top_k=200）：传原始 options（top_k=5）
            # 只会看 5 条 episode，目标排在 6 名之外就永远补不进来（2026-11-09 实测：
            # 事实类提问的视图不含 episodes，全靠这条补召，12 条 not_in_pool 只救回 2 条）。
            results = self._append_episode_recall(
                effective_query, owner_key, search_options, plan, results
            )
            # 近期日记补召（2026-11-10）：日常轮次大多写进 diary，普通事实视图不含
            # 它 → 当天说的事换个说法就召不回。只在时间窗内补，窗口外靠 consolidation
            # 提炼成 Episode。同样必须在 rerank 之前。
            results = self._append_diary_recall(
                effective_query, owner_key, search_options, plan, results
            )
            # 二跳桥接补召（2026-12-19）：多跳题的首轮证据常只包含 A（项目→负责人），
            # 第二跳 B 只含负责人姓名；从 A 里挑稀有实体做一次轻量词面桥接，
            # 把 B 拉进候选池再统一 rerank。只读 Redis 词面索引、不调 embedding。
            try:
                results = self._append_bridge_recall(
                    effective_query, owner_key, search_options, plan, results
                )
            except Exception:
                logger.warning("桥接补召失败（不影响主结果）", exc_info=True)
            # 重排：在「扩候选 + 补召」之后、plan 过滤之前，用交叉编码器把真正
            # 相关的候选提到前面。未配置 rerank 模型或调用失败时返回原顺序。
            # 若桥接提取出了稀有实体（如多跳的负责人姓名），把它附加到 rerank
            # 查询侧：B 记忆只含姓名而查询只含项目名，不带这个实体时交叉编码器
            # 常把 B 排到窗口外（2026-12-19 多跳基准残留 5/15 失败）。
            rerank_query = effective_query
            if self._bridge_tokens_for_rerank:
                bridge_text = " ".join(dict.fromkeys(self._bridge_tokens_for_rerank))[:80]
                if bridge_text and bridge_text not in rerank_query:
                    rerank_query = f"{rerank_query} {bridge_text}".strip()
            results = self._maybe_rerank(rerank_query, results, owner_key)
            # 多查询**级联**召回（2026-11-08 实测修正）：只在「原查询没有一条像样的
            # 命中」时才用改写查询补候选。
            #
            # 为什么不是常开并集：真实数据上常开并集净收益为负（416 条：救回 15、
            # 打坏 25）——真实记忆噪声多，补进来的候选会把原本排进前 5 的目标挤出去；
            # 而合成语料（干净、每用户约 20 条）常开并集是正收益。级联只在「本来就要
            # 空注入/全是无关命中」时升级，没有可挤掉的东西，天然避免这种破坏。
            # 指代消解产出的查询是**本轮的主查询**（追问本身没有内容词），不是兜底，
            # 因此无条件并集；查询改写才是「弱命中才升级」的兜底。
            eager = [q for q in (extra_queries or []) if q and q != effective_query]
            if eager:
                merged = self._union_extra_queries(results, eager, owner_key, search_options)
                if len(merged) > len(results):
                    # 重排必须用**最终有效查询**（指代消解后的句子 / 跨语言翻译后的中文）：
                    # 追问本身（「那它多少钱？」）没有内容词，拿它去问交叉编码器，所有
                    # 候选都像不相关，排序退化成随机、目标被挤出 top_k。
                    results = self._maybe_rerank(effective_query, merged, owner_key)
            if extra_query_provider and self._needs_rewrite_escalation(results, plan):
                lazy = [q for q in (extra_query_provider() or []) if q]
                merged = self._union_extra_queries(results, lazy, owner_key, search_options)
                if len(merged) > len(results):
                    # 同上：改写后的句子才是本轮的有效检索意图
                    results = self._maybe_rerank(lazy[0] if lazy else query, merged, owner_key)
            results = self.apply_recall_plan(plan, results)
            results = results[:requested_top_k]
            results = self._append_cold_recall(
                effective_query, owner_key, options, plan, results
            )
        # 模糊提问澄清（2026-11-11）：rerank top1 极低说明「最相关那条也是错的」，
        # 不猜——把 top2 作为 A/B 候选交给上层出卡片（用户选完再检索）。
        if status is not None:
            try:
                status["clarify"] = self._detect_clarify(query, results, plan)
            except Exception:
                logger.warning("识别模糊提问失败（忽略）", exc_info=True)

        # 访问反馈：只对最终返回集回写（System 1 的 Digest 文本不涉及具体节点）
        self._touch_access_best_effort(results, owner_key)
        # 深回忆命中冷层 → 「再巩固」抽回热层。
        # 复用既有 `reconsolidate_cold_nodes`（它还会做显著性 +0.1 与 PG 投影同步，
        # 比在 touch_memory_access 里加一个 tier CASE 更完整）；该方法内部只处理
        # storage_tier='cold' 的 Episode/Diary，其余节点无副作用。
        if plan is not None and getattr(plan, "deep_recall", False):
            try:
                from app.http.app import injector
                from internal.service.memory.ledger_writer import LedgerWriter

                injector.get(LedgerWriter).reconsolidate_cold_nodes(
                    owner_key, [r.memory_id for r in results if r.memory_id != "digest"]
                )
            except Exception:
                logger.warning("深回忆再巩固失败（不影响召回）", exc_info=True)
        MetricsCollector.record_retrieve(_time.perf_counter() - start, len(results))
        return results

    def _maybe_rerank(self, query: str, results: list, owner_key: str = "") -> list:
        """按配置调用重排器；未启用/未配置/失败时返回原顺序。

        重排前统一补齐「检索表示」锚点（见 ``_attach_search_anchors``）：各召回分支
        的 SELECT 列不一致，不能让「rerank 能不能看到问法/触发词」取决于候选来自
        哪条通道——那会变成按通道分叉的第二套逻辑。
        """
        try:
            cfg = getattr(settings, "rerank", None)
            if cfg is None or not getattr(cfg, "enabled", False):
                return results
            if len(results) < 2:
                return results
            if owner_key:
                self._attach_search_anchors(results, owner_key)
            if self._reranker is None:
                from internal.service.memory.reranker import MemoryReranker

                self._reranker = MemoryReranker(
                    timeout_seconds=float(getattr(cfg, "timeout_seconds", 5.0) or 5.0),
                    max_candidates=int(getattr(cfg, "top_n", 300) or 300),
                    batch_size=int(getattr(cfg, "batch_size", 50) or 50),
                )
            return self._reranker.rerank(query, results, cache_scope=owner_key)
        except Exception:
            logger.warning("记忆重排失败，保持原顺序", exc_info=True)
            return results

    def _attach_search_anchors(self, results: list, owner_key: str) -> list:
        """为候选统一补 ``aliases`` / ``questions`` / ``memory_point``（供 rerank 用）。

        为什么在聚合处统一补、而不是各召回分支各自 SELECT（2026-11-10）：
        分支的 SELECT 列表彼此独立，逐条加列极易漏（历史上 ``frame_url`` 就是这样
        在聚合层被静默丢掉的）。这里按 memory_id / embedding_node_id 批量查一次，
        所有现有与未来的通道自动获得同一份「检索表示」。
        """
        if not results:
            return results
        ids = list(
            {str(getattr(x, "memory_id", "") or "") for x in results} - {""}
        )
        if not ids:
            return results
        db = self._db or self._get_db()
        if db is None:
            return results
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from sqlalchemy import text

            owner = MemoryOwnerKey.parse(owner_key)
            owner_where, owner_bind = owner.pg_sql_predicate("um")
            placeholders = ", ".join(f":a{i}" for i in range(len(ids)))
            rows = db.session.execute(
                text(
                    f"""
                    SELECT um.id::text AS mid,
                           um.embedding_node_id AS nid,
                           um.metadata
                    FROM user_memory um
                    WHERE {owner_where}
                      AND um.status = 'active'
                      AND (um.id::text IN ({placeholders})
                           OR um.embedding_node_id IN ({placeholders}))
                    """
                ),
                {**owner_bind, **{f"a{i}": v for i, v in enumerate(ids)}},
            ).fetchall()
        except Exception:
            logger.warning("_attach_search_anchors: 查询失败（忽略）", exc_info=True)
            try:
                db.session.rollback()
            except Exception:
                pass
            return results

        by_key: dict[str, dict] = {}
        for row in rows:
            metadata = row.metadata
            if isinstance(metadata, str):
                try:
                    import json as _json

                    metadata = _json.loads(metadata)
                except Exception:
                    metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            entry = {
                "aliases": [
                    str(x).strip()
                    for x in (metadata.get("aliases") or [])
                    if str(x).strip()
                ][:8],
                "questions": [
                    str(x).strip()
                    for x in (metadata.get("questions") or [])
                    if str(x).strip()
                ][:10],
                "memory_point": str(metadata.get("memory_point") or "").strip()[:60],
            }
            if not (entry["aliases"] or entry["questions"] or entry["memory_point"]):
                continue
            by_key[str(row.mid)] = entry
            if row.nid:
                by_key[str(row.nid)] = entry
        for item in results:
            entry = by_key.get(str(getattr(item, "memory_id", "") or ""))
            if entry:
                item.metadata = {**(getattr(item, "metadata", None) or {}), **entry}
        return results

    def _canonicalize_candidate_ids(
        self, candidates: dict[str, RetrievalResult], owner_key: str
    ) -> dict[str, RetrievalResult]:
        """把候选 ID 统一到 Neo4j node_id（``embedding_node_id``）并去重。

        为什么会有两套 ID（2026-11-10 实测）：``_tkg_recall`` / ``_vector_recall`` /
        ``_graph_spread`` 返回 Neo4j node_id，而 ``LexicalRecallService`` 与
        ``_question_vector_recall`` 从 PG 读，返回 ``user_memory.id``。同一条记忆
        因此在候选池里出现两次、内容完全相同，12 条注入里实测有 6 对重复 ——
        top_k 被悄悄砍半，是「候选够但注入条数不够」的隐藏原因。

        归一方向选 node_id：访问反馈 ``touch_memory_access`` 按 ``n.node_id`` 匹配，
        图扩展与证据链也以它为主键；归一到 PG uuid 会让这三处静默失效。

        重复项**不重算分数/来源**（保持既有「先到先得」的通道权重语义），只补空
        字段与 metadata——改分数会改变混合评分分布，属于另一类改动。
        """
        if not candidates:
            return candidates
        db = self._db or self._get_db()
        if db is None:
            return candidates
        ids = list(candidates.keys())
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from sqlalchemy import text

            owner = MemoryOwnerKey.parse(owner_key)
            owner_where, owner_bind = owner.pg_sql_predicate("um")
            placeholders = ", ".join(f":c{i}" for i in range(len(ids)))
            rows = db.session.execute(
                text(
                    f"""
                    SELECT um.id::text AS mid, um.embedding_node_id AS nid
                    FROM user_memory um
                    WHERE {owner_where}
                      AND (um.id::text IN ({placeholders})
                           OR um.embedding_node_id IN ({placeholders}))
                    """
                ),
                {**owner_bind, **{f"c{i}": v for i, v in enumerate(ids)}},
            ).fetchall()
        except Exception:
            logger.warning("_canonicalize_candidate_ids: 查询失败（保留原 ID）", exc_info=True)
            try:
                db.session.rollback()
            except Exception:
                pass
            return candidates

        uuid_to_node = {str(r.mid): str(r.nid) for r in rows if r.nid}
        if not uuid_to_node:
            return candidates

        merged: dict[str, RetrievalResult] = {}
        for mem_id, item in candidates.items():
            key = uuid_to_node.get(str(mem_id), str(mem_id))
            existing = merged.get(key)
            if existing is None:
                if key != item.memory_id:
                    item.memory_id = key
                # 合并后的候选 ID 统一为 node_id 后，需要重新记录通道来源
                # （保留原始通道证据，避免后续 rerank/plan 丢失多通道分）。
                sources = list((item.metadata or {}).get("retrieval_sources") or []) or (
                    [item.source] if item.source else []
                )
                scores = _channel_scores_from_result(item)
                merged[key] = item
                _apply_merged_scores(item, scores, sources)
                continue
            # 同一记忆的 PG uuid / node_id 两种身份必须合并**全部通道证据**，
            # 不能只保留先到的那份（否则词面/问法通道的强信号在 ID 归一时丢一半）。
            existing_sources = list(
                (existing.metadata or {}).get("retrieval_sources") or []
            ) or ([existing.source] if existing.source else [])
            incoming_sources = list(
                (item.metadata or {}).get("retrieval_sources") or []
            ) or ([item.source] if item.source else [])
            merged_scores = _merge_channel_scores(
                _channel_scores_from_result(existing), _channel_scores_from_result(item)
            )
            if not existing.content and item.content:
                existing.content = item.content
            merged_meta = {
                **(item.metadata or {}),
                **(existing.metadata or {}),
            }
            if merged_meta.get("memory_type") is None and (item.metadata or {}).get("memory_type"):
                merged_meta["memory_type"] = item.metadata.get("memory_type")
            existing.metadata = merged_meta
            existing.score = max(float(existing.score or 0.0), float(item.score or 0.0))
            _apply_merged_scores(existing, merged_scores, existing_sources + incoming_sources)
        return merged

    # ── 二跳桥接补召（多跳题：A 的稀有实体 → 只含实体的 B）
    _BRIDGE_SEED_LIMIT = 3
    _BRIDGE_RARE_TOKENS = 2
    _BRIDGE_RESULTS = 6

    def _append_bridge_recall(
        self,
        query: str,
        owner_key: str,
        options: RetrievalOptions,
        plan,
        results: list[RetrievalResult],
    ) -> list[RetrievalResult]:
        """二跳桥接：从各召回分组头部取稀有词元，做一次词面 cross-hit 补召。

        只对普通查询生效（外部资讯 profile_only 不做桥接，避免把 episode/流水带回
        画像问题）。新增候选统一标记 ``recall_segment=bridge``，交给 rerank 公平
        分组轮转，不直接绕过相关性门槛。
        """
        if not results or plan is None or getattr(plan, "profile_only", False):
            return results
        if str(getattr(plan, "intent", "") or "") in ("greeting", "meta"):
            return results
        try:
            from internal.service.memory.lexical_recall import LexicalRecallService

            lex = LexicalRecallService()
        except Exception:
            return results

        # 取每个召回分组的头部候选（主检索 + episode/diary 补召）；同一组只取第一条，
        # 避免同一模板的相似记忆重复贡献同一批稀有词。
        seeds: list[RetrievalResult] = []
        seen_groups: set[str] = set()
        for item in results:
            meta = getattr(item, "metadata", None) or {}
            group = str(meta.get("recall_segment") or "main")
            if group in seen_groups:
                continue
            seen_groups.add(group)
            seeds.append(item)
            if len(seeds) >= self._BRIDGE_SEED_LIMIT:
                break

        existing_by_id = {
            str(getattr(r, "memory_id", "") or ""): r for r in results
        }
        existing_by_text = {
            str(getattr(r, "content", "") or "")[:60]: r
            for r in results
            if str(getattr(r, "content", "") or "").strip()
        }
        existing_ids = set(existing_by_id)
        bridge_items: list[RetrievalResult] = []
        seen_content: set[str] = set()
        for seed in seeds:
            content = str(getattr(seed, "content", "") or "")
            if len(content) < 8:
                continue
            try:
                rare = lex.rare_tokens(
                    content,
                    owner_key,
                    exclude_text=query,
                    top_k=self._BRIDGE_RARE_TOKENS,
                )
            except Exception:
                logger.debug("_append_bridge_recall: 稀有词提取失败", exc_info=True)
                continue
            if not rare:
                continue
            try:
                hits = lex.search(" ".join(rare), owner_key, self._BRIDGE_RESULTS)
            except Exception:
                logger.debug("_append_bridge_recall: 桥接词面检索失败", exc_info=True)
                continue
            if not hits:
                continue
            # 仅当桥接词真的捞到候选时才加入 rerank 查询增强，避免凭噪声词漂移查询。
            for token in rare:
                if token not in self._bridge_tokens_for_rerank:
                    self._bridge_tokens_for_rerank.append(token)
            if len(self._bridge_tokens_for_rerank) > 4:
                self._bridge_tokens_for_rerank = self._bridge_tokens_for_rerank[:4]
            for mid, score, text in hits:
                mid = str(mid or "")
                content_text = str(text or "").strip()
                if not mid or not content_text:
                    continue
                text_key = content_text[:60]
                # 候选已经在池里（同 ID 或同内容，常见于 PG uuid / node_id 双身份）：
                # 不能简单 skip——它原本可能排在主检索深位、选不进 rerank。把桥接
                # 证据（keyword 分 + bridge_hit）合并到该候选上，让 rerank 分组能
                # 看到它；这是多跳第二跳 B 在第一轮候选池里却不是头部时的关键修复。
                existing = existing_by_id.get(mid) or existing_by_text.get(text_key)
                if existing is not None:
                    scores = _merge_channel_scores(
                        _channel_scores_from_result(existing),
                        {"keyword": float(score or 0.0)},
                    )
                    sources = list((existing.metadata or {}).get("retrieval_sources") or [])
                    if existing.source:
                        sources.append(str(existing.source))
                    sources.append("bridge_lexical")
                    meta = dict(existing.metadata or {})
                    meta["bridge_hit"] = True
                    meta["bridge_tokens"] = list(rare)
                    existing.metadata = meta
                    _apply_merged_scores(existing, scores, sources)
                    continue
                if mid in existing_ids or text_key in seen_content:
                    continue
                seen_content.add(text_key)
                existing_ids.add(mid)
                item = RetrievalResult(
                    memory_id=mid,
                    content=content_text,
                    score=float(score or 0.0),
                    source="bridge_lexical",
                    timestamp=datetime.now(UTC),
                    metadata={
                        "timestamp_estimated": True,
                        "recall_segment": "bridge",
                        "bridge_hit": True,
                        "bridge_tokens": list(rare),
                    },
                )
                item.score_breakdown = RetrievalScore(
                    keyword=float(score or 0.0), total=float(score or 0.0)
                )
                bridge_items.append(item)
        if not bridge_items and not any(
            (getattr(r, "metadata", None) or {}).get("bridge_hit") for r in results
        ):
            return results

        combined: dict[str, RetrievalResult] = {}
        for item in results:
            _accumulate_channel_candidate(combined, item)
        for item in bridge_items:
            _accumulate_channel_candidate(combined, item)
        combined = self._canonicalize_candidate_ids(combined, owner_key)
        if bridge_items:
            logger.info(
                "_append_bridge_recall: 桥接补召 %d 条 owner=%s query=%r",
                len(bridge_items), owner_key, str(query or "")[:40],
            )
        return list(combined.values())

    def _append_cold_recall(
        self,
        query: str,
        owner_key: str,
        options: RetrievalOptions,
        plan,
        results: list[RetrievalResult],
    ) -> list[RetrievalResult]:
        """显式深回忆：第二段只查 cold 层（2026-11-05）。

        触发条件（plan 是唯一权威）：
        - ``cold_priority``：查询明确指向远期（「很久以前/曾经/去年」），
          即使 hot/warm 有结果也查冷层；
        - 否则仅当首轮结果少于 ``cold_min_results`` 时兜底。

        cold 结果**不吃 min_score**：冷层的时间衰减分数必然低，用常规门槛会
        把唯一可用的远期记忆全部滤掉；这里只做主题相关性过滤（plan 同一判据）。
        """
        if not getattr(plan, "allow_cold", False):
            return results
        cold_priority = bool(getattr(plan, "cold_priority", False))
        cold_min = int(getattr(plan, "cold_min_results", 2) or 2)
        if not cold_priority and len(results) >= cold_min:
            return results

        cold_options = options.model_copy(
            update={
                "tier_mode": "cold",
                "top_k": max(int(getattr(plan, "cold_top_k", 3) or 3), 1),
                # 冷层不再扩候选：只需少量远期证据，避免拖慢预算
                "prefer_deep": True,
            }
        )
        try:
            cold_results = self._system2_deep_search(query, owner_key, cold_options)
        except Exception:
            logger.warning("_append_cold_recall: 冷层检索失败（不影响主结果）", exc_info=True)
            return results

        seen = {item.memory_id for item in results}
        picked: list[RetrievalResult] = []
        for item in cold_results:
            if item.memory_id in seen:
                continue
            if not cold_priority and not plan.matches_query_topic(
                str(getattr(item, "content", "") or ""),
                float(getattr(item, "score", 0.0) or 0.0),
            ):
                continue
            item.metadata = {
                **(item.metadata or {}),
                "memory_tier": "cold",
                "is_old_memory": True,
            }
            picked.append(item)
            seen.add(item.memory_id)
            if len(picked) >= cold_options.top_k:
                break

        if not picked:
            return results
        # 再巩固：被线索重新提取的 cold 记忆升回热层（失败不影响召回）
        try:
            from app.http.app import injector
            from internal.service.memory.ledger_writer import LedgerWriter

            injector.get(LedgerWriter).reconsolidate_cold_nodes(
                owner_key, [item.memory_id for item in picked]
            )
        except Exception:
            logger.warning(
                "_append_cold_recall: 冷层再巩固失败（不影响召回）", exc_info=True
            )
        logger.info(
            "_append_cold_recall: 冷层补召回 %d 条 owner=%s query=%r",
            len(picked),
            owner_key,
            str(query or "")[:40],
        )
        # 明确问「很久以前」时，远期证据应该排在近期流水之前
        return picked + results if cold_priority else results + picked

    def _append_episode_recall(
        self,
        query: str,
        owner_key: str,
        options: RetrievalOptions,
        plan,
        results: list[RetrievalResult],
    ) -> list[RetrievalResult]:
        """profile 视图的补充召回：总是补一段 episodes。

        背景（2026-11-06/07 实测）：`factual` 视图 2026-11-02 起不含 episodes
        （防测试任务污染），导致事件型提问在 profile 里查不到 episode 记忆。
        此前只在「结果里没有任何 episode」时补召——但首轮常从图扩展/社区带回
        别的 episode，条件不成立，目标 episode 仍被漏掉（943 条评估集抽样：
        25 条 episode 失败里 24 条的目标在不限视图深检中都有）。

        现在改为**总是补一段**：episodes 深检已按语义排序，rerank 会把真正相关的
        排前；主题过滤会误杀同义表达，因此不再叠加。上限 50（2026-11-09 实测：
        只补 6 条会把排第 7 的目标丢掉）。
        """
        ep_options = options.model_copy(
            update={
                "view_names": ["episodes"],
                "top_k": max(int(options.top_k), 3),
                "prefer_deep": True,
            }
        )
        return self._append_view_recall(
            query,
            owner_key,
            ep_options,
            plan,
            results,
            view="episodes",
            segment="episode_supplement",
            # 2026-11-12：50 太小——同质语料下噪声的混合分与目标接近，目标排第 51
            # 就被砍掉、rerank 看不到。补召上限与主候选池（top_k*8, min 200）对齐，
            # 筛选交给 rerank 与 plan 门槛（唯一权威）。
            max_items=max(200, int(options.top_k)),
        )

    # 近期日记补召的时间窗（天）。窗口外的日记仍只走时间线 / consolidation 提炼，
    # 避免几个月前的生活流水在事实提问里抢占名额。
    _DIARY_SUPPLEMENT_DAYS = 7
    #: 事实类提问补 diary 的相对分数门槛：只留与最高分 ≥80% 的条目
    _DIARY_FACTUAL_RATIO = 0.8
    #: 事实类提问补 diary 的候选池大小（比宽松模式小：只取 3 条，扩太多没收益）
    _DIARY_FACTUAL_POOL = 20
    #: LLM 相关性判定开关——**实测收益 0，默认关闭**（2026-11-16 A/B，10 条真实 query）：
    #:   A 相对分数门槛：hit 0/10，平均 4057ms
    #:   B LLM 判定：    hit 0/10，平均 7476ms（+3.4s / +85%）
    #: 判定模块本身是有效的（单元验证：能在候选里挑中「恐龙拼图」、排除「快递单号」），
    #: 失败原因是**候选池本身只有 11 条且不含目标**（嵌入召回的 top_k 之外）——
    #: 池里没有的东西，LLM 判定救不回来。
    #: 换更强中文 embedding 之后，可用 `scripts/memory_eval/eval_relevance_judge.py`
    #: 重测，再把这个开关打开。
    _DIARY_JUDGE_ENABLED = False
    #: Qwen3-Embedding 查询指令（官方用法：查询侧带任务指令，文档侧不带）。
    #: 2026-11-16 A/B：top1 2/10→5/10、avg_rank 4.1→2.8；bge-m3 加了反而变差。
    _QWEN_QUERY_INSTRUCT = (
        "Instruct: 给定用户的问题，检索能回答它的个人记忆片段" + chr(10) + "Query: "
    )

    def _append_diary_recall(
        self,
        query: str,
        owner_key: str,
        options: RetrievalOptions,
        plan,
        results: list[RetrievalResult],
    ) -> list[RetrievalResult]:
        """近期日记补召：**只在回顾/自我指涉类查询时启用**（2026-11-15 收窄）。

        为什么收窄（NILL 实测）：日记内容是「用户做了/问了什么」的**流水**，
        此前对**任何**查询都无条件补 20 条 —— 用户问「现在几点」，也会把
        「第三轮：列出文件中心前 3 个文件名」当成记忆注入，模型复述成
        「我记得你之前提到过：用户：…」，牛头不对马嘴。

        日记职责是「今天干了什么」（时间线页签 + 回顾类提问）；事实类提问走
        episode/semantic（由 EncodingPolicy 判值得记的内容）。两套数据分层，
        不再让流水冒充事实。
        """
        intent = str(getattr(plan, "intent", "") or "")
        open_ended = bool(getattr(plan, "open_ended_recall", False))
        if intent in ("reflection", "meta") or open_ended:
            return self._append_diary_recall_impl(query, owner_key, options, plan, results)
        # 事实类提问也允许补 diary，但只走**严格模式**：必须有明确主题词，
        # 且只保留与最高分接近的条目。为什么（2026-11-16 实测）：日记里存着
        # 「我给她买了一个32片的恐龙拼图」这类生活事实，factual 视图不含 diary
        # → 问「我女儿最近在玩什么」只能答「没有记录」（漏召）。
        # 为什么必须严格：放宽会退回「问现在几点也召回兔子」的老毛病。
        topic_terms = tuple(getattr(plan, "topic_terms", ()) or ())
        if intent == "factual" and topic_terms:
            return self._append_diary_recall_impl(
                query, owner_key, options, plan, results, strict=True
            )
        return results

    def _append_diary_recall_impl(
        self,
        query: str,
        owner_key: str,
        options: RetrievalOptions,
        plan,
        results: list[RetrievalResult],
        *,
        strict: bool = False,
    ) -> list[RetrievalResult]:
        """近期日记补召：只补**时间窗内**的 diary，避免历史流水污染事实召回。

        为什么需要（2026-11-10 实测）：diary 承载「用户当天说了什么」，而普通事实
        提问的视图不含 diary → 当天说的事第二天换个说法就召不回。diary 现在也有
        向量与锚点（`MemoryWriteService._write_diary` 挂），因此可以在时间窗内参与
        语义召回；窗口外仍靠 consolidation 提炼成 Episode（那时它有长期锚点）。
        """
        diary_options = options.model_copy(
            update={
                "view_names": ["diary"],
                # 严格模式（事实类提问）把候选池扩到 50：嵌入模型对中文口语的细粒度
                # 语义不够（目标常排在向量 top12 之外），靠一次 LLM 判定从池里挑。
                "top_k": self._DIARY_FACTUAL_POOL if strict else max(int(options.top_k), 3),
                "prefer_deep": True,
                "time_range_days": self._DIARY_SUPPLEMENT_DAYS,
            }
        )
        return self._append_view_recall(
            query,
            owner_key,
            diary_options,
            plan,
            results,
            view="diary",
            segment="diary_supplement",
            # 20 而不是 5（2026-11-10 真实走查实测）：同一用户的近期日记条目多、
            # 内容同质（都是「用户：…；助手：…」），目标常常排在 6 名之外——
            # 只补 5 条会让目标连 rerank 都进不去（8 条失败里 8 条是 rank=0）。
            # 严格模式（事实类提问）只取前 3 条且要求分数接近最高分。
            max_items=3 if strict else 20,
            max_age_days=self._DIARY_SUPPLEMENT_DAYS,
            min_relative_ratio=self._DIARY_FACTUAL_RATIO if strict else None,
            judge_llm=strict and self._DIARY_JUDGE_ENABLED,
            # strict（事实类提问）下排除纯问句日记：旧问句与查询字面几乎相同，
            # 会挤满名额把真正能回答的画像记忆挡掉（2026-12-01 生产实测）。
            # 回顾类查询（非 strict）**不排除**——它们要的就是日记流水。
            strict=strict,
        )

    def _append_view_recall(
        self,
        query: str,
        owner_key: str,
        options: RetrievalOptions,
        plan,
        results: list[RetrievalResult],
        *,
        view: str,
        segment: str,
        max_items: int,
        max_age_days: Optional[int] = None,
        min_relative_ratio: Optional[float] = None,
        judge_llm: bool = False,
        strict: bool = False,
    ) -> list[RetrievalResult]:
        """补充召回的唯一实现（episode / diary 共用）。

        视图外的记忆在「主视图不含它」时由这里补：深检按语义排序，相关性交给
        rerank 判定，这里只挡掉完全无分的候选与（可选）超出时间窗的候选。
        """
        if view in plan.views or not getattr(plan, "allow_digest_fallback", False):
            return results
        try:
            extra = self._system2_deep_search(query, owner_key, options)
        except Exception:
            logger.warning(
                "_append_view_recall(%s): 补充召回失败（不影响主结果）", view, exc_info=True
            )
            return results
        cutoff = None
        if max_age_days:
            from datetime import timedelta

            cutoff = datetime.now(UTC) - timedelta(days=int(max_age_days))
        seen = {item.memory_id for item in results}
        picked: list[RetrievalResult] = []
        # 严格模式：只保留与最高分接近的候选（事实类提问补 diary 时用）。
        # 用**相对**比例而不是绝对 min_score——不同通道分数语义不同（向量 cos /
        # BM25 / rerank），绝对值不可比。
        strict_threshold = 0.0
        if min_relative_ratio is not None and extra:
            top = max(float(getattr(item, "score", 0.0) or 0.0) for item in extra)
            strict_threshold = top * float(min_relative_ratio)
        # LLM 相关性判定（一次调用）：嵌入模型对中文口语区分度不够时，从扩大后的
        # 候选池里按语义挑。**失败返回 None → 回退上面的相对分数门槛**（不静默漏召）。
        if judge_llm and extra:
            from internal.service.memory.relevance_judge import MemoryRelevanceJudge

            judged = MemoryRelevanceJudge().pick(
                query,
                [
                    (str(item.memory_id), str(getattr(item, "content", "") or ""))
                    for item in extra
                ],
            )
            if judged is not None:
                extra = [item for item in extra if str(item.memory_id) in judged]
                # 判过了就不再叠加分数门槛：LLM 已按语义确认过相关性
                strict_threshold = 0.0
                logger.info(
                    "_append_view_recall(%s): LLM 判定保留 %d/%d 条",
                    view,
                    len(extra),
                    len(judged),
                )
        for item in extra:
            if item.memory_id in seen:
                continue
            # 2026-11-09 实测：`score >= plan.min_score` 会把「与问题字面无关但语义相关」
            # 的候选提前滤掉（事实类提问的视图不含 episodes，全靠这条补召）；
            # 相关性交给 rerank 判定，这里只挡掉完全无分的候选。
            score = float(getattr(item, "score", 0.0) or 0.0)
            if score <= 0.0:
                continue
            if strict_threshold > 0.0 and score < strict_threshold:
                continue
            # 时间窗在**聚合处**统一兜底：各通道对 time_cutoff 的支持不一致
            # （词面倒排没有时间维度、问法向量通道此前也没接），不能让某个分支
            # 绕过时间窗。
            ts = getattr(item, "timestamp", None)
            if cutoff is not None and isinstance(ts, datetime):
                ts_aware = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
                if ts_aware < cutoff:
                    continue
            # 纯问句日记不参与召回（2026-12-01 生产实测缺陷）。
            #
            # ## 缺陷
            #
            # 日记把「用户问过：我团队几个人？」原样存成一条向量化记忆。
            # 用户重复问同一件事时，这条旧问句与查询**几乎同字面**，词面/向量
            # 得分都接近 1.0，必然排在第一；而真正能回答它的画像记忆
            # （`relationship`：「手底下带了六个人」）字面不同，排名靠后——
            # 名额被自己的问句占满，Agent 于是回答「查不到你团队的记录」。
            #
            # 生产实测：qaclean5 上「团队」相关日记 5 条、relationship 记忆 1 条，
            # 召回结果第一条就是 `用户问过：我团队几个人？靠谱吗？`
            #
            # ## 判据
            #
            # 只排除**纯问句**：以「用户问过：」开头且没有图片/语音/视频附注。
            # 带附注的日记必须保留（那是用户发来的真实内容，换说法还要召回）。
            #
            # ⚠️ **只在 strict（事实类提问）下排除**（2026-12-01）。
            # 回顾类查询（「我今天做了什么」「最近忙什么」）本来就要看日记流水，
            # 问句流水正是它们要的内容——在非 strict 下排除会让这类查询**补不到
            # 任何日记**（实测让 `test_reflection_query_supplements_diaries`
            # 直接返回空）。
            if (
                strict
                and view == "diary"
                and _is_pure_question_diary(str(getattr(item, "content", "") or ""))
            ):
                continue
            item.metadata = {**(item.metadata or {}), "recall_segment": segment}
            picked.append(item)
            seen.add(item.memory_id)
            # episode 上限 50（2026-11-09 实测：只补 6 条会把排第 7 的目标丢掉）；
            # diary 上限 5（近期流水同质化高，补太多会挤占主召回）。
            if len(picked) >= max_items:
                break
        if picked:
            logger.info(
                "_append_view_recall(%s): 补充召回 %d 条 owner=%s query=%r",
                view,
                len(picked),
                owner_key,
                str(query or "")[:40],
            )
        return results + picked

    @staticmethod
    def _clarify_label(content: str) -> str:
        """把一条记忆内容压成卡片上的短标签（≤28 字）。"""
        text = str(content or "").strip()
        if text.startswith("用户："):
            text = text.split("；助手：")[0][3:]
        text = " ".join(text.split())
        return text[:28]

    def _detect_clarify(self, query: str, results: list, plan) -> dict:
        """判断「这句提问是否模糊到该反问」，是则给出 A/B 候选。

        为什么这么做（2026-11-11 实测）：rerank top1 低于 1% 时，召回列表里
        **最相关的那条也是错的**（正常召回 top1 在 2%–90%）。此时硬猜一个答案只会
        误导，反问 + 三选一更接近人的行为。

        只给**候选标签**（mememory 内容的短版本），不带任何展示文案：标题与按钮
        由前端按 i18n 渲染；点击后前端把「关于「标签」，原问题」作为新消息发送。
        """
        if not results or plan is None:
            return {}
        # 寒暄/元问题/自省不需要澄清（本来就不针对某件事）
        intent = str(getattr(plan, "intent", "") or "")
        if intent in ("greeting", "meta", "reflection"):
            return {}
        # 任务执行类（action）不走记忆澄清：这类短句是**对上一轮任务的继续修改**，
        # 指代对象在对话上下文里（"第二种""大概要多少""再短一点"），
        # 而本方法的候选只能来自**记忆召回结果**——两者不同源，必然给不出对得上的选项。
        # 实测（2026-11-30 生产 run 6fbca9fa）：用户前一轮收到"瓷砖和乳胶漆"清单，
        # 接着说"第二种多算点损耗"，被弹澄清卡，选项是「用户姓李，从事装修行业…」
        # 和「先出通用框架…」——完全无关，用户原话「这不是拿我寻开心吗」。
        # 同一句话在有对话上下文的干净会话里能正确解成"乳胶漆"，证明能力没问题，
        # 是这里的层级错配：记忆层无权判断「任务内的指代」是否模糊。
        if intent == "action":
            return {}
        text = str(query or "").strip()
        if not text or len(text) > 24:
            return {}
        # temporal 只排除**真正的回顾问句**（「我昨天做了什么」直接走时间线）；
        # 不能整体排除——「最近最要紧的事顺吗」含「最近」也被判成 temporal，
        # 但它问的是「事情顺不顺」，正是需要澄清的模糊指代。
        if intent == "temporal" and any(
            marker in text
            for marker in ("做了什么", "干了什么", "聊了什么", "说了什么", "发生过什么")
        ):
            return {}
        scores = [
            float((getattr(r, "metadata", None) or {}).get("rerank_score") or 0.0)
            for r in results
        ]
        if not any(score > 0 for score in scores):
            return {}  # rerank 没跑（未配置/失败）→ 不做判断
        cfg = getattr(settings, "retrieval", None)
        top1_max = float(getattr(cfg, "clarify_top1_max", 0.01) or 0.01)
        want = int(getattr(cfg, "clarify_options", 2) or 2)
        if max(scores) >= top1_max:
            return {}
        ranked = sorted(zip(scores, results), key=lambda pair: -pair[0])
        options: list[dict] = []
        for _, item in ranked:
            label = self._clarify_label(str(getattr(item, "content", "") or ""))
            if not label or any(o["label"] == label for o in options):
                continue
            options.append({"id": chr(ord("A") + len(options)), "label": label})
            if len(options) >= want:
                break
        if len(options) < 2:
            return {}
        return {"reason": "ambiguous_query", "query": text, "options": options}

    @staticmethod
    def _is_policy_recall(result) -> bool:
        """是否是「策略性召回」——不吃 rerank 相关性门槛的候选。

        两类：
        - ``is_old_memory``：冷层显式深回忆，时间衰减必然低分，但它是唯一证据；
        - ``recall_segment == "episode_supplement"``：画像视图下的 episode 补召，
          已由 ``plan.min_score`` 在混合分量纲上筛过一遍（最多 3 条），再用 rerank
          概率门槛二次过滤等于双闸门——实测「前缀是动物名吗」的目标 episode 被
          bge 给 8e-4（低于绝对下限 1e-3）后整条注入变空。
        """
        metadata = getattr(result, "metadata", None) or {}
        # 2026-11-28 审计：episode 补召此前也走白名单，实际最多 200 条且未过
        # plan.min_score，rerank 判「全都不相关」时仍会被注入。白名单只保留
        # 冷层显式深回忆（时间衰减必然低分、但它是唯一证据）。
        return bool(metadata.get("is_old_memory"))

    @staticmethod
    def _result_memory_type(result) -> str:
        """从检索结果元数据取记忆类型（goal / 画像证据过滤用）。"""
        metadata = getattr(result, "metadata", None) or {}
        return str(
            metadata.get("memory_type")
            or metadata.get("event_type")
            or metadata.get("explicit_category")
            or ""
        ).lower()

    @classmethod
    def _is_profile_evidence(cls, result) -> bool:
        """是否是「画像证据」：落库画像节点，或带 explicit_category 的显式陈述。

        外部资讯查询放开 episodes 视图后，用本判定把**已知**的普通活动流水
        （memory_type=episode/diary、无 explicit_category）挡在外面——它们不是
        用户偏好。

        来源标注缺失（memory_type / explicit_category / labels 全空，如聚合通道
        或调用方自建的 RetrievalResult）时无法证明它是活动流水，**不得据此误杀**：
        交给 ``MemoryRecallPlan.matches_external_topic``（唯一权威的主题相关性
        判定）裁决。历史缺陷：这里对空标注一律返回 False，导致「写新闻偏好、
        查新闻」被整批丢弃，正是 AGENTS.md 禁止的「新闻查询不召回记忆」。
        """
        metadata = getattr(result, "metadata", None) or {}
        memory_type = cls._result_memory_type(result)
        if memory_type in {"preference", "habit", "identity", "goal", "capability"}:
            return True
        if metadata.get("explicit_category"):
            return True
        labels = {str(label) for label in (metadata.get("labels") or [])}
        if labels & {"User", "Trait", "Preference"}:
            return True
        return not memory_type and not labels

    def apply_recall_plan(self, plan, results) -> list[RetrievalResult]:
        """按 plan 过滤候选（所有入口共用的唯一实现）。

        顺序：画像证据 → 主题相关性 → include_goals=false 时剔除目标类 →
        相对相关性门槛。``min_score`` / ``score_ratio`` / ``topic_terms`` /
        ``include_goals`` 全部来自 plan，调用点不得再各自写一套过滤。
        """
        candidates = list(results or [])
        if plan is None:
            return candidates
        if plan.profile_only:
            candidates = [
                item
                for item in candidates
                if self._is_profile_evidence(item)
                and plan.matches_external_topic(
                    str(getattr(item, "content", "") or ""),
                    float(getattr(item, "score", 0.0) or 0.0),
                )
            ]
        else:
            # 普通查询：深检（System 2）已经按「语义 + BM25 + 图扩展 + 显著性」
            # 混合评分并排序，这里**不再叠加字面主题过滤**。
            #
            # 2026-11-06 实测（60 条跨用户评估集）：深检命中 96.7%，注入只有
            # 38.3%；19 条空注入里 11 条是「深检有、被 matches_query_topic 的
            # 字面/绝对分门槛全滤成空」（如「Python 后端框架」vs 记忆「用 Python
            # 和 TypeScript」）。防无关注入由后续 min_score + score_ratio 兜住
            # （「同档噪声只留 top」的测试仍通过）；外部资讯仍走上面的主题过滤，
            # 冷层召回仍用 matches_query_topic（冷层分数天然低，需要主题约束）。
            candidates = list(candidates)
        if not plan.include_goals:
            candidates = [
                item for item in candidates if self._result_memory_type(item) != "goal"
            ]
        if not candidates:
            return []
        # 相关性门槛必须与「排序权威」同量纲（2026-11-07 实测修正）：
        # 交叉编码器重排后，``item.score`` 仍是混合分（0.36–0.56 窄带），而排序已按
        # rerank 分（1e-5 ~ 0.9）决定。此时再用混合分的相对门槛，会把 rerank 排第 1
        # 的候选按「混合分只有最高分的 80%」滤掉——40 条失败样本里 33 条正是这样丢的。
        # rerank 已给出相关性判定，门槛改用它的**相对下限**（低于最高分 2% 视为无关，
        # bge 对无关项给 1e-5 量级，与相关项天然分离）。
        rerank_scores = [
            float((getattr(item, "metadata", None) or {}).get("rerank_score") or 0.0)
            for item in candidates
        ]
        reranked = any(
            (getattr(item, "metadata", None) or {}).get("rerank_score") is not None
            for item in candidates
        )
        if reranked:
            top_rr = max(rerank_scores, default=0.0)
            rerank_cfg = getattr(settings, "rerank", None)
            floor_ratio = float(getattr(rerank_cfg, "floor_ratio", 0.02) or 0.02)
            # 绝对下限同样必要：相对下限只能砍掉「明显不如第一名」的候选，若整批
            # 候选都与问题无关（如「量子纠缠退相干」vs「用户喜欢蓝色」），相对门槛
            # 会把噪声全部留下。交叉编码器给无关项的是 1e-5 量级的概率，1e-3
            # （0.1%）即为「模型认为基本不相关」的判据。
            floor_abs = float(getattr(rerank_cfg, "floor_absolute", 0.001) or 0.001)
            threshold = max(top_rr * floor_ratio, floor_abs)
            return [
                item
                for item, score in zip(candidates, rerank_scores)
                if score >= threshold or self._is_policy_recall(item)
            ]

        # 语义门槛必须作用在**语义分**上：`min_score`/`semantic_floor` 是按
        # embedding 相似度标定的，而 `item.score` 在深检后是混合分（0.36–0.56
        # 窄带，2026-11-28 审计）。向量/问法通道写入 semantic_score 后用它；
        # lexical/graph 通道没有余弦分，回退各自归一化后的 score。
        def _semantic_score(item) -> float:
            metadata = getattr(item, "metadata", None) or {}
            value = metadata.get("semantic_score")
            if value is not None:
                return float(value)
            return float(getattr(item, "score", 0.0) or 0.0)

        scores = [_semantic_score(item) for item in candidates]
        top_score = max(scores, default=0.0)
        threshold = max(plan.min_score, top_score * plan.score_ratio)
        return [
            item for item, score in zip(candidates, scores) if score >= threshold
        ]

    def _touch_access_best_effort(self, results, owner_key: str) -> None:
        """回写命中节点的访问计数；失败只记日志，绝不影响召回。"""
        node_ids = [
            result.memory_id
            for result in results
            if result.memory_id and result.memory_id != "digest"
        ]
        if not node_ids:
            return
        try:
            touch_memory_access(self._get_driver(), owner_key, node_ids)
        except Exception:
            logger.warning(
                "记忆访问反馈回写失败（不影响召回）owner=%s", owner_key, exc_info=True
            )

    # =========================================================
    # 策略路由与对话召回（用户侧 / admin 侧共用）
    # =========================================================

    def route_policy(self, query: str, owner_key: str) -> RetrievalRoute:
        """按意图决定「走哪条路 + 限定哪些视图」（规则分类，不调用 LLM）。

        规则关键词匹配是微秒级，放进对话召回的 1.2s 预算里可忽略；LLM 分类只在
        ``PolicyRouter`` 显式启用时才会发生，此处固定 纯规则通道。
        任何异常退化为「不限视图 + 摘要优先」，与接线前的行为一致（fail-open）。

        Args:
            query: 用户查询文本
            owner_key: 记忆主体键（透传给 select_views；当前视图集合与主体无关）

        Returns:
            RetrievalRoute(intent, views, prefer_deep)
        """
        try:
            plan = MemoryRecallPolicy.build(query, owner_key)
            return RetrievalRoute(
                intent=plan.intent,
                views=list(plan.views),
                prefer_deep=plan.prefer_deep,
            )
        except Exception:
            logger.warning("route_policy: 意图分类失败，退化为默认路由", exc_info=True)
            return RetrievalRoute(intent="unknown", views=[], prefer_deep=False)

    def retrieve_for_chat(
        self,
        query: str,
        owner_key: str,
        *,
        # 注意：**生产对话路径显式传 top_k=assemble_max_items（默认 12）**（``confidential_gate.gated_recall``），
        # 且 ``_assemble_text`` 只组装前 5 条——本默认值只影响直连调用（脚本/测试/
        # 召回探针）。2026-11-07 曾把默认值 8→12 并归因「评估集准确率下降」，实为
        # 误判：评估脚本没走生产参数（当时用 max_chars=600），top_k 变化对生产注入
        # 没有任何影响。真正的注入瓶颈是排序质量（目标是否进前 5），不是 top_k。
        top_k: int = 8,
        max_chars: int = 600,
        access: Optional[ConfidentialAccess] = None,
        status: Optional[dict] = None,
        history: Optional[list[str]] = None,
        confirmation_hint: bool = True,
    ) -> str:
        """对话召回（用户侧 / admin 侧共用入口）：策略路由 → 系统 1/2 → 文本组装。

        顺序由意图决定（``PolicyRouter.should_use_system2``）：
        - ``prefer_deep``：先深检（按意图限定视图），深检为空才回退 Digest 摘要；
        - 否则：先 Digest 摘要（命中即返回），为空才深检。

        任一步异常都向上抛出由调用方 fail-open 兜底（召回绝不阻断对话）。

        Args:
            query: 用户查询文本
            owner_key: 记忆主体键
            top_k: 深检返回上限
            max_chars: 组装文本的字符上限
            access: 机密记忆放行策略（见 ``ConfidentialAccess``）。默认不放行——
                机密条目被移出注入文本，并在 ``status["withheld"]`` 回填结构化条目
                （含 memory_id 与脱敏预览），供上层发确认卡片。
            status: 可选出参 dict；回填 intent/views/prefer_deep/withheld
                （withheld 为 ``WithheldConfidential.to_dict()`` 列表）

        Returns:
            可注入的召回文本；无命中返回空串
        """
        access = access or ConfidentialAccess()
        plan = MemoryRecallPolicy.build(query, owner_key)
        route = RetrievalRoute(
            intent=plan.intent,
            views=list(plan.views),
            prefer_deep=plan.prefer_deep,
        )
        logger.info(
            "记忆召回路由 intent=%s views=%s prefer_deep=%s profile_only=%s",
            route.intent,
            ",".join(route.views) or "-",
            route.prefer_deep,
            plan.profile_only,
        )
        if status is not None:
            status.update(
                {
                    "intent": route.intent,
                    "views": list(route.views),
                    "prefer_deep": route.prefer_deep,
                    "profile_only": plan.profile_only,
                }
            )
        # 深检一律 prefer_deep=True：走到这里时路由已决定「要不要先看摘要」，
        # 由本方法自己控制顺序，不让 retrieve() 内部再插一次摘要快路径。
        #
        # 时间窗（2026-10-19）：日记是"今天/最近做了什么"的流水，必须按提问里的
        # 时间词收窄；事实类意图不加窗（早期事实不能被时间窗滤掉）。
        time_window = None
        if route.intent in ("temporal", "reflection"):
            from internal.service.memory.policy_router import resolve_time_window_days

            time_window = resolve_time_window_days(query)
        # 枚举/汇总型提问（「我有哪些偏好」「总结装修要求」）需要更宽的证据池；
        # 装配条数最多 32 条，仍受 max_chars 预算约束（2026-12-19 注入体积修复）。
        requested_top_k = int(top_k)
        if getattr(plan, "enumeration_recall", False):
            requested_top_k = max(requested_top_k, 32)
        options = RetrievalOptions(
            top_k=requested_top_k,
            budget_tokens=0,
            view_names=list(plan.views),
            prefer_deep=True,
            time_range_days=time_window,
        )

        def _prepare(results) -> list:
            """外部资讯只保留主题命中的画像；普通查询原样进入相关性门槛。"""
            candidates = list(results or [])
            if not plan.profile_only:
                return candidates
            kept = [
                item
                for item in candidates
                if plan.matches_external_topic(
                    str(getattr(item, "content", "") or ""),
                    float(getattr(item, "score", 0.0) or 0.0),
                )
            ]
            if status is not None:
                status["topic_terms"] = sorted(plan.topic_terms)
            return kept

        def _collect(results) -> tuple[list, list]:
            """切分机密并回填 status（withheld 是唯一的结构化出口）。

            **不再做相关性门槛**（2026-11-08 修正）：``retrieve()`` 里的
            ``apply_recall_plan`` 已经用「排序权威同量纲」的门槛过滤过一轮，这里再用
            混合分阈值滤一次会造成两套门槛打架——rerank 排进前 5 的候选被混合分的
            相对阈值二次丢弃（实测「我闲下来爱折腾什么」：retrieve 返回 top5 含目标，
            到注入文本时又被滤掉）。相关性判定只在 ``apply_recall_plan`` 一处。
            """
            candidates = list(results or [])
            allowed, withheld = self._split_confidential(candidates, access)
            if status is not None:
                status["withheld"] = [item.to_dict() for item in withheld]
                status["candidate_count"] = len(candidates)
                status["relevant_count"] = len(allowed)
                # 相关性门槛已上移到 apply_recall_plan（与 rerank 同量纲），
                # 这里不再回填 score_threshold（旧键保留会误导排查）
            return allowed, withheld

        # 「三年前的我」→ 按时间点重建当时的画像（不是当前画像，也不是活动时间线）
        try:
            from internal.service.memory.profile_as_of import (
                ProfileAsOfService,
                resolve_as_of,
            )

            as_of = resolve_as_of(query)
            if as_of is not None:
                as_of_text = ProfileAsOfService(
                    self._driver or self._get_driver()
                ).summarize(owner_key, as_of)
                if as_of_text:
                    if status is not None:
                        status["profile_as_of"] = as_of.isoformat()
                        status["withheld"] = []
                    return as_of_text[:max_chars]
        except Exception:
            logger.warning(
                "retrieve_for_chat: 历史画像读取失败（继续普通召回）", exc_info=True
            )

        # 时间/回顾类查询走确定性时间线（2026-11-05）：日记/摘要与查询文本
        # 没有共同词，BM25 短语召回恒空（实测「我昨天做了什么」= 0 条）。
        if route.intent in ("temporal", "reflection") and time_window:
            timeline_text = self._timeline_text(owner_key, time_window, query)
            if timeline_text:
                if status is not None:
                    status["timeline_days"] = time_window
                    status["withheld"] = []
                return timeline_text[:max_chars]

        if route.prefer_deep:
            allowed, withheld = _collect(
                _prepare(
                    self.retrieve(
                        query,
                        owner_key,
                        options,
                        plan=plan,
                        extra_queries=self._eager_queries(
                            query, history, owner_key=owner_key
                        ),
                        extra_query_provider=lambda: self._rewrite_extra_queries(
                            query, cache_scope=owner_key
                        ),
                        status=status,
                    )
                )
            )
            assemble_max_items = (
                requested_top_k if getattr(plan, "enumeration_recall", False) else 0
            )
            body = self._assemble_text(
                allowed, max_chars, max_items=assemble_max_items
            )
            # 外部资讯没有主题命中的画像时，宁可不用记忆；绝不回退整份 Digest
            # （Digest 会重新把视频/周报等无关画像塞回来）。
            if not body and plan.allow_digest_fallback:
                body = (self._system1_fast_path(query, owner_key, plan) or "")[:max_chars]
            return self._with_confidential_hint(
                body, withheld, confirmation_hint=confirmation_hint
            )

        digest = self._system1_fast_path(query, owner_key, plan)
        if digest:
            if status is not None:
                status["withheld"] = []
            return digest[:max_chars]
        allowed, withheld = _collect(
            _prepare(
                self.retrieve(
                    query,
                    owner_key,
                    options,
                    plan=plan,
                    extra_queries=self._eager_queries(
                        query, history, owner_key=owner_key
                    ),
                    extra_query_provider=lambda: self._rewrite_extra_queries(
                        query, cache_scope=owner_key
                    ),
                    status=status,
                )
            )
        )
        return self._with_confidential_hint(
            self._assemble_text(
                allowed,
                max_chars,
                max_items=(
                    requested_top_k if getattr(plan, "enumeration_recall", False) else 0
                ),
            ),
            withheld,
            confirmation_hint=confirmation_hint,
        )

    @staticmethod
    def _needs_rewrite_escalation(results: list, plan) -> bool:
        """原查询是否「没有一条像样的命中」——是才值得用改写查询补候选。

        判据（有 rerank 分时用 rerank 概率，否则退回混合分）：
        - 没有结果 → 需要；
        - 最高分低于阈值（rerank < ``escalate_below``，或混合分 < ``plan.min_score``）
          → 需要。bge 对无关项给 1e-5 量级、相关项 0.03+，0.02 是「全都基本不相关」。
        """
        if not results:
            return True
        rerank_scores = [
            float((getattr(item, "metadata", None) or {}).get("rerank_score"))
            for item in results
            if (getattr(item, "metadata", None) or {}).get("rerank_score") is not None
        ]
        if rerank_scores:
            floor = float(
                getattr(getattr(settings, "rerank", None), "escalate_below", 0.02) or 0.02
            )
            return max(rerank_scores) < floor
        min_score = float(getattr(plan, "min_score", 0.2) or 0.2)
        return max(float(getattr(item, "score", 0.0) or 0.0) for item in results) < min_score

    def _union_extra_queries(self, results, extra_queries, owner_key, search_options):
        """把附加查询的候选按 memory_id 并集到已有结果（只做加法）。"""
        merged = list(results or [])
        seen_ids = {str(getattr(r, "memory_id", "")) for r in merged}
        for extra_query in extra_queries:
            if not extra_query:
                continue
            try:
                extra_results = self._system2_deep_search(
                    extra_query, owner_key, search_options
                )
            except Exception:
                logger.warning(
                    "多查询召回：附加查询检索失败（忽略）query=%r",
                    extra_query,
                    exc_info=True,
                )
                continue
            for item in extra_results:
                mid = str(getattr(item, "memory_id", ""))
                if not mid or mid in seen_ids:
                    continue
                seen_ids.add(mid)
                merged.append(item)
        return merged

    def _eager_queries(
        self, query: str, history: Optional[list[str]], *, owner_key: str = ""
    ) -> Optional[list[str]]:
        """本轮无条件附加查询：有对话历史走指代消解，否则判断跨语言翻译。"""
        if history:
            return self._coref_queries(query, history, cache_scope=owner_key)
        return self._crosslingual_queries(query, cache_scope=owner_key)

    @staticmethod
    def _is_crosslingual_query(query: str) -> bool:
        """判断是否为英文/混合语言主导的提问（需要翻译成中文再检索）。"""
        text = str(query or "")
        latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
        cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
        return latin >= 6 and latin >= max(6, cjk * 2)

    def _crosslingual_queries(
        self, query: str, *, cache_scope: str = ""
    ) -> Optional[list[str]]:
        """跨语言查询改写：英文/混合语言 → 中文检索查询（与查询改写共用快速模型）。"""
        if not self._is_crosslingual_query(query):
            return None
        try:
            if self._query_rewriter is None:
                from internal.service.memory.query_rewriter import MemoryQueryRewriter

                self._query_rewriter = MemoryQueryRewriter()
            translated = self._query_rewriter.translate_to_chinese(
                query, cache_scope=cache_scope
            )
        except Exception:
            logger.warning("跨语言查询翻译失败（按原查询处理）", exc_info=True)
            translated = None
        translated = str(translated or "").strip()
        if not translated or translated == str(query or "").strip():
            return None
        return [translated]

    def _coref_queries(
        self, query: str, history: Optional[list[str]], *, cache_scope: str = ""
    ) -> Optional[list[str]]:
        """指代消解：追问本身没有内容词，补全后的查询才是本轮真正该检索的那句。

        与查询改写的区别：改写是「弱命中时换个说法再试」（兜底、惰性），
        消解是「把指代补全」（主查询、无条件并集）。
        """
        if not history:
            return None
        try:
            if self._query_rewriter is None:
                from internal.service.memory.query_rewriter import MemoryQueryRewriter

                self._query_rewriter = MemoryQueryRewriter()
            resolved = self._query_rewriter.resolve(
                query, history, cache_scope=cache_scope
            )
        except Exception:
            logger.warning("指代消解失败（按单轮处理）", exc_info=True)
            resolved = None
        if resolved:
            return [resolved]
        # 确定性兜底（2026-11-10 实测）：消解可能「无产出」——模型认为无需改写、
        # 输出与原句相同（`_normalize` 视为无效）、超时或并发超限。此时追问本身
        # 常无内容词（「那条线住哪方便？」「那留存怎么拆？」），直接拿原句检索必然
        # 空手。用「上一轮用户提问 + 本轮追问」拼一个查询：只带回复述上一轮已有的
        # 词，**不生成任何新事实**，作为附加查询并集召回（不替换主查询）。
        prev = next(
            (
                h.split("：", 1)[1].strip()
                for h in reversed(history or [])
                if isinstance(h, str) and h.startswith("用户：") and "：" in h
            ),
            "",
        )
        if not prev and history:
            prev = str(history[-1] or "").strip()
        if prev and prev != str(query or "").strip():
            return [f"{prev} {str(query or '').strip()}".strip()]
        return None

    def _rewrite_extra_queries(
        self, query: str, *, cache_scope: str = ""
    ) -> Optional[list[str]]:
        """多查询召回的附加查询；改写不可用/超时/无变化时返回 None（退回单查询）。

        只在**真正要走深检**的分支调用（摘要快路径命中时不做无谓的模型调用）。
        改写是增强项：任何异常都在 ``MemoryQueryRewriter`` 内部吞掉并返回 None。
        """
        try:
            if self._query_rewriter is None:
                from internal.service.memory.query_rewriter import MemoryQueryRewriter

                self._query_rewriter = MemoryQueryRewriter()
            rewritten = self._query_rewriter.rewrite(query, cache_scope=cache_scope)
        except Exception:
            logger.warning("多查询召回：改写失败（退回单查询）", exc_info=True)
            return None
        return [rewritten] if rewritten else None

    @staticmethod
    def _split_confidential(results, access: ConfidentialAccess):
        """按敏感度分级切分召回结果（机密默认不注入，用户确认/授权后才读取）。

        机密 = 身份证号 / 手机号 / 银行卡号 / 密码 / 验证码 / 密钥（见 sensitivity 模块）。
        普通记忆**不受任何影响**——这是"不让用户为日常记忆反复确认"的落点。
        判定复用写入侧同一张正则表（单一事实源），因此无需改四条召回通道的 SQL/Cypher。

        放行判定统一走 ``ConfidentialAccess.allows(memory_id)``：对话中明确确认
        （allow_all）与卡片授权（id 白名单）在此汇合，只有一处判定。
        """
        from internal.service.memory.confidential_content_service import (
            ConfidentialContentService,
        )
        from internal.service.memory.sensitivity import classify, is_confidential

        allowed: list = []
        withheld: list[WithheldConfidential] = []
        for item in results or []:
            content = str(getattr(item, "content", "") or "")
            memory_id = str(getattr(item, "memory_id", "") or "")

            # 小钰主动写入的机密记忆：content 是 Fernet 密文。先按密文标记
            # 判定为机密，授权后才解密；未授权时只给占位预览，绝不注入密文。
            if ConfidentialContentService.is_encrypted_content(content):
                if not access.allows(memory_id):
                    withheld.append(
                        WithheldConfidential(
                            memory_id=memory_id,
                            types=("secret",),
                            label="机密信息",
                            preview=ConfidentialContentService.MASKED_PLACEHOLDER,
                        )
                    )
                    continue
                item.content = ConfidentialContentService.decode(content)
                allowed.append(item)
                continue

            level, types = classify(content)
            if is_confidential(level) and not access.allows(memory_id):
                withheld.append(
                    WithheldConfidential(
                        memory_id=memory_id,
                        types=tuple(types),
                        label=sensitivity_label(types),
                        preview=redacted_preview(content),
                    )
                )
                continue
            allowed.append(item)
        return allowed, withheld

    @staticmethod
    def _with_confidential_hint(
        text: str, withheld: list, *, confirmation_hint: bool = True
    ) -> str:
        """机密记忆被暂缓时给模型的提示：先请用户确认，别声称"没有任何记录"。"""
        if not withheld:
            return text

        labels = sensitivity_label([t for item in withheld for t in item.types])
        logger.warning(
            "记忆召回命中 %d 条机密记忆（%s），已按隐私策略暂不注入",
            len(withheld),
            labels,
        )
        if confirmation_hint:
            hint = (
                f"（系统提示：本次命中 {len(withheld)} 条机密记忆（{labels}），按隐私策略已暂不注入；"
                "系统已向用户发出确认卡片，请提示他点「允许读取」后再问一次；他确认后系统会自动把该记忆注入你的上下文，"
                "你无需调用任何工具即可直接回答。不要声称\"没有任何记录\"。）"
            )
        else:
            # persona / 访客等无确认卡片通道的入口：不得声称「已发卡片」
            # （2026-11-28 审计：模型会让访客去点一个不存在的确认）。
            hint = (
                f"（系统提示：本次命中 {len(withheld)} 条机密记忆（{labels}），按隐私策略已暂不注入；"
                "当前入口无法发起授权确认，请告知用户在主对话中确认后再询问，"
                "不要声称\"没有任何记录\"。）"
            )
        joiner = chr(10)
        return (text + joiner + hint) if text else hint

    @staticmethod
    def _assemble_text(
        results, max_chars: int, per_item: int = 0, max_items: int = 0
    ) -> str:
        """把检索结果组装为可注入文本（保留命中原文，逐条截断）。

        cold 层命中加「（较早记忆）」前缀：让模型知道这是远期证据，不能当成
        当前事实/现状直接断言（冷层由显式深回忆第二段召回，见 ``_append_cold_recall``）。

        每条再带「（记录于 YYYY-MM-DD）」锚点（2026-11-24 I-001）：记忆原文可能
        含「后天/下周X」，没有记录日期时模型无法换算，实测把已过去说成明天。

        ``per_item`` 默认取 ``settings.retrieval.assemble_per_item``（默认 600），
        不再硬编码，便于按注入预算 A/B 与配置化。
        """
        from internal.core.agent.business_time import business_now
        from internal.lib.relative_time import business_date_text

        try:
            tz = business_now().tzinfo
        except Exception:
            tz = None
        limit = int(max_items or getattr(settings.retrieval, "assemble_max_items", 12) or 12)
        per_item = int(
            per_item
            or getattr(settings.retrieval, "assemble_per_item", 600)
            or 600
        )
        lines = []
        for item in (results or [])[:limit]:
            raw_text = str(getattr(item, "content", "") or "").strip()
            text = _annotate_update_statements(raw_text)[:per_item]
            if not text:
                continue
            metadata = getattr(item, "metadata", None) or {}
            recorded = ""
            if not metadata.get("timestamp_estimated"):
                recorded = business_date_text(getattr(item, "timestamp", None), tz=tz)
            if recorded:
                text = f"（记录于 {recorded}）{text}"
            if metadata.get("is_old_memory"):
                text = f"（较早记忆）{text}"
            lines.append(text)
        return "\n".join(lines)[:max_chars]

    @staticmethod
    def _resolve_view_filter(
        view_names: Optional[list[str]],
    ) -> Optional[tuple[set[str], set[str], set[str]]]:
        """``view_names`` → (允许标签集, 允许 pg memory_type 集, Episode 画像类型集)。

        - 空/None → 返回 None，表示**不限视图**（保持接线前行为）；
        - 非空 → 开启限制：未知视图名忽略并告警；三个集合全空时（全部非法）
          由各分支按「无候选」处理（fail-closed，避免静默退化成全量）。

        第三项是 Neo4j 图分支的补充白名单：写入路径把 identity/preference 等
        画像记忆落在 ``:Episode`` 标签上，只按标签过滤会与 pg 分支口径不一致
        （PG 能召回、图不能）。
        """
        names = [str(v).strip() for v in (view_names or []) if str(v).strip()]
        if not names:
            return None

        from internal.service.memory.policy_router import PREDEFINED_VIEWS

        labels: set[str] = set()
        pg_types: set[str] = set()
        episode_types: set[str] = set()
        for name in names:
            profile = PREDEFINED_VIEWS.get(name)
            if profile is None:
                logger.warning("_resolve_view_filter: 未知视图名已忽略: %s", name)
                continue
            labels.update(profile.node_labels)
            pg_types.update(profile.pg_memory_types)
            episode_types.update(profile.episode_memory_types)
        return labels, pg_types, episode_types

    @staticmethod
    def _node_in_views(
        node_labels,
        view_filter: Optional[tuple[set[str], set[str], set[str]]],
        node_props: Optional[dict] = None,
    ) -> bool:
        """图扩展节点的视图归属判定（view_filter 为 None 时一律放行）。

        ``node_props`` 提供 ``memory_type`` 时，同时认「Episode + 画像类型」的
        补充白名单；未提供属性时退回纯标签判定（不误杀）。
        """
        if view_filter is None:
            return True
        allowed = view_filter[0]
        episode_types = view_filter[2]
        labels = set(node_labels or [])
        if labels & allowed:
            return True
        if episode_types and "Episode" in labels and node_props:
            return str(node_props.get("memory_type") or "").lower() in episode_types
        return False

    @staticmethod
    def _resolve_time_cutoff(time_range_days: Optional[int]) -> Optional[datetime]:
        """``time_range_days`` → 时间下界（UTC）；未设置返回 None（不限时间）。"""
        if not time_range_days or int(time_range_days) <= 0:
            return None
        from datetime import timedelta

        return datetime.now(UTC) - timedelta(days=int(time_range_days))

    @staticmethod
    def _view_label_clause(
        alias: str, view_filter: Optional[tuple[set[str], set[str], set[str]]]
    ) -> str:
        """生成 Cypher 标签谓词。

        普通视图：``AND (node:`Episode` OR node:`Entity`)``；
        带 ``episode_memory_types`` 的视图（profile）：
        ``AND ((node:`User` OR ...) OR (node:`Episode` AND node.memory_type IN [...]))``。

        标签/类型均取自 PREDEFINED_VIEWS 的内部常量（非用户输入），仍按标识符处理；
        view_filter 为 None 时返回空串（不限视图）。
        """
        if view_filter is None:
            return ""
        labels = sorted(view_filter[0])
        episode_types = sorted(view_filter[2])
        parts = [f"{alias}:`{lbl}`" for lbl in labels]
        if episode_types:
            placeholders = ", ".join(f"'{t}'" for t in episode_types)
            parts.append(f"({alias}:`Episode` AND {alias}.memory_type IN [{placeholders}])")
        if not parts:
            return "AND false"
        return "AND (" + " OR ".join(parts) + ")"

    @staticmethod
    def _recallable_clause(alias: str, tier_mode: str = "hot_warm") -> str:
        """图节点「可召回」判据（遗忘的唯一权威谓词）。

        所有走 Neo4j 的分支（BM25 / 社区主题 / 图扩展节点实体化）必须复用本谓词：
        已失效、已取代/废弃、软删的节点一律不可召回。
        ``tier_mode`` 是层级范围的唯一开关：
        - ``hot_warm``（默认）：冷层不参与常规召回；
        - ``cold``：只取冷层（显式深回忆第二段）；
        - ``all``：不限层级（内部诊断/测试）。
        历史上只有 BM25 分支带 tier 过滤，图扩展与社区分支可以绕过——冷记忆会从
        旁路重新进入结果，遗忘等于没发生。
        """
        return (
            f"coalesce({alias}.is_active, true) <> false "
            f"AND {alias}.t_invalidated_at IS NULL "
            # `aggregated`（2026-11-13）：已并入「阶段性事实」的流水条目。它们仍作为
            # 证据保留（story/timeline 视图可见），但**不得参与常规召回**——否则
            # 主题聚合等于没做（密度不降、目标继续被同主题流水淹没）。
            f"AND ({alias}.status IS NULL OR NOT ({alias}.status IN "
            f"['superseded', 'deprecated', 'aggregated'])) "
            f"AND {MemoryRetriever._tier_clause(alias, tier_mode)}"
        )

    @staticmethod
    def _tier_clause(alias: str, tier_mode: str = "hot_warm") -> str:
        """层级范围谓词（唯一开关；图分支与 SQL 分支共用同一语义）。"""
        return {
            "cold": f"{alias}.storage_tier = 'cold'",
            "all": "true",
        }.get(
            tier_mode,
            f"({alias}.storage_tier IS NULL OR {alias}.storage_tier IN ['hot', 'warm'])",
        )

    def _timeline_text(
        self, owner_key: str, days: int, query: str = "", max_chars: int = 900
    ) -> str:
        """按时间窗读取日记/摘要（时间线通道，单一实现）。

        「昨天/今天/前天」用**精确单日**而非窗口：时间窗规则里「昨天」=2 天
        是为了覆盖跨零点，但回答「昨天做了什么」不该把今天的记录也带出来。
        """
        try:
            from datetime import timedelta

            from internal.service.memory.diary_timeline import DiaryTimeline

            timeline = DiaryTimeline(self._driver or self._get_driver())
            today = datetime.now(UTC).date()
            text = str(query or "")
            start_day = end_day = None
            if "昨天" in text or "昨日" in text:
                start_day = end_day = (today - timedelta(days=1)).isoformat()
            elif "今天" in text or "今日" in text:
                start_day = end_day = today.isoformat()
            elif "前天" in text:
                start_day = end_day = (today - timedelta(days=2)).isoformat()
            entries = timeline.query(
                owner_key,
                days=days,
                start_day=start_day,
                end_day=end_day,
            )
            return timeline.assemble(entries, max_chars=max_chars)
        except Exception:
            logger.warning("_timeline_text: 时间线读取失败（回退语义检索）", exc_info=True)
            return ""

    # =========================================================
    # System 1: Digest 缓存快速路径
    # =========================================================

    def _system1_fast_path(
        self,
        query: str,
        owner_key: str,
        plan: Optional[MemoryRecallPlan] = None,
    ) -> Optional[str]:
        """检查 Digest 缓存是否足够，足够则直接返回。

        若 digest_manager 可用，则返回 Digest 文本作为快速路径结果。
        对话链路（AssistantAgentService 的早启动句柄 / ``user_memory_recall``）
        与 REST /memory/retrieve 均会优先走本快速路径。

        ``plan`` 非空时按 plan 判断摘要是否适用于本次查询（外部资讯、无关主题
        一律不命中）；为空时保持历史语义（只做「有无实质内容」判定）。

        Args:
            query: 查询文本
            owner_key: 记忆主体键（用户主体为裸 UUID，见 MemoryOwnerKey）
            plan: 召回计划（System1 闸门的唯一判据）

        Returns:
            Digest 文本或 None
        """
        if self._digest_manager is None:
            return None

        try:
            # allow_rebuild=False：召回主路径绝不阻塞在 14–21s 的重建上
            # （重建由 Celery 在写入后异步完成，见 DigestManager.invalidate）
            digest_text = self._digest_manager.get_digest(
                owner_key, allow_rebuild=False
            )
            # 是否有实质内容由 ``digest_has_substance`` 单点判定（占位摘要/纯
            # 元数据行都会返回 False）。历史缺陷：这里另加了 ``len > 50`` 的
            # 字符数门槛，导致「用户画像：偏好：最喜欢蓝色 + 近期事件」这类
            # 真实但简短的摘要被当成未命中（self_reference 查询因此拿不到
            # Digest，表现为 0 条召回）。同一语义不得有第二套门槛。
            if digest_text and digest_has_substance(digest_text):
                if plan is not None and not plan.digest_allowed(digest_text):
                    logger.info(
                        "_system1_fast_path: 摘要与查询主题无关，按未命中处理 owner=%s query=%r",
                        owner_key,
                        str(query or "")[:40],
                    )
                    return None
                return digest_text
            if digest_text:
                logger.info(
                    "_system1_fast_path: Digest 无实质内容，按未命中处理 owner=%s", owner_key
                )
        except Exception:
            logger.warning(
                "_system1_fast_path: Digest 获取失败 owner=%s", owner_key, exc_info=True
            )

        return None

    # =========================================================
    # System 2: 深度搜索
    # =========================================================

    def _system2_deep_search(
        self,
        query: str,
        owner_key: str,
        options: RetrievalOptions,
    ) -> list[RetrievalResult]:
        """TKG 粗召回 + 向量精召回 + 主题召回 + 图扩展 + 混合评分 + 早停。

        步骤:
            ① TKG BM25 粗召回 → all_candidates dict
            ② 向量精召回 → 合并候选（同 id 取最大分，标记 hybrid）
            ③ Community 主题级召回 → 匹配主题并入候选作为图扩展起点
            ④ 图扩展 → 新增节点加入候选
            ⑤ 混合评分 + 时间衰减 → 最终 score
            ⑥ 排序 + 早停截断
        """
        top_k = options.top_k
        recall_k = top_k * 2
        tier_mode = str(getattr(options, "tier_mode", "hot_warm") or "hot_warm")
        # 视图限制（PolicyRouter.select_views 产出；None = 不限）
        view_filter = self._resolve_view_filter(options.view_names)
        # 时间窗（REST / 调用方显式设置；None = 不限）
        time_cutoff = self._resolve_time_cutoff(options.time_range_days)

        # ① TKG BM25 粗召回
        all_candidates: dict[str, RetrievalResult] = {}
        tkg_results = self._tkg_recall(
            query, owner_key, recall_k, view_filter, time_cutoff, tier_mode
        )
        for result in tkg_results:
            _accumulate_channel_candidate(all_candidates, result)

        # ② 向量精召回
        query_embedding = self._embed_query(query)
        if query_embedding:
            vector_results = self._vector_recall(
                query_embedding, owner_key, recall_k, view_filter, time_cutoff, tier_mode
            )
            for result in vector_results:
                _accumulate_channel_candidate(all_candidates, result)

        # ②.5 词面/实体通道（jieba + IDF，按主体倒排）
        # 为什么要有：Neo4j 全文索引用 standard 分析器，整句短语在中文自然问句上恒空，
        # BM25 分支等于长期失效；实测「带实体词」的问法上词面通道 39.5% 反超向量
        # 29.5%，并集到 59.2%（2026-11-09，1579 条真实感语料）。
        try:
            from internal.service.memory.lexical_recall import LexicalRecallService

            lex_cfg = getattr(settings, "lexical", None)
            lex_top = int(getattr(lex_cfg, "top_k", 20) or 20)
            allowed_types = set(view_filter[1]) if view_filter is not None else None
            for mem_id, lex_score, lex_content in LexicalRecallService().search(
                query, owner_key, lex_top, allowed_types=allowed_types
            ):
                if not lex_content:
                    continue
                lexical_result = RetrievalResult(
                    memory_id=mem_id,
                    content=lex_content,
                    score=lex_score,
                    source="lexical",
                    timestamp=datetime.now(UTC),
                    # 词面倒排通道不返回记录时间：标记为「估算」，展示侧不输出
                    # 「记录于」锚点，避免把旧记忆标成今天记录的。
                    metadata={"timestamp_estimated": True},
                )
                lexical_result.score_breakdown = RetrievalScore(
                    keyword=float(lex_score or 0.0), total=float(lex_score or 0.0)
                )
                _accumulate_channel_candidate(all_candidates, lexical_result)
        except Exception:
            logger.warning("词面通道检索失败（忽略）", exc_info=True)

        # ②.6 问法向量召回（写入时生成的「用户可能怎么问」）
        if query_embedding:
            try:
                qv_results = self._question_vector_recall(
                    query_embedding, owner_key, recall_k, view_filter, tier_mode,
                    time_cutoff=time_cutoff,
                )
                for result in qv_results:
                    _accumulate_channel_candidate(all_candidates, result)
            except Exception:
                logger.warning("问法向量召回失败（忽略）", exc_info=True)

        # ③ Community 主题级召回（P5 新皮层）：命中主题时一并纳入候选，
        #     后续图扩展从主题沿 TOPIC_OF/MEMBER_OF 拉起其成员作为间接证据。
        community_results = self._community_recall(
            query, owner_key, recall_k, view_filter, time_cutoff, tier_mode
        )
        for result in community_results:
            _accumulate_channel_candidate(all_candidates, result)

        # ④ 图扩展
        if all_candidates:
            start_ids = list(all_candidates.keys())[:5]
            spread_results = self._graph_spread(start_ids, top_k=options.top_k, owner_key=owner_key)
            for node_id, activation in spread_results:
                if node_id in all_candidates:
                    spread_result = RetrievalResult(
                        memory_id=node_id,
                        content="",
                        score=float(activation or 0.0) * 0.8,
                        source="graph_spread",
                        timestamp=datetime.now(UTC),
                        metadata={},
                    )
                    spread_result.score_breakdown = RetrievalScore(
                        graph=spread_result.score, total=spread_result.score
                    )
                    _accumulate_channel_candidate(all_candidates, spread_result)
                    continue
                # 获取节点数据（带主体谓词，防跨主体取到他人节点）
                node_data = self._get_node_data(
                    node_id, owner_key=owner_key, tier_mode=tier_mode
                )
                if not node_data:
                    continue
                # 视图限制与时间窗同样作用于扩展节点：不允许有分支绕过；
                # 节点无 created_at 时 `_get_node_data` 回落为当前时间（宽容放行，不静默丢数据）
                if not self._node_in_views(node_data.get("labels"), view_filter, node_data):
                    continue
                if time_cutoff is not None and node_data.get("timestamp") and node_data["timestamp"] < time_cutoff:
                    continue
                spread_result = RetrievalResult(
                    memory_id=node_id,
                    content=node_data.get("content", ""),
                    score=float(activation or 0.0) * 0.8,
                    source="graph_spread",
                    timestamp=node_data.get("timestamp", datetime.now(UTC)),
                    metadata={
                        "memory_type": str(node_data.get("memory_type") or ""),
                        "salience_score": float(node_data.get("salience_score") or 0.0),
                        "importance": str(node_data.get("importance") or "normal"),
                        "retention": str(node_data.get("retention") or "normal"),
                    },
                )
                spread_result.score_breakdown = RetrievalScore(
                    graph=spread_result.score, total=spread_result.score
                )
                _accumulate_channel_candidate(all_candidates, spread_result)

        if not all_candidates:
            return []

        # ④.5 ID 空间归一 + 去重（2026-11-10 实测缺陷）
        # 同一条记忆在不同通道以**不同 ID** 暴露：BM25/向量/图扩展返回 Neo4j
        # node_id（= ``user_memory.embedding_node_id``），词面通道与问法向量通道
        # 返回 PG uuid（``user_memory.id``）。不归一的话同一条记忆占两个候选名额，
        # 实测 12 条注入里有 6 对内容完全相同 —— 实际只注入 6 条不同记忆，top_k
        # 被悄悄砍半。归一到 node_id：访问反馈按 ``n.node_id`` 匹配，图扩展与
        # 证据链也以它为主键。
        all_candidates = self._canonicalize_candidate_ids(all_candidates, owner_key)

        # ⑤ 混合评分 + 时间衰减
        query_text = query
        scored: list[RetrievalResult] = []
        for result in all_candidates.values():
            hybrid = self._hybrid_score(result, query_embedding, query_text)
            decay = self._time_decay(
                result.timestamp, metadata=result.metadata
            )
            # 杏仁核显著性（写入时的六因子评分）作为注意力权重：
            # 同等相关性下，情绪强/目标相关/高新颖的记忆更容易被召回；
            # 上限 +15%，只做排序微调，不改变主题相关性过滤。
            attention = self._attention_boost(result.metadata)
            # 来源置信（用户明确陈述 > 工具/系统观察 > 模型推断）：
            # 与显著性同一层级，只做 ±5% 排序微调，不绕过相关性过滤。
            confidence = self._source_confidence_factor(result.metadata)
            # 时间衰减是「新鲜度加成」而非「相关性惩罚」（2026-11-06 实测）：
            # 纯乘性 `hybrid * decay` 会把两个月前的记忆压到 0.02（余弦 0.52 ×
            # exp(-0.05×60)≈0.05），低于 min_score 0.20 后被整条丢弃——
            # 「用户偏好 Flask/FastAPI」这类长期有效的事实因此永远召不回。
            # 改为保底 50%：老记忆最多降一半，排序仍体现新鲜度，但不会因时间
            # 被排除出召回。层级（hot/warm/cold）仍由 RetentionPolicy 独立计算。
            freshness = 0.5 + 0.5 * decay
            final_score = hybrid * freshness * attention * confidence

            scored_result = RetrievalResult(
                memory_id=result.memory_id,
                content=result.content,
                score=final_score,
                source=result.source,
                timestamp=result.timestamp,
                metadata=result.metadata,
                evidence_chain=result.evidence_chain,
            )
            scored_result.score_breakdown = RetrievalScore(
                semantic=result.score_breakdown.semantic,
                keyword=result.score_breakdown.keyword,
                graph=result.score_breakdown.graph,
                time_decay=decay,
                total=final_score,
            )
            scored.append(scored_result)

        # ⑥ 排序（**不做早停截断**）
        #
        # 2026-11-12 实测缺陷：这里原本调 `_apply_early_stop`（cutoff=10，
        # 分数差 >0.15 即截断到 10 条），而它在 **rerank 之前**——
        # 混合分只有 0.36–0.56 的窄带（本文件 913 行注释已写明），用它提前截断
        # 等于让非权威打分器做筛选决策。500 条规模实测：一条在问法通道排第 1 的
        # 目标记忆，因混合分排在第 11 名被砍掉，rerank 从未看到它，
        # 针召回率从 42 条规模的 100% 掉到 40%。
        # 正确的筛选权威是 rerank（+ apply_recall_plan 的门槛），这里只负责排序。
        scored.sort(key=lambda x: x.score, reverse=True)

        return scored[:top_k]

    # =========================================================
    # 召回通道
    # =========================================================

    def _tkg_recall(
        self,
        query: str,
        owner_key: str,
        top_k: int,
        view_filter: Optional[tuple[set[str], set[str]]] = None,
        time_cutoff: Optional[datetime] = None,
        tier_mode: str = "hot_warm",
    ) -> list[RetrievalResult]:
        """Neo4j 全文索引 BM25 粗召回。

        使用 ``db.index.fulltext.queryNodes("memoryFullText", $query)`` 查询，
        仅返回 HOT/WARM 层节点；``view_filter`` 非空时叠加节点标签谓词
        （Episode / Entity / SemanticMemory 等同挂 ``:MemoryNode`` 标签，
        按视图收窄时只保留该视图声明的标签）；``time_cutoff`` 非空时按
        ``created_at`` 收窄时间窗（无 created_at 的节点宽容放行）。

        Args:
            query: 查询文本
            owner_key: 记忆主体键
            top_k: 返回数量上限
            view_filter: ``(允许标签集, 允许 pg 类型集)``；None = 不限视图
            time_cutoff: 时间下界（UTC）；None = 不限时间

        Returns:
            RetrievalResult 列表，source="bm25"
        """
        driver = self._driver or self._get_driver()
        if driver is None:
            logger.warning("_tkg_recall: Neo4j 不可用")
            return []
        if view_filter is not None and not view_filter[0]:
            return []  # 视图限制下无允许标签（全部非法视图名）→ fail-closed

        # Lucene 查询串必须清洗：用户原文里的 `：`/`（）`/`/` 等会让索引解析失败
        # （实测 52U00 → 整条 BM25 召回静默返回空）。无有效词元时直接跳过本分支。
        #
        # 用**短语查询**而不是 OR：Neo4j 的 CJK 分析器会把中文切成单字，
        # 默认 OR 会让「搜新闻并汇报三条」命中所有含「新/闻/报/三」的无关记忆。
        #
        # 2026-11-07 复测（200 条对照）：整句短语在中文自然问句上命中率接近 0，
        # 但改成「jieba 分词 OR」后注入准确率反而 89.0%→83.5%——BM25 OR 会把
        # 画像视图之外的节点（Entity 等短文本）拉进候选池，交叉编码器把这类短节点
        # 排到真正的目标记忆前面。因此**保留短语模式**，BM25 只做精确命中通道，
        # 语义召回由向量分支负责。详见 docs/research/2026-11-05-tencentdb-agent-memory-comparison.md
        lucene_query = sanitize_fulltext_phrase(query)
        if not lucene_query:
            return []

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            label_clause = self._view_label_clause("node", view_filter)
            time_clause = ""
            time_binds: dict = {}
            if time_cutoff is not None:
                time_clause = "AND (node.created_at IS NULL OR node.created_at >= $cutoff)"
                time_binds["cutoff"] = time_cutoff
            cypher = f"""
            CALL db.index.fulltext.queryNodes("memoryFullText", $query)
            YIELD node, score
            WHERE {owner.neo4j_filter_condition("node")}
              AND {self._recallable_clause("node", tier_mode)}
              {label_clause}
              {time_clause}
            WITH node, score
            ORDER BY score DESC
            LIMIT $top_k
            RETURN node.node_id AS node_id,
                   node.content AS content,
                   node.summary AS summary,
                   node.memory_type AS memory_type,
                   node.explicit_category AS explicit_category,
                   node.salience_score AS salience_score,
                   node.importance AS importance,
                   node.retention AS retention,
                   labels(node) AS labels,
                   node.created_at AS created_at,
                   score
            """
            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"query": lucene_query, "top_k": top_k, **owner.neo4j_props(), **time_binds},
                )
                records = list(result)

            results: list[RetrievalResult] = []
            for record in records:
                node_id = str(record.get("node_id", ""))
                content = record.get("content") or record.get("summary") or ""
                bm25_score = float(record.get("score", 0.0))
                created_at = self._coerce_datetime(record.get("created_at"))

                rr = RetrievalResult(
                    memory_id=node_id,
                    content=content,
                    score=bm25_score,
                    source="bm25",
                    timestamp=created_at,
                    metadata={
                        "memory_type": str(record.get("memory_type") or ""),
                        "explicit_category": str(record.get("explicit_category") or ""),
                        "labels": list(record.get("labels") or []),
                        "salience_score": float(record.get("salience_score") or 0.0),
                        "importance": str(record.get("importance") or "normal"),
                        "retention": str(record.get("retention") or "normal"),
                    },
                )
                rr.score_breakdown = RetrievalScore(keyword=bm25_score, total=bm25_score)
                results.append(rr)

            # BM25 原始分随查询长度/词频变化，可能远大于 1（实测 9.4），
            # 直接喂给 _hybrid_score 会被 clamp 成 1.0，导致多条并列第一、
            # 排序退化为索引顺序。按本次查询的最高分归一化到 0~1。
            max_raw = max((float(rr.score) for rr in results), default=0.0)
            if max_raw > 0:
                for rr in results:
                    normalized = max(0.0, min(1.0, float(rr.score) / max_raw))
                    rr.score = normalized
                    rr.score_breakdown = RetrievalScore(
                        keyword=normalized, total=normalized
                    )

            return results
        except MemoryOwnerKeyError:
            logger.warning(
                "_tkg_recall: 非法主体键，跳过召回 owner=%r", owner_key
            )
            return []
        except Exception:
            logger.warning("_tkg_recall: 全文检索失败", exc_info=True)
            return []

    def _question_vector_recall(
        self,
        query_embedding: list[float],
        owner_key: str,
        top_k: int,
        view_filter: Optional[tuple[set[str], set[str], set[str]]] = None,
        tier_mode: str = "hot_warm",
        time_cutoff: Optional[datetime] = None,
    ) -> list[RetrievalResult]:
        """问法向量召回：用「查询 ↔ 写入时生成的问法」相似度找记忆。

        为什么需要（2026-11-10 实测，真实写入链路语料）：只做字面锚点时口语改写类
        问法卡在 44.7%；把每条记忆的「可能问法」分别向量化后，查询直接与问法比相似度
        （而不是与摘要比），候选级并集把这批问法拉到 **94.7%**——因为问法的句式与意图
        （「够不够」「要多久」）与用户真实提问更接近。

        每条记忆取所有问法里的**最高相似度**（等价于「用户这句话最像它哪个问法」），
        再按该分数排序取 top_k。视图/层级过滤与其它召回分支同源。
        """
        if not query_embedding:
            return []
        db = self._db or self._get_db()
        if db is None:
            return []
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.embedding_table_router import EmbeddingTableRouter
            from sqlalchemy import text

            router = EmbeddingTableRouter.get_instance()
            dimension = router.resolve_system_default_dimension()
            if int(dimension) != 1536:
                return []  # 问法向量表固定 1536 维；换维度需同步建表
            owner = MemoryOwnerKey.parse(owner_key)
            # owner 谓词打在**问法表**（别名 q）上：该表自 2026-11-11 起与 user_memory
            # 同构（owner_type / owner_account_id / owner_admin_user_id / owner_agent_id），
            # 因此用户、管理员、Agent 三类主体都能查到自己的问法向量。
            # 注意历史坑（2026-11-10）：曾写成 "q" 时该表还没有 owner 列，导致
            # "column q.owner_type does not exist"；现在列已存在，反过来不能再写 "um"
            # （会漏掉 admin 主体的问法行）。
            owner_where, owner_bind = owner.pg_sql_predicate("q")
            type_clause = ""
            type_binds: dict = {}
            if view_filter is not None:
                pg_types = sorted(view_filter[1])
                if not pg_types:
                    return []
                placeholders = ", ".join(f":mt_{i}" for i in range(len(pg_types)))
                type_clause = f" AND um.memory_type IN ({placeholders})"
                type_binds = {f"mt_{i}": t for i, t in enumerate(pg_types)}
            # 时间窗与其它通道同源（此前该分支没接 time_cutoff：主召回与近期日记
            # 补召的时间约束都会被它绕过，2026-11-10 修）
            time_clause = " AND um.created_at >= :cutoff" if time_cutoff is not None else ""
            # 层级与 _vector_recall 同源：此前该分支只过滤 status/类型/时间，
            # tier_mode=hot_warm 时仍召回冷层记忆（2026-11-28 审计）。
            if str(tier_mode or "") == "cold":
                tier_clause = " AND um.metadata->>'storage_tier' = 'cold'"
            else:
                tier_clause = (
                    " AND (um.metadata->>'storage_tier' IS NULL"
                    " OR um.metadata->>'storage_tier' IN ('hot', 'warm'))"
                )
            rows = db.session.execute(
                text(
                    f"""
                    SELECT um.id::text AS memory_id,
                           um.content,
                           um.memory_type,
                           COALESCE(um.last_used_at, um.created_at) AS created_at,
                           um.embedding_node_id,
                           MAX(1 - (q.embedding <=> CAST(:embedding AS vector))) AS score
                    FROM user_memory_question_embedding_1536 q
                    JOIN user_memory um ON um.id = q.memory_id
                    WHERE {owner_where}
                      AND um.status = 'active'
                      {type_clause}
                      {time_clause}
                      {tier_clause}
                    GROUP BY um.id, um.content, um.memory_type, um.last_used_at, um.created_at, um.embedding_node_id
                    ORDER BY score DESC
                    LIMIT :top_k
                    """
                ),
                {
                    **owner_bind,
                    **type_binds,
                    **(
                        {"cutoff": time_cutoff}
                        if time_cutoff is not None
                        else {}
                    ),
                    "embedding": query_embedding,
                    "top_k": max(int(top_k), 1),
                },
            ).fetchall()
        except Exception:
            logger.warning("_question_vector_recall: 查询失败（忽略该分支）", exc_info=True)
            # 必须回滚：一次 SQL 报错会让 PG 事务进入 aborted 状态，随后同一
            # session 上的**所有**检索都会失败（2026-11-10 实测：问法通道报错
            # 导致整轮召回全挂，端到端从 95% 掉到 57%）。
            try:
                db.session.rollback()
            except Exception:
                pass
            return []

        results: list[RetrievalResult] = []
        for row in rows:
            results.append(
                RetrievalResult(
                    memory_id=str(row.memory_id),
                    content=str(row.content or ""),
                    score=float(row.score or 0.0),
                    source="question_vector",
                    timestamp=row.created_at or datetime.now(UTC),
                    metadata={
                        "memory_type": str(row.memory_type or ""),
                        "semantic_score": float(row.score or 0.0),
                    },
                )
            )
        return results

    def _vector_recall(
        self,
        query_embedding: list[float],
        owner_key: str,
        top_k: int,
        view_filter: Optional[tuple[set[str], set[str]]] = None,
        time_cutoff: Optional[datetime] = None,
        tier_mode: str = "hot_warm",
    ) -> list[RetrievalResult]:
        """pgvector 向量检索精召回（按维度分表，HNSW 索引 + ``<=>`` 余弦距离）。

        从 user_memory_embedding_{dim} 表检索，JOIN user_memory 表获取元数据；
        ``view_filter`` 非空时叠加 ``user_memory.memory_type`` 过滤（视图声明的
        ``pg_memory_types``）；该集合为空（如 skills / knowledge 只存图内）时
        本分支直接返回空，而不是退化成全量。``time_cutoff`` 非空时按
        ``user_memory.created_at`` 收窄时间窗。

        Args:
            query_embedding: 查询向量
            owner_key: 记忆主体键（用户主体为裸 UUID，见 MemoryOwnerKey）
            top_k: 返回数量上限
            view_filter: ``(允许标签集, 允许 pg 类型集)``；None = 不限视图
            time_cutoff: 时间下界（UTC）；None = 不限时间

        Returns:
            RetrievalResult 列表，source="semantic"
        """
        if not query_embedding:
            return []

        pg_types: list[str] = []
        type_clause = ""
        type_binds: dict = {}
        if view_filter is not None:
            pg_types = sorted(view_filter[1])
            if not pg_types:
                return []  # 该视图没有向量行（skills / knowledge / themes）
            placeholders = ", ".join(f":mt_{i}" for i in range(len(pg_types)))
            type_clause = f" AND um.memory_type IN ({placeholders})"
            type_binds = {f"mt_{i}": t for i, t in enumerate(pg_types)}

        time_clause = ""
        time_binds: dict = {}
        if time_cutoff is not None:
            time_clause = " AND um.created_at >= :cutoff"
            time_binds["cutoff"] = time_cutoff

        if tier_mode == "cold":
            tier_clause = " AND um.metadata->>'storage_tier' = 'cold'"
        elif tier_mode == "all":
            tier_clause = ""
        else:
            tier_clause = (
                " AND (um.metadata->>'storage_tier' IS NULL"
                " OR um.metadata->>'storage_tier' IN ('hot', 'warm'))"
            )

        db = self._db or self._get_db()
        if db is None:
            logger.warning("_vector_recall: 数据库不可用")
            return []

        try:
            from internal.service.embedding_table_router import EmbeddingTableRouter
            from sqlalchemy import text

            # 解析系统默认维度并确保维度表已创建
            router = EmbeddingTableRouter.get_instance()
            dimension = router.resolve_system_default_dimension()
            if not router.ensure_tables_for_dimension(dimension):
                logger.warning("_vector_recall: 维度 %d 表创建失败", dimension)
                return []
            table_name = router.get_user_memory_table_name(dimension)

            owner = MemoryOwnerKey.parse(owner_key)
            owner_where, owner_bind = owner.pg_sql_predicate("v")

            # 从维度分表检索 + JOIN user_memory 获取元数据
            # 绑定参数需 CAST 为 vector（同 knowledge_vector_service），
            # 否则 psycopg2 将 list 推断为 numeric[] 导致检索失败
            sql = text(f"""
                SELECT um.id AS memory_id,
                       um.content,
                       um.embedding_node_id,
                       um.memory_type,
                       um.metadata->>'explicit_category' AS explicit_category,
                       (um.metadata->>'salience_score') AS salience_score,
                       (um.metadata->>'importance') AS importance,
                       (um.metadata->>'retention') AS retention,
                       um.created_at,
                       1 - (v.embedding <=> CAST(:embedding AS vector)) AS score
                FROM {table_name} v
                JOIN user_memory um ON v.memory_id = um.id
                WHERE {owner_where}
                  AND um.status = 'active'
                  -- 遗忘的 PG 侧判据：层级由巩固任务镜像进 metadata，缺省视为 hot。
                  -- tier_mode=cold 时只查冷层（显式深回忆第二段）。
                  {tier_clause}
                  {type_clause}
                  {time_clause}
                ORDER BY v.embedding <=> CAST(:embedding AS vector)
                LIMIT :top_k
            """)

            rows = db.session.execute(sql, {
                **owner_bind,
                **type_binds,
                **time_binds,
                "embedding": query_embedding,
                "top_k": top_k,
            }).all()

            results: list[RetrievalResult] = []
            for row in rows:
                mem_id = str(row.memory_id)
                if row.embedding_node_id:
                    mem_id = row.embedding_node_id

                content = row.content or ""
                semantic_score = float(row.score) if row.score is not None else 0.0

                rr = RetrievalResult(
                    memory_id=mem_id,
                    content=content,
                    score=semantic_score,
                    source="semantic",
                    timestamp=row.created_at or datetime.now(UTC),
                    metadata={
                        "memory_type": str(row.memory_type or ""),
                        "explicit_category": str(row.explicit_category or ""),
                        "salience_score": float(getattr(row, "salience_score", 0) or 0.0),
                        "importance": str(getattr(row, "importance", "") or "normal"),
                        "retention": str(getattr(row, "retention", "") or "normal"),
                    },
                )
                rr.score_breakdown = RetrievalScore(semantic=semantic_score, total=semantic_score)
                results.append(rr)

            return results
        except MemoryOwnerKeyError:
            logger.warning(
                "_vector_recall: 非法主体键，跳过召回 owner=%r", owner_key
            )
            return []
        except Exception:
            logger.warning("_vector_recall: 向量检索失败", exc_info=True)
            return []

    def _graph_spread(
        self,
        start_ids: list[str],
        top_k: int = 20,
        owner_key: str = "",
    ) -> list[tuple[str, float]]:
        """调用 SpreadActivation 进行图扩展。

        Args:
            start_ids: 起始节点 ID 列表
            top_k: 返回最大数量
            owner_key: 记忆主体键（用户主体为裸 UUID）；透传给 SpreadActivation
                做主体约束（ADMIN-P3c-4 缺口一）。

        Returns:
            ``[(node_id, activation), ...]`` 列表
        """
        if not start_ids:
            return []

        try:
            spread = SpreadActivation(
                neo4j_driver=self._driver or self._get_driver(),
                config=SpreadConfig(),
            )
            return spread.activate(start_ids, top_k=top_k, owner_key=owner_key)
        except Exception:
            logger.warning("_graph_spread: 图扩展失败", exc_info=True)
            return []

    def _community_recall(
        self,
        query: str,
        owner_key: str,
        top_k: int = 10,
        view_filter: Optional[tuple[set[str], set[str]]] = None,
        time_cutoff: Optional[datetime] = None,
        tier_mode: str = "hot_warm",
    ) -> list[RetrievalResult]:
        """Community 主题级召回（P5 新皮层枢纽）。

        用 communityFullText 全文索引在 Community 节点上做主题级粗召回，
        命中主题时把主题本身（source="community_theme"）返回为候选；
        其成员（语义/实体）由后续 SpreadActivation 沿 TOPIC_OF/MEMBER_OF
        边拉取，形成「主题→成员」的间接证据链。

        ``view_filter`` 非空时：只有视图集合包含 ``themes``（声明 Community 标签）
        才执行本分支；主题节点的成员仍由（同样受视图约束的）图扩展拉起。

        Args:
            query: 查询文本
            owner_key: 记忆主体键（用户主体为裸 UUID，见 MemoryOwnerKey）
            top_k: 返回数量上限
            view_filter: ``(允许标签集, 允许 pg 类型集)``；None = 不限视图
            time_cutoff: 时间下界（UTC）；None = 不限时间（无 created_at 的节点宽容放行）

        Returns:
            RetrievalResult 列表，source="community_theme"
        """
        if view_filter is not None and "Community" not in view_filter[0]:
            return []  # 视图不含 themes → 主题召回不参与

        driver = self._driver or self._get_driver()
        if driver is None:
            return []

        lucene_query = sanitize_fulltext_query(query)
        if not lucene_query:
            return []

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            time_clause = ""
            time_binds: dict = {}
            if time_cutoff is not None:
                time_clause = "AND (node.created_at IS NULL OR node.created_at >= $cutoff)"
                time_binds["cutoff"] = time_cutoff
            cypher = f"""
            CALL db.index.fulltext.queryNodes("communityFullText", $query)
            YIELD node, score
            WHERE {owner.neo4j_filter_condition("node")}
              AND node.is_active <> false
              AND (node.status IS NULL OR node.status IN ['candidate', 'active'])
              // 层级规则与 _recallable_clause 同源（主题另有 candidate/active 约束）
              AND {self._tier_clause("node", tier_mode)}
              {time_clause}
            WITH node, score
            ORDER BY score DESC
            LIMIT $top_k
            RETURN node.node_id AS node_id,
                   node.title AS title,
                   node.summary AS summary,
                   node.created_at AS created_at,
                   score
            """
            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"query": lucene_query, "top_k": top_k, **owner.neo4j_props(), **time_binds},
                )
                records = list(result)

            # Lucene 原始分没有上界：不归一化会在 _hybrid_score 里被 clamp 成 1.0，
            # 主题节点恒排最前（2026-11-28 审计；BM25 分支已按本次最高分归一化）。
            max_raw = (
                max((float(r.get("score") or 0.0) for r in records), default=0.0) or 1.0
            )
            results: list[RetrievalResult] = []
            for record in records:
                node_id = str(record.get("node_id", ""))
                title = record.get("title") or ""
                summary = record.get("summary") or ""
                content = f"{title}: {summary}" if title else (summary or "")
                if not content:
                    continue
                score = float(record.get("score", 0.0)) / max_raw
                created_at = self._coerce_datetime(record.get("created_at"))

                rr = RetrievalResult(
                    memory_id=node_id,
                    content=content,
                    score=score * 0.9,
                    source="community_theme",
                    timestamp=created_at,
                    metadata={"theme_title": title},
                )
                rr.score_breakdown = RetrievalScore(
                    keyword=score, graph=score * 0.1, total=score * 0.9
                )
                results.append(rr)

            return results
        except MemoryOwnerKeyError:
            logger.warning(
                "_community_recall: 非法主体键，跳过召回 owner=%r", owner_key
            )
            return []
        except Exception:
            logger.warning("_community_recall: Community 主题召回失败", exc_info=True)
            return []

    # =========================================================
    # 评分与早停
    # =========================================================

    def _hybrid_score(
        self,
        result: RetrievalResult,
        query_embed: Optional[list[float]],
        query_text: str,
    ) -> float:
        """混合评分：w_cosine * semantic + w_bm25 * keyword + w_graph * graph。

        各通道得分来自候选的 ``metadata.channel_scores``（多通道融合后的每通道
        最大值）；缺失通道权重重分配到其余通道。历史候选无该 metadata 时由
        ``_channel_scores_from_result`` 按 source/score_breakdown 等价推导。

        Args:
            result: 检索结果
            query_embed: 查询向量（当前未直接使用，预留扩展）
            query_text: 查询文本（当前未直接使用，预留扩展）

        Returns:
            归一化到 [0, 1] 的混合分数
        """
        w_cosine = self._config.w_cosine
        w_bm25 = self._config.w_bm25
        w_graph = self._config.w_graph

        channels = _channel_scores_from_result(result)
        semantic = channels.get("semantic", 0.0)
        keyword = channels.get("keyword", 0.0)
        graph = channels.get("graph", 0.0)

        # 缺失通道权重重分配（候选只有部分通道命中时按已命中通道归一）
        active_weights = []
        active_scores = []
        if semantic > 0:
            active_weights.append(w_cosine)
            active_scores.append(semantic)
        if keyword > 0:
            active_weights.append(w_bm25)
            active_scores.append(keyword)
        if graph > 0:
            active_weights.append(w_graph)
            active_scores.append(graph)

        if not active_weights:
            return 0.0

        total_weight = sum(active_weights)
        if total_weight <= 0:
            return 0.0

        # 归一化权重并计算加权平均
        weighted_sum = sum(w * s for w, s in zip(active_weights, active_scores))
        score = weighted_sum / total_weight

        return max(0.0, min(1.0, score))

    @staticmethod
    def _coerce_datetime(value, fallback: Optional[datetime] = None) -> datetime:
        """把 Neo4j 的 ISO 字符串 / datetime / neo4j.time.DateTime 统一成 datetime。

        历史缺陷：``_create_episode_node`` 把 ``created_at`` 写成 ISO 字符串，
        而 ``_tkg_recall`` 只接受 datetime，否则回退成 now → 旧记忆的时间衰减
        恒为 1.0，陈年 episode 反而压过新记忆（2026-10-24 实测）。

        2026-11-24：补 ``neo4j.time.DateTime.to_native()``——驱动不会把它转成
        stdlib datetime，历史代码把它当「无时间」回退成 now，导致「记录于」
        锚点全部显示为当天。
        """
        if isinstance(value, datetime):
            return value
        if isinstance(value, str) and value.strip():
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                pass
        converter = getattr(value, "to_native", None)
        if callable(converter):
            try:
                native = converter()
                if isinstance(native, datetime):
                    return native
            except Exception:
                pass
        return fallback or datetime.now(UTC)

    @staticmethod
    def _attention_boost(metadata: Optional[dict]) -> float:
        """杏仁核显著性 → 注意力权重（1.0–1.15）。

        只读 metadata 的 ``salience_score``（0-1），缺失/非法按 0 处理。
        设计约束：显著性只做同等相关性下的排序微调，不能绕过主题相关性过滤，
        否则高情绪噪声会重新污染所有查询。
        """
        try:
            salience = float((metadata or {}).get("salience_score") or 0.0)
        except (TypeError, ValueError):
            salience = 0.0
        salience = max(0.0, min(1.0, salience))
        return 1.0 + 0.15 * salience

    @staticmethod
    def _source_confidence_factor(metadata: Optional[dict]) -> float:
        """来源置信度微调（0.95–1.05）。

        读取写入时落库的 ``fact_confidence``（0-1）：
        用户明确陈述 0.9 / 工具结果 0.8 / 系统观察 0.7 / 模型推断 0.6。
        缺失按 0.8 处理，保证历史数据行为等价。
        """
        try:
            conf = float((metadata or {}).get("fact_confidence", 0.8))
        except (TypeError, ValueError):
            conf = 0.8
        conf = max(0.0, min(1.0, conf))
        return 0.95 + 0.1 * conf

    def _time_decay(
        self,
        timestamp: datetime,
        now: Optional[datetime] = None,
        metadata: Optional[dict] = None,
    ) -> float:
        """连续保留分（委托 RetentionPolicy；不再使用第二套半衰期曲线）。"""
        from internal.service.memory.retention_policy import RetentionPolicy

        meta = metadata or {}
        category = str(
            meta.get("explicit_category")
            or meta.get("memory_type")
            or ""
        )
        score = RetentionPolicy(settings.decay).score(
            explicit_category=category,
            salience_score=meta.get("salience_score"),
            last_accessed=self._coerce_datetime(timestamp),
            retention=meta.get("retention"),
            importance=meta.get("importance"),
            now=now,
        )
        return max(0.01, min(1.0, score))

    def _embed_query(self, query: str) -> Optional[list[float]]:
        """将查询文本转为向量。

        通过 EmbeddingsService.embeddings.embed_query() 获取向量。

        **Qwen3-Embedding 加查询指令前缀**（2026-11-16 A/B 实测，41 条真实记忆 +
        10 条查询）：指令感知模型不带 `Instruct:` 会损失精度——top1 命中 2→5、
        平均排名 4.1→2.8。bge-m3 相反（加前缀 top1 5→3），所以**只对 Qwen 加**。
        只加在**查询侧**：文档向量不带前缀（官方用法），不需要重建。
        """
        # 实例级缓存同一查询句的向量：主检索 + episode/diary 补召共用同一查询，
        # 不缓存会造成 3 次远程 embedding 请求（实测 3.06 calls/query）。
        cache_key = str(query or "")
        if cache_key in self._query_embedding_cache:
            return self._query_embedding_cache[cache_key]
        embeddings_service = self._embeddings_service or self._get_embeddings_service()
        if embeddings_service is None:
            return None

        try:
            text = str(query or "")
            model_name = str(
                getattr(getattr(embeddings_service, "embeddings", None), "model", "") or ""
            ).lower()
            if "qwen3-embedding" in model_name:
                text = self._QWEN_QUERY_INSTRUCT + text
            # 查询向量复用既有权威缓存入口 EmbeddingsService.embed_query_cached：
            # key 含 model_id/provider/model/dimension + 文本 sha256 + TTL（1h），
            # 同一问题重问/重试/多入口重放不再远程 embed（2026-12-19 实测 embedding
            # 均值 0.46s、尾延迟最高 7.7s）。不另建第二套向量缓存。
            cached_embed = getattr(embeddings_service, "embed_query_cached", None)
            if callable(cached_embed):
                vector = cached_embed(text)[0]
            else:
                vector = embeddings_service.embeddings.embed_query(text)
            self._query_embedding_cache[cache_key] = vector
            return vector
        except Exception:
            self._query_embedding_cache[cache_key] = None
            logger.warning("_embed_query: 查询向量化失败", exc_info=True)
            return None

    def _get_node_data(
        self, node_id: str, owner_key: str = "", tier_mode: str = "hot_warm"
    ) -> Optional[dict]:
        """从 Neo4j 获取节点数据（content、timestamp 等）。

        ADMIN-P3c-4（缺口一）：传 ``owner_key`` 时按主体谓词约束节点归属，
        防止跨主体取到他人节点；空串时不加谓词（历史行为等价）。
        """
        driver = self._driver or self._get_driver()
        if driver is None:
            return None

        try:
            owner_predicate = "true"
            owner_binds: dict = {}
            if owner_key:
                from internal.entity.memory_owner_entity import MemoryOwnerKey

                owner = MemoryOwnerKey.parse(owner_key)
                owner_predicate = owner.neo4j_filter_condition("n")
                owner_binds = dict(owner.neo4j_props())
            cypher = f"""
            MATCH (n:MemoryNode {{node_id: $node_id}})
            WHERE {owner_predicate}
              AND {self._recallable_clause("n", tier_mode)}
            RETURN n.content AS content,
                   n.summary AS summary,
                   n.memory_type AS memory_type,
                   n.created_at AS created_at,
                   n.user_id AS user_id,
                   n.salience_score AS salience_score,
                   n.importance AS importance,
                   n.retention AS retention,
                   labels(n) AS labels
            """
            with driver.session() as session:
                result = session.run(cypher, {"node_id": node_id, **owner_binds})
                record = result.single()

            if record is None:
                return None

            content = record.get("content") or record.get("summary") or ""
            created_at = self._coerce_datetime(record.get("created_at"))

            return {
                "content": content,
                "timestamp": created_at,
                "memory_type": str(record.get("memory_type") or ""),
                "salience_score": float(record.get("salience_score") or 0.0),
                "importance": str(record.get("importance") or "normal"),
                "retention": str(record.get("retention") or "normal"),
                "labels": list(record.get("labels") or []),
            }
        except Exception:
            logger.warning("_get_node_data: 获取节点数据失败 node_id=%s", node_id, exc_info=True)
            return None

    def _get_driver(self):
        """获取 Neo4j 驱动，不可用时返回 None。"""
        try:
            from internal.context import current_app

            driver = current_app.extensions.get("neo4j")
            if driver is not None:
                return driver
        except RuntimeError:
            pass
        try:
            from internal.extension.neo4j_extension import get_driver

            return get_driver()
        except Exception:
            logger.warning("_get_driver: 获取 Neo4j 驱动失败", exc_info=True)
            return None

    def _get_db(self):
        """获取 SQLAlchemy 实例，不可用时返回 None。"""
        try:
            from internal.context import current_app

            db = current_app.extensions.get("database")
            if db is not None:
                return db
        except RuntimeError:
            pass
        try:
            from internal.extension.database_extension import db

            return db
        except Exception:
            logger.warning("_get_db: 获取数据库失败", exc_info=True)
            return None

    def _get_embeddings_service(self):
        """获取 EmbeddingsService 实例，不可用时返回 None。"""
        try:
            from internal.context import current_app

            injector = getattr(current_app, "injector", None)
            if injector is not None:
                from internal.service.embeddings_service import EmbeddingsService

                return injector.get(EmbeddingsService)
        except Exception:
            logger.warning("_get_embeddings_service: 获取失败", exc_info=True)
        return None
