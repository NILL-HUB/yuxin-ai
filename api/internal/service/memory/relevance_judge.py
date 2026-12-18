"""记忆相关性判定：一次 LLM 调用，从候选池里挑出**真正能回答问题**的条目。

## 为什么需要（2026-11-16 实测）

嵌入模型对中文口语的细粒度语义不够：「我女儿最近在玩什么」与那条记忆的锚点
「她多久玩一次拼板？」的向量相似度，**低于**它与「帮我查快递单号」的相似度
（0.52 vs 0.535）——目标连向量 top_k 都进不去，`rerank` 也救不了（它只在
候选池里重排）。

做法：把候选池扩大（diary 补召 top 50），**一次** LLM 调用批量挑出相关的条目。
用户明确要求「增加一次 LLM 调用看收益」，收益不高就回退——所以本模块是
**可插拔**的：调用方在 `pick()` 返回 None 时回退到原来的相对分数门槛。

## 失败语义

任何异常/超时 → 返回 None（不是空集！）。空集表示「LLM 判定过，一条都不相关」，
None 表示「没判成，请回退」。两者混淆会让超时变成静默漏召。
"""

from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger(__name__)

#: 单次判定超时（秒）。候选 50 条时 prompt 约 2k 字符，实测 5–8s。
TIMEOUT_SECONDS = 12.0
#: 最多送进 prompt 的候选数（再多人模型也读不完，且延迟线性涨）
MAX_CANDIDATES = 50
#: 每条候选截断长度（足够判断相关性，又不至于撑爆 prompt）
CANDIDATE_CHARS = 70


def _parse_ids(raw: str) -> set[int] | None:
    """解析 LLM 输出里的编号集合；格式不对返回 None（交给调用方回退）。"""
    text = str(raw or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except Exception:
        return None
    ids = data.get("ids")
    if not isinstance(ids, list):
        return None
    picked: set[int] = set()
    for item in ids:
        try:
            picked.add(int(item))
        except (TypeError, ValueError):
            continue
    return picked


class MemoryRelevanceJudge:
    """批量判定候选记忆与问题的相关性（一次 LLM 调用）。"""

    def __init__(self, llm=None) -> None:
        self._llm = llm

    def pick(
        self, query: str, candidates: list[tuple[str, str]]
    ) -> set[str] | None:
        """返回相关候选的 memory_id 集合；**None 表示判定失败（调用方回退）**。

        Args:
            query: 用户问题
            candidates: [(memory_id, content), ...]，按相关度排序
        """
        if not candidates:
            return set()
        from concurrent.futures import ThreadPoolExecutor
        from concurrent.futures import TimeoutError as FuturesTimeout

        trimmed = candidates[:MAX_CANDIDATES]
        lines = []
        for index, (_mid, content) in enumerate(trimmed, 1):
            text = re.sub(r"\s+", " ", str(content or "")).strip()[:CANDIDATE_CHARS]
            lines.append(f"{index}. {text}")
        try:
            from internal.service.system_prompt_library_service import (
                SystemPromptLibraryService,
            )

            prompt = SystemPromptLibraryService().get_prompt_or_default(
                "memory_relevance_judge_prompt"
            ).format(query=str(query or "")[:200], candidates="\n".join(lines))
        except Exception:
            logger.warning("相关性判定 prompt 构造失败", exc_info=True)
            return None

        llm = self._llm
        if llm is None:
            try:
                from internal.service.language_model_service import LanguageModelService

                llm = LanguageModelService.get_feature_model("memory_entity_extraction")
            except Exception:
                logger.warning("相关性判定模型不可用", exc_info=True)
                return None

        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relevance-judge")
        try:
            from internal.service.model_failover_context import propagate_context

            fut = pool.submit(propagate_context(lambda: llm.invoke(prompt)))
            msg = fut.result(timeout=TIMEOUT_SECONDS)
            raw = str(getattr(msg, "content", msg) or "")
        except FuturesTimeout:
            logger.info("相关性判定超时（%.1fs），回退相对分数门槛", TIMEOUT_SECONDS)
            fut.cancel()
            return None
        except Exception:
            logger.warning("相关性判定调用失败，回退相对分数门槛", exc_info=True)
            return None
        finally:
            pool.shutdown(wait=False)

        picked_indexes = _parse_ids(raw)
        if picked_indexes is None:
            logger.info("相关性判定输出不可解析，回退相对分数门槛：%r", raw[:80])
            return None
        return {
            trimmed[i - 1][0]
            for i in picked_indexes
            if 1 <= i <= len(trimmed)
        }
