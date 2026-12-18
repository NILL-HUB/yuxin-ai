"""知识库检索查询改写 + HyDE（增强项，失败/超时/未绑定模型一律 fail-open）。

仅在原始检索无命中时触发：
1. rewrite：把口语问句改写为完整检索查询，再检一次；
2. hyde：仍无命中时生成假设性资料段落，再检一次（Hypothetical Document Embeddings）。

成本/安全边界：
- 公共 AI 功能 `knowledge_query_rewrite` 默认随功能开关启用（未显式绑定时按
  fallback_tier 回退），管理员可在 admin 关闭或绑定专用模型；
- 单次调用超时 8s（兼容较慢的默认回退模型），线程池背压，任何异常/空结果/无变化都返回 None；
- 提示词走 PromptSyncService（YAML seed + admin 可覆盖），不硬编码在代码里。
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Optional

logger = logging.getLogger(__name__)

FEATURE_KEY = "knowledge_query_rewrite"
REWRITE_PROMPT_KEY = "knowledge_query_rewrite"
HYDE_PROMPT_KEY = "knowledge_hyde"

_TIMEOUT_SECONDS = 8.0
_MAX_WORKERS = 2
_MAX_INFLIGHT = 4

_QUOTE_CHARS = "「」\"'“”‘’《》"


class KnowledgeQueryRewriter:
    """知识库查询扩展：rewrite / hyde；未配置或失败返回 None。"""

    _executor = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="kb-qrw")
    _inflight = 0
    _lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        """按公共 AI 功能开关判断是否启用（默认启用；管理员可在 admin 关闭或绑定指定模型）。

        未显式绑定模型时由 get_feature_model 按 feature 的 fallback_tier 解析可用模型，
        与 memory_query_rewrite / tag_assignment 同口径；异常/无上下文时 fail-open 跳过。
        """
        try:
            from app.http.module import injector
            from internal.service.public_ai_feature_service import PublicAIFeatureService

            service = injector.get(PublicAIFeatureService)
            return bool(service.is_feature_enabled(FEATURE_KEY))
        except Exception:
            return False

    def rewrite(self, query: str) -> Optional[str]:
        text = str(query or "").strip()
        if not text:
            return None
        rewritten = self._complete(REWRITE_PROMPT_KEY, text[:160], tag="查询改写")
        if not rewritten:
            return None
        normalized = self._normalize(rewritten, original=text, max_len=120)
        return normalized

    def hyde(self, query: str) -> Optional[str]:
        text = str(query or "").strip()
        if not text:
            return None
        passage = self._complete(HYDE_PROMPT_KEY, text[:160], tag="HyDE")
        if not passage:
            return None
        cleaned = re.sub(r"\s+", " ", str(passage).strip())
        if len(cleaned) < 20:
            return None
        return cleaned[:500]

    def _complete(self, prompt_key: str, query: str, *, tag: str) -> Optional[str]:
        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.prompt_sync_service import PromptSyncService

            prompt = PromptSyncService.get_prompt(prompt_key, query=query)
            if not prompt:
                logger.info("知识库%s prompt 未就绪，跳过", tag)
                return None
            model = LanguageModelService.get_feature_model(FEATURE_KEY)
        except Exception:
            logger.debug("知识库%s不可用，跳过", tag, exc_info=True)
            return None
        if model is None:
            return None

        with self._lock:
            if self._inflight >= _MAX_INFLIGHT:
                logger.info("知识库%s跳过：并发已满", tag)
                return None
            type(self)._inflight += 1
        try:
            from internal.service.model_failover_context import propagate_context

            future = self._executor.submit(propagate_context(model.invoke), prompt)
            try:
                response = future.result(timeout=_TIMEOUT_SECONDS)
            except FuturesTimeout:
                future.cancel()
                logger.info("知识库%s超时（%.1fs），跳过", tag, _TIMEOUT_SECONDS)
                return None
        except Exception:
            logger.warning("知识库%s失败，跳过", tag, exc_info=True)
            return None
        finally:
            with self._lock:
                type(self)._inflight -= 1
        content = getattr(response, "content", response)
        if isinstance(content, list):
            content = "\n".join(
                str(part.get("text", "") if isinstance(part, dict) else part)
                for part in content
            )
        return str(content or "").strip()

    @staticmethod
    def _normalize(raw: str, *, original: str, max_len: int) -> Optional[str]:
        text = str(raw or "").strip().split("\n")[0].strip()
        text = text.strip(_QUOTE_CHARS + "？?。.，, ")
        text = re.sub(r"\s+", " ", text)
        if not text or len(text) < 2:
            return None
        original_norm = str(original or "").strip().strip(_QUOTE_CHARS + "？?。.，, ")
        if text == original_norm:
            return None
        return text[:max_len]


__all__ = [
    "KnowledgeQueryRewriter",
    "FEATURE_KEY",
    "REWRITE_PROMPT_KEY",
    "HYDE_PROMPT_KEY",
]
