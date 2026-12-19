"""记忆检索的查询改写（多查询并集召回的第一路）。

为什么需要
----------
用户的口语提问与记忆原文常常字面差很远（「你固定哪天出门采买」vs「我每周六早上会去
镇上赶集」）。交叉编码器 rerank 已经是排序权威，但它只能在**候选池**里排序——这类
问法连候选都排不进前 5。2026-11-08 实测（717 条合成语料）：把问句改写成完整检索查询
后与原查询**并集**召回，未命中救回 23/25、已命中零破坏。

为什么是「并集」不是「替换」
--------------------------
替换式实测救回 15/25 但打坏 8/100（改写丢掉时间/对象锚点，rerank 就排不上来），
外推 717 条净收益为负。并集只做加法，零破坏。

为什么必须带超时
--------------
召回跑在守护线程里、受对话预算约束。改写是**增强项**：超时/异常/空结果
一律退回单查询（fail-open），绝不因为改写慢而让整轮召回变空。
2026-12-19 实测 GLM-4-9B 严格可用率不足后回绑 DeepSeek（单次 2.5–5.5s），
超时放宽到 12s 并配套放宽召回分档预算——所以这里保留线程池 + 硬超时 + 背压跳过，
而不是直接 await。
"""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Optional

from internal.config.memory_settings import settings
from internal.service.memory import recall_cache

logger = logging.getLogger(__name__)

# 改写 prompt 的 YAML 键（api/internal/core/prompts/memory/query_rewrite.yaml）
PROMPT_KEY = "memory_query_rewrite"
# 指代消解 prompt 的 YAML 键（api/internal/core/prompts/memory/coreference.yaml）
COREFERENCE_PROMPT_KEY = "memory_coreference"
# 跨语言翻译 prompt 的 YAML 键（api/internal/core/prompts/memory/crosslingual_rewrite.yaml）
CROSSLINGUAL_PROMPT_KEY = "memory_crosslingual"
# 公共 AI 配置里的 feature_key（admin 可绑模型）
FEATURE_KEY = "memory_query_rewrite"

# 线程池上限（2026-11-12 调整）：原 4/8 在实测中不足——一次召回最多调 3 次改写
# （resolve / rewrite / expand），workers=2 的并发评测就会撞 8 的上限，导致 followup
# 的指代消解被整体跳过（精度被静默压低下限）。改写是短小的网络调用，8 线程/16 在途
# 仍远小于上游允许的并发；上限的意义是「慢模型时快速跳过」，不是节省资源。
_MAX_WORKERS = 8
_MAX_INFLIGHT = 16

_QUOTE_CHARS = "「」\"'“”‘’《》"
# 历史消息里引号/书名号括起的项目名/编号/书名等锚点实体（2026-12-19 实测：
# DeepSeek 100 条旅行追问消解中有 5 条把「Project B80」类锚点省略，导致检索丢失目标；
# 输出缺锚点时由 resolve 返回 None，调用方退回确定性「上一轮提问 + 本轮追问」兜底）。
_HISTORY_ANCHOR_RE = re.compile(r"[「《“\"]([^」》”\"]+)[」》”\"]")


def _history_quoted_anchors(history: list[str]) -> list[str]:
    anchors: list[str] = []
    for item in history or []:
        for match in _HISTORY_ANCHOR_RE.finditer(str(item or "")):
            anchor = match.group(1).strip()
            if len(anchor) >= 2 and anchor not in anchors:
                anchors.append(anchor)
    return anchors


def _loses_history_anchor(output: str, history: list[str]) -> bool:
    """消解结果是否丢失了历史中的引号锚点（大小写不敏感的子串校验）。"""
    text = str(output or "").lower()
    if not text:
        return False
    return any(anchor.lower() not in text for anchor in _history_quoted_anchors(history))


def _model_cache_signature(model) -> str:
    """取模型身份用于缓存键；无身份（测试 fake/未绑定）返回空串 → 跳过缓存。"""
    model_name = ""
    for attr in ("model_name", "model", "_pool_model_id"):
        value = getattr(model, attr, None)
        if isinstance(value, str) and value.strip():
            model_name = value.strip()
            break
    if not model_name:
        return ""
    provider = ""
    ref = getattr(model, "_requested_model_ref", None)
    if isinstance(ref, dict):
        provider = str(ref.get("provider") or "").strip()
    pool_id = str(getattr(model, "_pool_model_id", "") or "").strip()
    return f"{provider}:{model_name}:{pool_id}"


