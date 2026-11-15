"""召回需求判定门（Recall Gate）：先判「这条消息需不需要记忆」，再决定检索。

## 为什么需要（2026-11-15 NILL 实测）

此前**每条**用户消息都走记忆检索并注入 system prompt，导致：

- 用户问「现在几点了」→ 检索到「NILL 写周报偏好要点式」→ 模型答
  「我记得你之前提到过：…这次我会按你的偏好来考虑」，牛头不对马嘴；
- 用户说「这里有只兔子」→ 检索到无关流水 → 复述成「我记得你提过…」；
- 寒暄「你好」也触发一次完整检索（浪费一次 2.5s + 一次 embed 2.4s）。

用户明确要求：**情愿多一次 LLM 调用**，也要判准「要不要召回 / 只需画像 / 完整召回」。

## 三档语义（单一权威）

| need | 含义 | 注入内容 |
|---|---|---|
| `none` | 寒暄 / 时间天气 / 纯代码·文案任务 / 与用户无关 | **什么都不注入** |
| `profile` | 问用户偏好·身份·画像（"我喜欢什么回答风格"） | 只注入画像（Digest / 编译层） |
| `full` | 涉及用户历史·项目·关系·目标·承诺 | 完整召回（多通道 + rerank） |

## 两级判定（保护体验）

1. **规则快路径（毫秒）**：只判**确定无个人指涉**的寒暄/时间 → `none`，省掉一次 LLM；
2. **LLM 判定（cheap model）**：其余一律交 LLM（用户明确接受这次额外调用）。
   超时/失败 → **`full`**（保守：宁可多召回，也不因分类失败而失忆）。

## 并行不增延迟

接入方（`user_memory_recall`）**同时**启动本判定与检索，`none` 时丢弃检索结果：
总延迟 ≈ max(gate, recall)，而不是两者相加。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

NEED_NONE = "none"
NEED_PROFILE = "profile"
NEED_FULL = "full"
NEEDS = frozenset({NEED_NONE, NEED_PROFILE, NEED_FULL})

#: 规则快路径：明确不需要任何记忆的输入（毫秒级判定，省一次 LLM）
#: 只放**确定无个人指涉**的模式；任何可能涉及用户偏好的都不放（交给 LLM）。
_TRIVIAL_PATTERNS = (
    # 纯问候/社交
    r"^(你好|您好|hi|hello|在吗|在不在|早上好|下午好|晚上好|晚安|谢谢|多谢|好的|ok|收到)[\s!！。.~～]*$",
    # 纯时间/日期/天气（系统时钟就能答，不需要记忆）
    r"^(现在|当前)?(几点|几号|几号了|星期几|周几|什么时间|什么日子)[了？?]*$",
    r"^今天(是)?(几号|星期几|周几)[了？?]*$",
    r"^(今天|明天|现在)?的?(天气|气温|下雨|下雪)",
)

#: 判定失败时的保守档位：宁可全量召回，也不因分类失败而失忆
FAIL_OPEN_NEED = NEED_FULL


@dataclass(frozen=True)
class RecallNeed:
    """召回需求判定结果（不可变，便于审计）。"""

    need: str
    reason: str = ""
    source: str = "llm"  # rule / llm / fallback

    @property
    def skip(self) -> bool:
        return self.need == NEED_NONE


def is_trivial(query: str) -> bool:
    """规则快路径：明确不需要记忆的输入（毫秒级）。"""
    text = str(query or "").strip().lower()
    if not text:
        return True
    return any(re.search(p, text, re.IGNORECASE) for p in _TRIVIAL_PATTERNS)


def parse_need(raw: str) -> tuple[str, str]:
    """解析 LLM 输出 → (need, reason)。非法输出返回空 need（由调用方 fail-open）。"""
    text = str(raw or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return "", ""
    try:
        data = json.loads(text[start : end + 1])
    except Exception:
        return "", ""
    need = str(data.get("need") or "").strip().lower()
    if need not in NEEDS:
        return "", ""
    return need, str(data.get("reason") or "").strip()[:30]


class MemoryRecallGate:
    """判断一条用户消息需要哪一档记忆（none / profile / full）。"""

    #: LLM 判定超时（秒）。实测 deepseek-v4.1-flash 判定一次约 **5.6s**
    #: （reasoning 阶段占大头，`max_tokens=24` 会把额度全耗在 reasoning 上、
    #: content 返回空——这是实测踩过的坑，所以**不要**限制输出长度）。
    #: 8s 留余量；超时则 fail-open 到 full（宁可多召回，不失忆）。
    TIMEOUT_SECONDS = 8.0
    #: 同 query 判定结果缓存 TTL（秒）—— 重复提问不重复判定
    CACHE_TTL_SECONDS = 300

    def __init__(self, db=None, llm=None, redis_client=None) -> None:
        self._db = db
        self._llm = llm
        self._redis = redis_client

    # ------------------------------------------------------------------
    def judge(self, query: str, *, history: list[str] | None = None) -> RecallNeed:
        """判定召回需求；任何异常都 fail-open 到 `full`（绝不因判定失败而失忆）。"""
        text = str(query or "").strip()
        if is_trivial(text):
            return RecallNeed(NEED_NONE, "寒暄/时间类，无需记忆", source="rule")

        cached = self._cache_get(text)
        if cached is not None:
            return cached

        need, reason = "", ""
        try:
            need, reason = self._ask_llm(text, history or [])
        except Exception:
            logger.warning("召回需求判定失败（fail-open 到 full）", exc_info=True)

        if not need:
            result = RecallNeed(FAIL_OPEN_NEED, "判定失败，保守全量召回", source="fallback")
        else:
            result = RecallNeed(need, reason, source="llm")
        self._cache_set(text, result)
        return result

    # ------------------------------------------------------------------
    def _ask_llm(self, query: str, history: list[str]) -> tuple[str, str]:
        from internal.service.language_model_service import LanguageModelService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        prompt = SystemPromptLibraryService().get_prompt_or_default(
            "memory_recall_gate_prompt"
        ).format(
            query=query[:200],
            history=" / ".join(h for h in history[-3:] if h)[:200] or "（无）",
        )
        # 用记忆链路既有的 feature model，而不是 `get_cheap_chat_model()`
        # （后者走模型池 tier 1；未绑定时抛异常 → 判定永远 fail-open 到 full，
        # 2026-11-15 实测四条 query 全部 fallback）。
        # 判定门属于记忆链路，模型归属也放在记忆链路，不新增 tier 依赖。
        llm = self._llm or LanguageModelService.get_feature_model(
            "memory_entity_extraction"
        )
        raw = self._invoke_with_timeout(llm, prompt)
        return parse_need(raw)

    def _invoke_with_timeout(self, llm, prompt: str) -> str:
        """带超时的调用（超时返回空串 → 上层 fail-open 到 full）。"""
        from concurrent.futures import ThreadPoolExecutor
        from concurrent.futures import TimeoutError as FuturesTimeout

        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="recall-gate")
        try:
            # 不要限制 max_tokens：实测 `max_tokens=24` 时 reasoning 阶段把额度
            # 吃光、content 返回空串（3.3s 白等）。不限制时 5.6s 正常返回 JSON。
            fut = pool.submit(lambda: llm.invoke(prompt))
            msg = fut.result(timeout=self.TIMEOUT_SECONDS)
            return str(getattr(msg, "content", msg) or "")
        except FuturesTimeout:
            logger.info("召回需求判定超时（%.1fs），fail-open 到 full", self.TIMEOUT_SECONDS)
            fut.cancel()
            return ""
        finally:
            pool.shutdown(wait=False)

    # ------------------------------------------------------------------
    def _cache_key(self, query: str) -> str:
        import hashlib

        digest = hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]
        return f"mem:recall_gate:{digest}"

    def _cache_get(self, query: str) -> RecallNeed | None:
        client = self._redis
        if client is None:
            try:
                from flask import current_app

                client = current_app.extensions.get("redis")
            except Exception:
                return None
        if client is None:
            return None
        try:
            raw = client.get(self._cache_key(query))
            if not raw:
                return None
            data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
            need = str(data.get("need") or "")
            if need in NEEDS:
                return RecallNeed(need, str(data.get("reason") or ""), source="cache")
        except Exception:
            logger.debug("召回需求缓存读取失败（忽略）", exc_info=True)
        return None

    def _cache_set(self, query: str, result: RecallNeed) -> None:
        client = self._redis
        if client is None:
            try:
                from flask import current_app

                client = current_app.extensions.get("redis")
            except Exception:
                return
        if client is None:
            return
        try:
            client.setex(
                self._cache_key(query),
                self.CACHE_TTL_SECONDS,
                json.dumps({"need": result.need, "reason": result.reason}, ensure_ascii=False),
            )
        except Exception:
            logger.debug("召回需求缓存写入失败（忽略）", exc_info=True)
