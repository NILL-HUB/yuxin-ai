"""记忆召回重排（Rerank）：对深检候选做交叉编码器重排。

为什么需要它（2026-11-06 实测）：60 条跨用户评估集里，深检命中 98.3%，但注入
只有 61.7%——目标记忆常常排在 top_k 之外，被高分但无关的候选挤掉。Rerank 用
交叉编码器直接给「查询 × 候选」打分，把真正相关的候选提到前面，不依赖关键词。

模型/凭证来源：**模型池**（``model_pool_config`` 中 ``model_type='rerank'`` 的
active 模型 + 对应 provider 的 KEY），不在代码里硬编码模型名；未配置时自动跳过。

降级：任何异常（无凭证/超时/非 2xx/解析失败）都返回原顺序，绝不影响召回。
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


class MemoryReranker:
    """对 ``RetrievalResult`` 列表按交叉编码器相关性重排。"""

    def __init__(
        self,
        timeout_seconds: float = 3.0,
        max_candidates: int = 20,
        batch_size: int = 0,
    ) -> None:
        self._timeout = float(timeout_seconds)
        self._max_candidates = int(max_candidates)
        # >0 时按批并发调用（模型调用是 I/O 等待，时间可以重叠）：
        # 实测 200 条候选单次调用 2.1–2.8s，切成 4×50 并发后墙钟约 0.6–0.8s。
        self._batch_size = int(batch_size or 0)
        self._credentials: Optional[dict] = None

    # ------------------------------------------------------------------
    def _load_credentials(self) -> Optional[dict]:
        if self._credentials is not None:
            return self._credentials or None
        try:
            from internal.service.language_model_service import LanguageModelService

            creds = LanguageModelService.get_provider_credentials(model_type="rerank")
            if not creds or not creds.get("api_key") or not creds.get("model"):
                logger.info("MemoryReranker: 模型池未配置 rerank 模型，跳过重排")
                self._credentials = {}
                return None
            self._credentials = creds
            return creds
        except Exception:
            logger.warning("MemoryReranker: 读取 rerank 凭证失败，跳过重排", exc_info=True)
            self._credentials = {}
            return None

    @staticmethod
    def _endpoint(base_url: str) -> str:
        base = str(base_url or "").rstrip("/")
        if base.endswith("/v1"):
            return base + "/rerank"
        return base + "/v1/rerank" if base else ""

    # ------------------------------------------------------------------
    def rerank(self, query: str, results: list) -> list:
        """按相关性重排；失败返回原列表（调用方无需 try/except）。"""
        if not query or len(results) < 2:
            return results
        creds = self._load_credentials()
        if creds is None:
            return results

        candidates = list(results)[: self._max_candidates]
        tail = list(results)[self._max_candidates :]
        documents = [str(getattr(x, "content", "") or "")[:1000] for x in candidates]
        if not any(documents):
            return results

        try:
            scores = self._score_documents(query, documents, creds)
            if not scores:
                return results
        except Exception:
            logger.warning("MemoryReranker: rerank 调用失败，保持原顺序", exc_info=True)
            return results

        for idx, item in enumerate(candidates):
            relevance = max(0.0, min(1.0, scores.get(idx, 0.0)))
            pre_score = float(getattr(item, "score", 0.0) or 0.0)
            item.metadata = {
                **(getattr(item, "metadata", None) or {}),
                "rerank_score": relevance,
                "pre_rerank_score": pre_score,
            }

        # 排序主键 = 交叉编码器分，并列时用原混合分次序。
        #
        # 为什么不再融合成一个分数（2026-11-07 同批 120 条实测）：
        # - 原实现 ``score = max(rerank, pre*0.8)`` 让 rerank **完全失效**：
        #   Qwen3-Reranker 给无关项 1e-5 量级、正确项 0.2 量级，而原混合分全挤在
        #   0.36–0.43 的窄带里，``pre*0.8`` 恒大于 rerank → 排序等于没变。
        #   反例：「你现在有伴儿没」目标「我单身…」rerank 第 1、原分第 14。
        # - top-5 命中率对比：原分排序 38.5% / rerank 排序 **100%** / RRF 融合
        #   99.1%（目标在候选池内的 109 条上）；中位名次 原分 7 → rerank 1。
        # 因此排序只认 rerank；``item.score`` 保留原混合分不动——下游
        # ``min_score`` / ``score_ratio`` 门槛是按混合分量纲标定的，改成
        # rerank 概率会让 0.20 的绝对门槛把所有结果滤空。
        candidates.sort(
            key=lambda x: (
                float((getattr(x, "metadata", None) or {}).get("rerank_score") or 0.0),
                float(getattr(x, "score", 0.0) or 0.0),
            ),
            reverse=True,
        )
        return candidates + tail

    # ------------------------------------------------------------------
    def _score_documents(self, query: str, documents: list[str], creds: dict) -> dict:
        """给候选打分；超过 batch_size 时按批**并发**调用，返回 {index: score}。

        并发是必须的：模型调用是 I/O 等待，200 条候选单次调用要 2.1–2.8s，
        切成 4×50 并发后墙钟约 0.6–0.8s（2026-11-09 实测）。
        """
        if self._batch_size and len(documents) > self._batch_size:
            chunks = [
                (s, min(s + self._batch_size, len(documents)))
                for s in range(0, len(documents), self._batch_size)
            ]
            scores: dict[int, float] = {}
            with ThreadPoolExecutor(max_workers=min(8, len(chunks))) as pool:
                futures = {
                    pool.submit(self._call_once, query, documents[s:e], creds): (s, e)
                    for s, e in chunks
                }
                for fut in as_completed(futures):
                    s, e = futures[fut]
                    for i, sc in enumerate(fut.result()):
                        scores[s + i] = sc
            return scores
        return {i: sc for i, sc in enumerate(self._call_once(query, documents, creds))}

    def _call_once(self, query: str, documents: list[str], creds: dict) -> list[float]:
        """单次（或带退避重试的）rerank 调用。

        429/5xx 必须重试（2026-11-09 实测）：高并发压测时 SiliconFlow 会返回 429，
        而 rerank 是 fail-open 的——不重试就会**静默退回原顺序**，线上表现为
        「多会话并发时记忆质量悄悄下降」，且没有任何用户可见症状。
        退避 0.2s/0.6s 两轮，最坏多花 0.8s，仍在召回预算内。
        """
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    resp = client.post(
                        self._endpoint(creds.get("base_url", "")),
                        headers={"Authorization": f"Bearer {creds['api_key']}"},
                        json={
                            "model": creds["model"],
                            "query": str(query)[:1000],
                            "documents": documents,
                            "top_n": len(documents),
                            "return_documents": False,
                        },
                    )
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                        time.sleep(0.2 if attempt == 0 else 0.6)
                        continue
                    resp.raise_for_status()
                    payload = resp.json()
                break
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt >= 2:
                    raise
                time.sleep(0.2 if attempt == 0 else 0.6)
        else:  # pragma: no cover - 循环必然 break 或 raise
            raise last_exc or RuntimeError("rerank 调用失败")
        out = [0.0] * len(documents)
        for item in payload.get("results") or []:
            idx = int(item.get("index", -1))
            if 0 <= idx < len(out):
                out[idx] = float(item.get("relevance_score") or 0.0)
        return out