class MemoryQueryRewriter:
    """把用户提问改写成一句完整检索查询；不可用时返回 None（调用方退回单查询）。"""

    _executor = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="mem-rw")
    _inflight = 0
    _lock = threading.Lock()
    _model = None

    # ------------------------------------------------------------------
    def rewrite(self, query: str, *, cache_scope: str = "") -> Optional[str]:
        cfg = getattr(settings, "query_rewrite", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return None
        text = str(query or "").strip()
        if not text:
            return None

        prompt = self._build_prompt(text[: int(cfg.max_query_chars or 120)])
        return self._complete(prompt, text, tag="查询改写", cache_scope=cache_scope)

    # ------------------------------------------------------------------
    def resolve(
        self, query: str, history: list[str] | None, *, cache_scope: str = ""
    ) -> Optional[str]:
        """多轮指代消解：把「上一轮问题 + 本轮追问」合成自包含检索问题。

        为什么需要（2026-11-08 实测）：追问（「那它贵不贵」）本身不含目标信息，
        直接检索命中率只有 12%，而这类问法占真实问法的约 1/4。

        与 ``rewrite`` 的区别：改写是「把一句话说得更完整」，消解是「补上指代对象」；
        两者共用同一个模型与线程池，但提示词不同（``memory_coreference``）。

        Returns:
            补全后的问题；无历史 / 不可用 / 超时 / 结果无效时返回 None（调用方用原句）。
        """
        cfg = getattr(settings, "query_rewrite", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return None
        text = str(query or "").strip()
        prev = [str(h).strip() for h in (history or []) if str(h).strip()]
        if not text or not prev:
            return None

        model = self._get_model()
        if model is None:
            return None
        try:
            from internal.service.prompt_sync_service import PromptSyncService

            prompt = PromptSyncService.get_prompt(
                COREFERENCE_PROMPT_KEY,
                history=" / ".join(prev[-6:])[:400],
                query=text[:120],
            )
        except Exception:
            logger.warning("指代消解 prompt 读取失败", exc_info=True)
            return None
        if not prompt:
            logger.info("指代消解 prompt 未就绪，跳过")
            return None
        resolved = self._complete(prompt, text, tag="指代消解", cache_scope=cache_scope)
        if resolved and _loses_history_anchor(resolved, prev):
            logger.info("指代消解丢失历史锚点，退回确定性兜底 query=%r", text[:80])
            return None
        return resolved

    # ------------------------------------------------------------------
    def translate_to_chinese(self, query: str, *, cache_scope: str = "") -> Optional[str]:
        """跨语言查询翻译：英文/混合语言提问 → 中文检索查询（失败返回 None）。

        与 rewrite/resolve 共用同一模型（公共 AI feature ``memory_query_rewrite``）、
        同一超时/并发闸/规范化出口，确保翻译失败时 fail-open 回原查询，绝不阻断召回。
        保留专有名词/编号由 prompt 约束。
        """
        cfg = getattr(settings, "query_rewrite", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return None
        text = str(query or "").strip()
        if not text:
            return None
        try:
            from internal.service.prompt_sync_service import PromptSyncService

            prompt = PromptSyncService.get_prompt(
                CROSSLINGUAL_PROMPT_KEY,
                query=text[: int(cfg.max_query_chars or 120)],
            )
        except Exception:
            logger.warning("跨语言查询翻译 prompt 读取失败", exc_info=True)
            return None
        if not prompt:
            logger.info("跨语言查询翻译 prompt 未就绪，跳过")
            return None
        return self._complete(prompt, text, tag="跨语言翻译", cache_scope=cache_scope)

    # ------------------------------------------------------------------
    def _complete(
        self,
        prompt: Optional[str],
        original: str,
        *,
        tag: str,
        cache_scope: str = "",
    ) -> Optional[str]:
        """统一的「一次 LLM 补全 → 规范化」执行器（rewrite/resolve/expand 共用）。

        三条路共用一个线程池、一个并发闸（背压）和同一套超时语义：任何失败都
        返回 None，调用方退回原查询——增强项绝不能把召回拖死。
        """
        cfg = getattr(settings, "query_rewrite", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return None
        if not prompt:
            return None
        model = self._get_model()
        if model is None:
            return None
        cache_sig = _model_cache_signature(model)
        if cache_sig:
            cached = recall_cache.get_query_understanding(
                cache_scope, tag, cache_sig, prompt, original
            )
            if cached:
                logger.debug("记忆%s命中查询理解缓存", tag)
                return cached

        with self._lock:
            if self._inflight >= _MAX_INFLIGHT:
                # 背压：增强项宁可这次不做，也不排队拖垮召回预算
                logger.info("记忆%s跳过：并发已满", tag)
                return None
            type(self)._inflight += 1
        # 计数必须在**本函数**归还：此前放在子线程 `_invoke` 的 finally 里，
        # 一旦 submit 抛异常或 `_invoke` 卡死（LLM 挂起），计数永不归还 →
        # 泄漏满上限后所有改写/指代消解被永久跳过（线上表现为「追问慢慢变差」）。
        try:
            from internal.service.model_failover_context import propagate_context

            future = self._executor.submit(propagate_context(self._invoke), model, prompt)
            try:
                raw = future.result(timeout=float(cfg.timeout_seconds or 12.0))
            except FuturesTimeout:
                # 超时的任务若还没开始执行就取消，别让它继续排队挤占后续请求
                future.cancel()
                logger.info("记忆%s超时（%.1fs），退回原查询", tag, cfg.timeout_seconds)
                return None
        except Exception:
            logger.warning("记忆%s失败，退回原查询", tag, exc_info=True)
            return None
        finally:
            with self._lock:
                type(self)._inflight -= 1
        result = self._normalize(raw, original)
        if result and cache_sig:
            recall_cache.set_query_understanding(
                cache_scope, tag, cache_sig, prompt, original, result
            )
        return result

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    def _invoke(self, model, prompt: str):
        """真正调用模型（并发计数由 ``_complete`` 统一归还，这里不再管理）。"""
        return model.invoke(prompt)

    @classmethod
    def _get_model(cls):
        """成功才缓存：未绑定/取模型失败时下次重试（admin 绑好后无需重启）。"""
        if cls._model is not None:
            return cls._model
        try:
            from internal.service.language_model_service import LanguageModelService

            cls._model = LanguageModelService.get_feature_model(FEATURE_KEY)
        except Exception:
            logger.info("记忆查询改写模型未绑定，跳过改写")
            cls._model = None
        return cls._model

    @staticmethod
    def _build_prompt(query: str) -> Optional[str]:
        try:
            from internal.service.prompt_sync_service import PromptSyncService

            prompt = PromptSyncService.get_prompt(PROMPT_KEY, query=query)
        except Exception:
            logger.warning("记忆查询改写 prompt 读取失败", exc_info=True)
            return None
        if not prompt:
            # prompt 未同步（YAML 未登记/服务未重启）：不改写，绝不硬编码兜底文案
            logger.info("记忆查询改写 prompt 未就绪，跳过改写")
            return None
        return prompt

    @staticmethod
    def _normalize(raw, original: str) -> Optional[str]:
        """取第一行、去引号/标点、限长；与原句相同或空则视为无效。"""
        content = getattr(raw, "content", raw)
        if isinstance(content, list):
            content = "\n".join(
                str(part.get("text", "") if isinstance(part, dict) else part)
                for part in content
            )
        text = str(content or "").strip().split("\n")[0].strip()
        text = text.strip(_QUOTE_CHARS + "？?。.，, ")
        text = re.sub(r"\s+", " ", text)
        if not text or len(text) < 4:
            return None
        # 比较前给原句做同样的去标点：否则「那条线住哪方便？」与模型返回的
        # 「那条线住哪方便」不相等，被当成有效改写（实际零改动），白白多跑一次检索。
        original_norm = str(original or "").strip().strip(_QUOTE_CHARS + "？?。.，, ")
        if text == original_norm:
            return None
        return text[:80]


__all__ = [
    "MemoryQueryRewriter",
    "PROMPT_KEY",
    "COREFERENCE_PROMPT_KEY",
    "CROSSLINGUAL_PROMPT_KEY",
    "FEATURE_KEY",
]
