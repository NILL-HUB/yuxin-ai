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

import logging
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
                if ratio < FUZZY_RATIO_THRESHOLD or overlap < OVERLAP_THRESHOLD:
                    continue
                scored.append((ratio, overlap, state))
            if not scored:
                return None
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            best = scored[0]
            if len(scored) > 1 and best[0] - scored[1][0] < MARGIN_THRESHOLD:
                return None
            logger.info(
                "进化签名近似命中 signature=%s matched=%s ratio=%.3f overlap=%.3f",
                signature[:60],
                (best[2].source_signature or "")[:60],
                best[0],
                best[1],
            )
            return best[2]
        except Exception:
            logger.debug("进化签名近似匹配失败（回退 LLM 决策）", exc_info=True)
            return None
