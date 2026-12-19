"""记忆召回重排（Rerank）：对深检候选做交叉编码器重排。

为什么需要它（2026-11-06 实测）：60 条跨用户评估集里，深检命中 98.3%，但注入
只有 61.7%——目标记忆常常排在 top_k 之外，被高分但无关的候选挤掉。Rerank 用
交叉编码器直接给「查询 × 候选」打分，把真正相关的候选提到前面，不依赖关键词。

模型/凭证来源：**模型池**（``resource_pool_config`` 中 ``model_type='rerank'`` 的
active 模型 + 对应 provider 的 KEY），不在代码里硬编码模型名；未配置时自动跳过。

降级：任何异常（无凭证/超时/非 2xx/解析失败）都返回原顺序，绝不影响召回。
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

import httpx

from internal.service.memory import recall_cache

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

    @staticmethod
    def _cache_model_signature(creds: dict) -> str:
        model = str(creds.get("model") or "").strip()
        if not model:
            return ""
        return "|".join(
            [
                str(creds.get("provider") or "").strip(),
                model,
                str(creds.get("base_url") or "").rstrip("/"),
            ]
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _document_text(item) -> str:
        """构造 rerank 的「文档表示」——文档构造的**唯一入口**。

        为什么不能只用 ``content``（2026-11-10 实测）：写入侧把用户原话压成要点时
        会剥掉表层词，而用户提问用的正是那些表层词（「这周菜还够吃吗」↔「在盒马买
        西兰花…」）。只拿 content 送交叉编码器，问法通道辛苦捞回的候选会被打成低分、
        在 top_k 截断时丢掉——实测并集候选 82.5%，重排后只剩 78.9%。

        文档 = 摘要（语义主体）+ 写入时生成的锚点（用户视角表述）：可能问法、
        触发词、原文细节句。三者同源（prompt 硬约束「不得引入原文没有的事实」）。
        """
        content = str(getattr(item, "content", "") or "")[:600]
        metadata = getattr(item, "metadata", None) or {}
        if not isinstance(metadata, dict):
            return content
        parts = [content] if content else []
        raw_questions = metadata.get("questions")
        questions = (
            [str(x).strip() for x in raw_questions if str(x).strip()][:10]
            if isinstance(raw_questions, (list, tuple))
            else []
        )
        if questions:
            parts.append("可能问法：" + "；".join(questions))
        raw_aliases = metadata.get("aliases")
        aliases = (
            [str(x).strip() for x in raw_aliases if str(x).strip()][:8]
            if isinstance(raw_aliases, (list, tuple))
            else []
        )
        if aliases:
            parts.append("触发词：" + "、".join(aliases))
        point = str(metadata.get("memory_point") or "").strip()
        if point:
            parts.append("细节：" + point)
        return "。".join(parts)[:1000]

    # ------------------------------------------------------------------
    @staticmethod
    def _select_candidates(results: list, max_candidates: int) -> list:
        """选出要送进交叉编码器的候选：按召回分组**轮转配额**，防止尾部饥饿。

        ## 2026-12-19 实测缺陷（为什么必须改）

        事实型查询会把主检索（profile+knowledge）与 episode/diary 补召合并：
        主检索 300 条 + episode 补召 300 条 = 600 条，而 rerank 只看前 300 条。
        旧实现按 ``source`` 分组后**按组顺序依次填满** 300 个名额；主检索先到，
        补召全部落进未打分的 ``tail``，随后 ``apply_recall_plan`` 把无 rerank 分的
        tail 当 0 分过滤掉——实测 1000 条语料里 book 题目标排在 episode 补召
        第 133 名却永远不会被 rerank 看见（n=600, scored=300, target post rank=433）。

        修复：分组使用 ``metadata.recall_segment``（episode_supplement /
        diary_supplement）优先，其次 ``source``；按组**轮转取头部**直到名额用尽，
        确保主检索、episode 补召、diary 补召都有候选进入交叉编码器。轮转保持每组
        内部的混合分排序，不改变「强通道头部优先」的语义。
        """
        if max_candidates <= 0:
            return []
        grouped: dict[str, list] = {}
        for item in results:
            meta = getattr(item, "metadata", None) or {}
            segment = str(meta.get("recall_segment") or "").strip()
            source = str(getattr(item, "source", "") or "")
            if not segment and meta.get("bridge_hit"):
                key = "segment:bridge"
            else:
                key = f"segment:{segment}" if segment else (source or "unknown")
            grouped.setdefault(key, []).append(item)

        group_keys = list(grouped.keys())
        positions = {key: 0 for key in group_keys}
        picked: list = []
        seen: set[int] = set()
        while len(picked) < max_candidates:
            progressed = False
            for key in group_keys:
                if len(picked) >= max_candidates:
                    break
                items = grouped[key]
                pos = positions[key]
                while pos < len(items) and id(items[pos]) in seen:
                    pos += 1
                if pos >= len(items):
                    positions[key] = pos
                    continue
                item = items[pos]
                positions[key] = pos + 1
                seen.add(id(item))
                picked.append(item)
                progressed = True
            if not progressed:
                break
        return picked

    # ------------------------------------------------------------------
    def rerank(self, query: str, results: list, *, cache_scope: str = "") -> list:
        """按相关性重排；失败返回原列表（调用方无需 try/except）。"""
        if not query or len(results) < 2:
            return results
        creds = self._load_credentials()
        if creds is None:
            return results

        candidates = self._select_candidates(results, self._max_candidates)
        picked_ids = {id(x) for x in candidates}
        tail = [x for x in results if id(x) not in picked_ids]
        documents = [self._document_text(x) for x in candidates]
        if not any(documents):
            return results

        try:
            # 整批分数缓存（owner 作用域 + rerank 模型 + 截断 query + 文档表示序列）：
            # 同一问题重问/重试且候选记忆未变时跳过 0.87s 的远程 rerank 调用；
            # 一个 query 只存一条记录（避免 300 候选中每候选一条 key 的 Redis 内存膨胀）；
            # 候选按文档文本排序成 canonical 序列再建键（cross-encoder 分数与文档顺序无关，
            # 检索/轮转顺序抖动不会造成整批失配）；文档内容变化（hash 变）自动失配整批重排，
            # 不缓存记忆结果本身。
            cache_sig = self._cache_model_signature(creds)
            query_text = str(query)[:1000]
            order = sorted(range(len(documents)), key=lambda i: documents[i])
            canonical_docs = [documents[i] for i in order]
            cached_scores = (
                recall_cache.get_rerank_scores(
                    cache_scope, cache_sig, query_text, canonical_docs
                )
                if cache_scope
                else None
            )
            if cached_scores is not None:
                scores = {
                    orig_idx: float(cached_scores[pos])
                    for pos, orig_idx in enumerate(order)
                }
            else:
                canonical_scores = self._score_documents(query, canonical_docs, creds)
                canonical_values = [
                    float(canonical_scores.get(pos, 0.0) or 0.0)
                    for pos in range(len(canonical_docs))
                ]
                if cache_scope and cache_sig and canonical_scores:
                    recall_cache.set_rerank_scores(
                        cache_scope,
                        cache_sig,
                        query_text,
                        canonical_docs,
                        canonical_values,
                    )
                scores = {
                    orig_idx: canonical_values[pos]
                    for pos, orig_idx in enumerate(order)
                }
            if not scores:
                return results
        except Exception:
            # error 级（原 warning 会被日志洪流淹没）：这是**静默降级**——
            # 重排失效、结果退回原顺序，用户侧不可见但记忆质量下降。
            logger.error(
                "MemoryReranker: rerank 调用失败，已静默降级为原顺序（精度下降）", exc_info=True
            )
            try:
                from internal.service.memory.recall_stats import record_rerank_degraded

                record_rerank_degraded()
            except Exception:
                pass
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

        退避梯度（2026-11-12 加强）：8 并发评测实测 1500 条里 83 次 429 在
        0.2/0.6s 两轮内仍恢复不了（供应商按秒限流），最终 fail-open。
        改为 4 次尝试、0.3/0.9/2.0s（最坏多花 3.2s，仍在召回预算内）。
        """
        _backoff = (0.3, 0.9, 2.0)
        last_exc: Optional[Exception] = None
        for attempt in range(len(_backoff) + 1):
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
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt < len(
                        _backoff
                    ):
                        time.sleep(_backoff[attempt])
                        continue
                    resp.raise_for_status()
                    payload = resp.json()
                break
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt >= len(_backoff):
                    raise
                time.sleep(_backoff[attempt])
        else:  # pragma: no cover - 循环必然 break 或 raise
            raise last_exc or RuntimeError("rerank 调用失败")
        out = [0.0] * len(documents)
        for item in payload.get("results") or []:
            idx = int(item.get("index", -1))
            if 0 <= idx < len(out):
                out[idx] = float(item.get("relevance_score") or 0.0)
        return out
