"""进化 App 的签名匹配：精确签名优先，其次保守的字面近似。

背景：`agent_evolution_state.source_signature` 是「去空格/标点 + 小写 + 截断」的
文本指纹，用户换一种措辞就命中不了已沉淀 App。本模块在精确匹配失败后做一层
**保守的字面近似**（序列相似度 + 中文 bigram 重叠双重阈值 + 领先余量），命中
不了就返回 None，交回 Conductor 正常决策。

为什么不用 embedding：当前平台 embedding 模型对短中文任务句的区分度不足
（相关句 cosine≈0.47、无关句≈0.43），用固定阈值会产生大量误命中；等换用更强
的多语 embedding 后再把它作为第二级召回，本层接口保持不变。
"""
from __future__ import annotations

import hashlib
import logging
import re
from difflib import SequenceMatcher
from typing import Any

from internal.extension.database_extension import db

logger = logging.getLogger(__name__)

# 序列相似度：相关改写通常 ≥0.5；无关句 ≤0.3。
FUZZY_RATIO_THRESHOLD = 0.50
# 中文 bigram Jaccard：过滤「共享常用词但主题不同」的伪相似。
OVERLAP_THRESHOLD = 0.12
# 最佳候选必须领先第二名，避免多个 App 分数接近时误派发。
MARGIN_THRESHOLD = 0.03
MAX_STATES_FOR_FUZZY = 100
# 灰区：字面不够确定、但也不是完全无关时，交 LLM 做一次严格判定。
GRAY_RATIO_THRESHOLD = 0.15
GRAY_OVERLAP_THRESHOLD = 0.05
# LLM 判定缓存（同签名 + 同候选集）1 小时；避免同一改写反复烧模型。
LLM_MATCH_CACHE_TTL_SECONDS = 3600
LLM_MATCH_MAX_CANDIDATES = 20
LLM_MATCH_TIMEOUT_SECONDS = 3.0
MATCH_PROMPT_KEY = "agent_evolution_signature_match"

# 多任务请求的粗判：同时出现两类意图时不走单 App 复用，交回 Conductor 拆解。
_TASK_MARKERS = {
    "compare": ("对比", "比较", "挑选", "选购", "推荐", "怎么选"),
    "write": ("写", "文案", "宣传", "促销", "标题", "脚本"),
    "analyze": ("分析", "评估", "诊断", "复盘"),
    "translate": ("翻译", "译成"),
    "plan": ("计划", "方案", "规划"),
}


def _bigrams(text: str) -> set[str]:
    text = str(text or "")
    return {text[index : index + 2] for index in range(max(len(text) - 1, 0))}


