"""词面/实体召回通道（单机版）：jieba 分词 + IDF，按主体建倒排索引。

为什么需要（2026-11-08/09 实测）
--------------------------------
269 条记忆规模下，向量通道端到端只有 ~20%；但**词面通道与向量互补**：
在「带实体词」的真实问法上词面 39.5% 反超向量 29.5%，两者**并集**到 59.2%
（总体 18.6% → 30.2%，相对 +62%）。而 BM25 分支因为 Neo4j 全文索引用 standard
分析器、整句短语在中文上恒空，等于这条通道一直没生效。

设计要点
--------
- **按主体建索引**：倒排表 `token -> {memory_id}`，只在某个 owner 的记忆集合内检索；
  索引放 Redis（TTL 可配），首次构建做一次 DB 扫描（该 owner 的 active 记忆），
  后续查询只做 token 查表。
- **IDF 加权**：越少见的词权重越高，避免「我/今天」这类高频词主导排序。
- **不做同义词扩展**：这一层只负责「字面命中」，语义由向量通道负责；两者并集。
- **fail-open**：Redis/分词/DB 任何一步失败都返回空列表，不影响其它通道。

与 ``_tkg_recall`` 的区别：后者走 Neo4j 全文索引（短语模式，中文自然问句恒空）；
本模块走 Python 分词 + 倒排，不依赖索引分析器。
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Optional

from internal.config.memory_settings import settings

logger = logging.getLogger(__name__)

# 只保留「有信息量」的 token：2 个以上汉字，或字母/数字串（型号、品牌、编号）
_TOKEN_RE = re.compile(r"[0-9A-Za-z_]+|[\u4e00-\u9fff]{2,}")
_INDEX_KEY = "memory:lexical_index:{owner}"
_MAX_TOKENS_PER_DOC = 40


class LexicalRecallService:
    """按主体建倒排索引并做 IDF 加权的词面召回。"""

    # ------------------------------------------------------------------
    def search(
        self,
        query: str,
        owner_key: str,
        top_k: int,
        *,
        allowed_types: Optional[set[str]] = None,
    ) -> list[tuple[str, float, str]]:
        """返回 ``[(memory_id, score, content)]``，按分数降序；无命中返回空列表。

        Args:
            allowed_types: 视图声明的 pg memory_type 白名单；None=不限。
                词面通道必须遵守同一视图约束，否则会把 episode/diary 混进画像查询。
        """
        cfg = getattr(settings, "lexical", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return []
        tokens = self._tokens(query)
        if not tokens:
            return []
        index = self._load_index(owner_key)
        if not index:
            return []
        inv: dict[str, list[str]] = index.get("inv") or {}
        idf: dict[str, float] = index.get("idf") or {}
        docs: dict[str, dict] = index.get("docs") or {}

        def _ok(mid: str) -> bool:
            if allowed_types is None:
                return True
            return str((docs.get(mid) or {}).get("t") or "") in allowed_types

        score: dict[str, float] = {}
        for tok in tokens:
            for mid in inv.get(tok, ()):  # 精确实体/词命中
                if not _ok(mid):
                    continue
                score[mid] = score.get(mid, 0.0) + float(idf.get(tok, 1.0))
        if not score:
            # 子串兜底：「咖啡」命中「美式咖啡」这类词形差异（权重减半）
            for tok in tokens:
                for key, mids in inv.items():
                    if tok == key or (len(tok) >= 2 and (tok in key or key in tok)):
                        for mid in mids:
                            if not _ok(mid):
                                continue
                            score[mid] = score.get(mid, 0.0) + float(idf.get(key, 1.0)) * 0.5
        # 触发词子串匹配：别名出现在查询里即命中（单字别名权重减半，抑制误召回）
        alias_map = index.get("aliases") or {}
        if alias_map:
            qlow = str(query or "")
            for alias, mids in alias_map.items():
                if not alias or alias not in qlow:
                    continue
                weight = 1.0 if len(alias) >= 2 else 0.5
                for mid in mids:
                    if not _ok(mid):
                        continue
                    score[mid] = score.get(mid, 0.0) + weight
        if not score:
            return []
        ranked = sorted(score.items(), key=lambda kv: -kv[1])[:top_k]
        # 归一化到 [0,1]（与其它通道同量纲，混合评分才有意义）
        top = ranked[0][1] or 1.0
        return [
            (mid, round(s / top, 4), str((docs.get(mid) or {}).get("c") or ""))
            for mid, s in ranked
        ]

    # ------------------------------------------------------------------
    def invalidate(self, owner_key: str) -> None:
        """失效词面索引缓存。

        写入/归档/删除/合并后必须调用：索引 TTL 默认 600s，期间旧内容会被
        词面通道继续召回（2026-11-28 审计）。
        """
        redis_client = self._redis()
        if redis_client is None or not owner_key:
            return
        try:
            redis_client.delete(_INDEX_KEY.format(owner=owner_key))
        except Exception:
            logger.warning("lexical_recall: 失效索引缓存失败", exc_info=True)

    def rare_tokens(
        self,
        text: str,
        owner_key: str,
        *,
        exclude_text: str = "",
        top_k: int = 2,
    ) -> list[str]:
        """从一段文本里取「相对当前语料足够稀有」的词元，用于二跳桥接查询。

        为什么需要（2026-12-19 多跳基准实测）：问题只提到项目名，但第二跳记忆
        只含负责人姓名（如「卢辰」）。首轮检索能拿到项目→负责人这条 A，却拿不到
        只含「卢辰」的 B；把 A 的全文直接拿去做词面检索会被大量模板化通用词
        （项目/负责/增长…）淹没——IDF 之和反而压过唯一的姓名。

        这里只挑出「不在原查询里、且 IDF 足够高」的最多 ``top_k`` 个词元，让调用方
        用它们做一次极轻量的桥接词面查询；索引读取失败/无稀有词返回空列表（fail-open）。
        """
        cfg = getattr(settings, "lexical", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return []
        tokens = self._tokens(str(text or "")[:300])
        if not tokens:
            return []
        excluded = set(self._tokens(str(exclude_text or "")))
        index = self._load_index(owner_key)
        if not index:
            return []
        idf: dict[str, float] = index.get("idf") or {}
        scored = [
            (float(idf.get(tok, 0.0) or 0.0), tok)
            for tok in tokens
            if tok not in excluded and float(idf.get(tok, 0.0) or 0.0) > 0.0
        ]
        if not scored:
            return []
        # 只保留明显比语料普通词更稀有的 token：以本轮最高 IDF 为基准设高下限
        # （65%）。实测 35% 会把「重点/会员」这类模板词一起带上，多模板词 IDF
        # 之和反超唯一姓名，桥接候选被其它项目记忆淹没；只保留近似最稀有的实体，
        # 才能让「卢辰」精确命中只含该姓名的第二跳记忆。
        top_idf = max(weight for weight, _ in scored)
        if top_idf < 1.5:
            return []
        floor = max(1.2, top_idf * 0.65)
        rare = [tok for weight, tok in sorted(scored, reverse=True) if weight >= floor]
        return rare[: max(int(top_k), 1)]

    def _load_index(self, owner_key: str) -> Optional[dict]:
        cfg = getattr(settings, "lexical", None)
        ttl = int(getattr(cfg, "index_ttl_seconds", 600) or 600)
        redis_client = self._redis()
        key = _INDEX_KEY.format(owner=owner_key)
        if redis_client is not None:
            try:
                raw = redis_client.get(key)
                if raw:
                    return json.loads(raw)
            except Exception:
                logger.debug("词面索引读取失败（重建）", exc_info=True)
        index = self._build_index(owner_key)
        if index and redis_client is not None:
            try:
                redis_client.setex(key, ttl, json.dumps(index))
            except Exception:
                logger.debug("词面索引写缓存失败（忽略）", exc_info=True)
        return index

    def _build_index(self, owner_key: str) -> Optional[dict]:
        """扫描该主体的 active 记忆，建 token 倒排 + IDF。失败返回 None。"""
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.database_extension import db
            from sqlalchemy import text

            owner = MemoryOwnerKey.parse(owner_key)
            where, binds = owner.pg_sql_predicate("um")
            rows = db.session.execute(
                text(
                    f"""SELECT um.id::text AS id, um.content, um.memory_type,
                               coalesce(um.metadata->>'aliases', '') AS aliases,
                               coalesce(um.metadata->>'memory_point', '') AS memory_point,
                               coalesce(um.metadata->>'raw_content', '') AS raw_content,
                               coalesce(um.metadata->>'questions', '') AS questions
                        FROM user_memory um
                        WHERE {where} AND um.status='active'
                          AND um.memory_type NOT IN ('diary', 'secret')"""
                ),
                binds,
            ).fetchall()
            if not rows:
                return {"inv": {}, "idf": {}, "docs": {}, "n": 0}
            inv: dict[str, list[str]] = {}
            alias_inv: dict[str, list[str]] = {}
            docs: dict[str, dict] = {}
            for mid, content, mtype, aliases_raw, point, raw_content, questions_raw in rows:
                text = str(content or "")
                docs[mid] = {"c": text[:300], "t": str(mtype or "")}
                # 索引三类文本：原文要点 + 触发词（别名）+ 记忆点（原文细节句）。
                # 触发词解决「用户口语用上位词/别称」的对不上（2026-11-09 实测：
                # 真实链路语料 direct 98.5% / colloquial 5.8%，差的就是这一层）。
                alias_text = ""
                if aliases_raw:
                    try:
                        alias_text = " ".join(str(x) for x in json.loads(aliases_raw))
                    except Exception:
                        alias_text = str(aliases_raw)
                for a in (alias_text.split() if alias_text else []):
                    key = str(a).strip()
                    if 1 <= len(key) <= 6:
                        alias_inv.setdefault(key, []).append(mid)
                # 原始对话文本（用户原话）也进索引：这是「写入侧与召回侧对应」的关键——
                # 用户复述自己说过的话时，字面就落在 raw_content 里（摘要会抹掉这些词）。
                # 摘要/别名/记忆点/原话四者叠加，覆盖「结论式」「口语别称」「原话复述」三种问法。
                raw_text = str(raw_content or "")[:300]
                # 问题式锚点（写入时生成的「用户可能怎么问」）：保留问句语气与意图词
                # （够不够/怎么样/在哪），比单词别名更能对上口语改写的问法。
                q_text = ""
                if questions_raw:
                    try:
                        q_text = " ".join(str(x) for x in json.loads(questions_raw))
                    except Exception:
                        q_text = str(questions_raw)
                indexed = " ".join([text, alias_text, str(point or ""), raw_text, q_text])
                for tok in self._tokens(indexed)[:_MAX_TOKENS_PER_DOC]:
                    inv.setdefault(tok, []).append(mid)
            total = max(len(rows), 1)
            idf = {tok: round(math.log(1 + total / len(ids)), 4) for tok, ids in inv.items()}
            # 触发词单独一张表，按**子串**匹配（Lorebook 语义）：用户口语里最常用的是
            # 单字上位词（「菜」「钱」），分词后会被当成单字丢掉（2026-11-09 实测：
            # 「这周菜还够吃吗」分词只剩「周菜/够吃」，与别名「买菜/食材」完全对不上）。
            return {
                "inv": inv,
                "idf": idf,
                "docs": docs,
                "aliases": alias_inv,
                "n": len(rows),
            }
        except Exception:
            logger.warning("词面索引构建失败（该通道跳过）", exc_info=True)
            return None

    @staticmethod
    def _redis():
        try:
            from internal.context import current_app

            return current_app.extensions.get("redis")
        except Exception:
            return None

    @staticmethod
    def _tokens(text: str) -> list[str]:
        """jieba 分词后保留有信息量的 token（去单字、去重、限长）。"""
        raw = str(text or "").strip()
        if not raw:
            return []
        try:
            import jieba

            parts = jieba.lcut(raw)
        except Exception:
            parts = _TOKEN_RE.findall(raw)
        out: list[str] = []
        seen: set[str] = set()
        for part in parts:
            tok = str(part or "").strip()
            if len(tok) < 2 or len(tok) > 12:
                continue
            if not _TOKEN_RE.fullmatch(tok):
                continue
            if tok in seen:
                continue
            seen.add(tok)
            out.append(tok)
            if len(out) >= _MAX_TOKENS_PER_DOC:
                break
        return out


__all__ = ["LexicalRecallService"]