def bigram_overlap(left: str, right: str) -> float:
    a, b = _bigrams(left), _bigrams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class AgentEvolutionMatcher:
    """签名 → 进化状态匹配器（类方法即可，无实例状态）。"""

    @classmethod
    def match(cls, query: str) -> Any | None:
        from internal.model import AgentEvolutionState
        from internal.service.task_episode_service import normalize_task_signature

        signature = normalize_task_signature(query)
        if not signature:
            return None
        # 多任务混合（如「对比三款并写文案」）不能整体塞给单 App。
        if cls._is_multi_task(signature):
            return None
        # 1. 精确签名（最便宜，也是绝大多数重复任务的命中方式）
        exact = (
            db.session.query(AgentEvolutionState)
            .filter(
                AgentEvolutionState.source_signature == signature,
                AgentEvolutionState.app_id.isnot(None),
            )
            .first()
        )
        if exact is not None:
            return exact
        # 2. 保守字面近似（只处理换标点/轻微改写/增删少量词）
        return cls._match_fuzzy(signature)

    @staticmethod
    def _is_multi_task(signature: str) -> bool:
        matched = {
            group
            for group, markers in _TASK_MARKERS.items()
            if any(marker in signature for marker in markers)
        }
        return len(matched) >= 2

    @classmethod
    def _match_fuzzy(cls, signature: str) -> Any | None:
        from internal.model import AgentEvolutionState

        try:
            states = (
                db.session.query(AgentEvolutionState)
                .filter(AgentEvolutionState.app_id.isnot(None))
                .limit(MAX_STATES_FOR_FUZZY)
                .all()
            )
            if not states:
                return None
            scored: list[tuple[float, float, Any]] = []
            for state in states:
                other = str(state.source_signature or "")
                if not other:
                    continue
                ratio = SequenceMatcher(None, signature, other).ratio()
                overlap = bigram_overlap(signature, other)
                scored.append((ratio, overlap, state))
            if not scored:
                return None
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)

            # 2a. 字面足够确定：直接命中（带领先余量）
            strict = [
                item
                for item in scored
                if item[0] >= FUZZY_RATIO_THRESHOLD
                and item[1] >= OVERLAP_THRESHOLD
            ]
            if strict and (
                len(strict) == 1 or strict[0][0] - strict[1][0] >= MARGIN_THRESHOLD
            ):
                logger.info(
                    "进化签名近似命中 signature=%s matched=%s ratio=%.3f overlap=%.3f",
                    signature[:60],
                    (strict[0][2].source_signature or "")[:60],
                    strict[0][0],
                    strict[0][1],
                )
                return strict[0][2]

            # 2b. 灰区：字面不够确定但也不是完全无关 → LLM 严格判定
            gray = [
                item
                for item in scored
                if item[0] >= GRAY_RATIO_THRESHOLD
                or item[1] >= GRAY_OVERLAP_THRESHOLD
            ]
            if not gray:
                return None
            candidates = [item[2] for item in gray[:LLM_MATCH_MAX_CANDIDATES]]
            return cls._llm_match(signature, candidates)
        except Exception:
            logger.debug("进化签名近似匹配失败（回退 LLM 决策）", exc_info=True)
            return None

    @classmethod
    def _llm_match(cls, signature: str, candidates: list[Any]) -> Any | None:
        """灰区严格判定：让模型判断「是否同一种任务」，结果缓存 1 小时。"""
        if not candidates:
            return None
        app_ids = [str(getattr(state, "app_id", "") or "") for state in candidates]
        by_app_id = {
            str(getattr(state, "app_id", "")): state for state in candidates
        }
        cache_key = cls._cache_key(signature, app_ids)
        cached = cls._cache_get(cache_key)
        if cached is not None:
            if cached == "none":
                return None
            return by_app_id.get(cached)
        try:
            from internal.model import App
            from internal.service.language_model_service import LanguageModelService
            from internal.service.prompt_sync_service import PromptSyncService

            apps = {
                str(app.id): app
                for app in db.session.query(App).filter(App.id.in_(app_ids)).all()
            }
            lines = []
            for state in candidates:
                app = apps.get(str(state.app_id))
                meta = getattr(app, "normalized_agent_metadata", None) or {} if app else {}
                lines.append(
                    "- id: {id} | name: {name} | signature: {signature} | "
                    "category: {category} | capabilities: {caps}".format(
                        id=state.app_id,
                        name=getattr(app, "name", "") if app else "",
                        signature=str(state.source_signature or "")[:200],
                        category=str(state.cluster_category or ""),
                        caps=",".join(
                            str(item) for item in (meta.get("capabilities") or [])[:6]
                        ),
                    )
                )
            prompt = PromptSyncService.get_prompt(
                MATCH_PROMPT_KEY,
                query=signature,
                candidates="\n".join(lines),
            )
            if not prompt:
                logger.warning("进化签名判定 prompt 不存在 key=%s", MATCH_PROMPT_KEY)
                return None
            model = LanguageModelService.get_feature_model("agent_evolution")
            response = cls._invoke_with_timeout(model, prompt)
            if response is None:
                return None
            content = getattr(response, "content", response)
            if isinstance(content, list):
                content = "\n".join(
                    str(part.get("text", "") if isinstance(part, dict) else part)
                    for part in content
                )
            matched_id = cls._parse_match_id(str(content or ""))
            if matched_id == "none":
                cls._cache_set(cache_key, "none")
                return None
            if matched_id and matched_id in by_app_id:
                logger.info(
                    "进化签名 LLM 判定命中 signature=%s app=%s",
                    signature[:60],
                    matched_id,
                )
                cls._cache_set(cache_key, matched_id)
                return by_app_id[matched_id]
            cls._cache_set(cache_key, "none")
            return None
        except Exception:
            logger.debug("进化签名 LLM 判定失败（回退主流程）", exc_info=True)
            return None

    @staticmethod
    def _invoke_with_timeout(model, prompt: str):
        """给判定调用硬超时：匹配是加速路径，不能把主对话拖住。"""
        try:
            from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

            executor = ThreadPoolExecutor(max_workers=1)
            future = executor.submit(model.invoke, prompt)
            try:
                result = future.result(timeout=LLM_MATCH_TIMEOUT_SECONDS)
                executor.shutdown(wait=False)
                return result
            except FutureTimeout:
                # 不能 wait=True：否则 with 退出时仍会等慢请求，等于没有超时。
                executor.shutdown(wait=False, cancel_futures=True)
                logger.warning(
                    "进化签名 LLM 判定超时（>%.1fs），回退主流程",
                    LLM_MATCH_TIMEOUT_SECONDS,
                )
                return None
        except Exception:
            logger.debug("进化签名 LLM 判定调用失败", exc_info=True)
            return None

    @staticmethod
    def _parse_match_id(text: str) -> str | None:
        match = re.search(
            r"match_id\s*[:：]\s*([0-9a-fA-F-]{36}|none|null)",
            str(text or ""),
            re.I,
        )
        if not match:
            return None
        value = match.group(1).strip().lower()
        if value in {"none", "null"}:
            return "none"
        return value

    @staticmethod
    def _cache_key(signature: str, app_ids: list[str]) -> str:
        digest = hashlib.sha1(
            (signature + "|" + ",".join(sorted(app_ids))).encode("utf-8")
        ).hexdigest()
        return f"agent_evolution:llm_match:{digest}"

    @staticmethod
    def _cache_get(key: str) -> str | None:
        try:
            from internal.extension.redis_extension import redis_client

            value = redis_client.get(key)
            if value is None:
                return None
            return value.decode("utf-8") if isinstance(value, bytes) else str(value)
        except Exception:
            return None

    @staticmethod
    def _cache_set(key: str, value: str) -> None:
        try:
            from internal.extension.redis_extension import redis_client

            redis_client.setex(key, LLM_MATCH_CACHE_TTL_SECONDS, value)
        except Exception:
            pass
