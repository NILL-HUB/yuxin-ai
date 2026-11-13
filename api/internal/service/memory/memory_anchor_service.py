"""记忆检索锚点：触发词（别名）+ 记忆点。

借鉴情感陪伴类产品的 Lorebook（SillyTavern World Info）：记忆不只靠「语义相似」被找回，
还靠**一组触发词**被激活。

为什么需要（2026-11-09 实测，真实写入链路语料）：
- direct（带实体词）召回 98.5%，**colloquial（口语改写）只有 5.8%**；
- 根因是口语用上位词/别称：记忆「在盒马买西兰花、胡萝卜、鸡胸肉」，用户问「这周菜还够吃吗」——
  零共享词，向量也拉不回来。

做法：写入后为每条记忆生成
- ``aliases``：2–3 个「用户可能怎么称呼这件事」的词（买菜/食材/囤菜）；
- ``memory_point``：原话里最有画面感的一句（逐字），既是检索锚点也是「它真的记得」的证据。

两者都写进 ``user_memory.metadata``（不改变 content，不影响其它通道），
由 ``LexicalRecallService`` 在建倒排时一并索引。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Optional

from internal.config.memory_settings import settings

logger = logging.getLogger(__name__)

PROMPT_KEY = "memory_anchor"
_NL = chr(10)


class MemoryAnchorService:
    """为记忆生成触发词与记忆点，并落到 PG metadata（失败静默，不影响写入）。"""

    # ------------------------------------------------------------------
    def extract(self, text: str) -> dict:
        """返回 ``{"aliases": [...], "memory_point": "..."}``；失败返回空结构。"""
        cfg = getattr(settings, "anchor", None)
        if cfg is None or not getattr(cfg, "enabled", False):
            return {"aliases": [], "memory_point": "", "questions": []}
        raw_text = str(text or "").strip()
        if len(raw_text) < 8:
            return {"aliases": [], "memory_point": "", "questions": []}
        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.prompt_sync_service import PromptSyncService

            prompt = PromptSyncService.get_prompt(PROMPT_KEY, text=raw_text[:400])
            if not prompt:
                return {"aliases": [], "memory_point": "", "questions": []}
            model = LanguageModelService.get_feature_model("memory_entity_extraction")
            # 接 AnchorConfig.timeout_seconds（此前是死配置）：探针以
            # 「多久没有新 token」判定死机，而不是总耗时上限——正常调用要 45s，
            # 按总耗时截断会误杀锚点。
            from internal.service.memory.llm_activity_probe import LLMActivityProbe

            # 探针返回聚合后的 AIMessage（非 str），必须取 .content
            message = LLMActivityProbe.invoke_with_probe(
                model,
                prompt,
                feature_key="memory_anchor",
                probe_interval=max(1, int(getattr(cfg, "timeout_seconds", 60.0) or 60.0)),
            )
            content = str(getattr(message, "content", message) or "").strip()
            data = self._parse(content)
        except Exception:
            logger.warning("记忆锚点生成失败（忽略）", exc_info=True)
            return {"aliases": [], "memory_point": "", "questions": []}
        return data

    # ------------------------------------------------------------------
    def attach(self, memory_id: str, owner_key: str, text: str) -> dict:
        """生成并写入 metadata；返回写入的锚点（失败返回空结构）。

        只更新已有行，不新建；任何异常都吞掉——锚点是增强项，绝不影响写入主流程。

        与 ``attach_precomputed`` 的关系（2026-11-12）：**本方法 = extract + 后者**，
        不重复任何写入逻辑。需要把 LLM 生成与主写入并行的调用方
        （``MemoryWriteService._parallel_extract``）直接调 ``attach_precomputed``，
        避免两次生成。
        """
        anchors = self.extract(text)
        return self.attach_precomputed(memory_id, owner_key, anchors)

    # ------------------------------------------------------------------
    def attach_precomputed(
        self, memory_id: str, owner_key: str, anchors: dict
    ) -> dict:
        """写入**已生成**的锚点（省掉 LLM 生成，供并行编排复用）。

        Args:
            memory_id: ``user_memory.id`` 或图节点 id（内部统一解析成 PG 行 id）
            owner_key: 主体键（``MemoryOwnerKey.to_key()``）
            anchors: ``{"aliases": [...], "memory_point": str, "questions": [...]}``

        Returns:
            传入的 anchors（失败也原样返回，调用方无需判断）。

        失败静默：锚点是增强项，绝不影响写入主流程。
        """
        anchors = anchors or {"aliases": [], "memory_point": "", "questions": []}
        if not anchors.get("aliases") and not anchors.get("memory_point") and not anchors.get(
            "questions"
        ):
            return anchors
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.database_extension import db
            from sqlalchemy import text as sql

            owner = MemoryOwnerKey.parse(owner_key)
            where, binds = owner.pg_sql_predicate("um")
            db.session.execute(
                sql(
                    f"""UPDATE user_memory um
                        SET metadata = coalesce(um.metadata, '{{}}'::jsonb)
                                       || CAST(:patch AS jsonb)
                        WHERE (um.id::text = :mid OR um.embedding_node_id = :mid) AND {where}"""
                ),
                {
                    "patch": json.dumps(
                        {
                            "aliases": anchors.get("aliases") or [],
                            "memory_point": anchors.get("memory_point") or "",
                            "questions": anchors.get("questions") or [],
                        },
                        ensure_ascii=False,
                    ),
                    "mid": memory_id,
                    **binds,
                },
            )
            db.session.commit()
        except Exception:
            logger.warning("记忆锚点写入失败（忽略） memory=%s", memory_id, exc_info=True)
            try:
                db.session.rollback()
            except Exception:
                pass
            return anchors

        # 问法也做向量：召回时用「查询 ↔ 问法」的语义相似度直接命中
        # （2026-11-10 实测：只做字面时口语改写卡在 44.7%，问法向量并集后到 94.7%）
        self._upsert_question_vectors(memory_id, owner_key, anchors.get("questions") or [])
        return anchors

    def _upsert_question_vectors(
        self, memory_id: str, owner_key: str, questions: list[str]
    ) -> None:
        """把问法向量写入 ``user_memory_question_embedding_1536``（失败静默）。

        **入参 id 可能是两种身份**（2026-11-10 实测事故）：
        - FULL/SUMMARY 路径返回的 ``memory_id`` 是**图节点 id**；
        - diary 路径返回的 ``projection_id`` 是 ``user_memory.id``。
        问法表的 ``memory_id`` 外键指向 ``user_memory.id``，直接用节点 id 插入会
        ``ForeignKeyViolation``，而异常被静默吞掉 → 真实生产写入的 question 向量
        **一直是空的**（只有回填和 diary 路径有）。所以这里先解析成 PG 行 id。

        先按 memory_id 删除旧行再插入：锚点可能被重建（回填/改 prompt），
        保留旧问法会让召回命中过时表述。
        """
        if not questions:
            return
        try:
            from app.http import asgi_app as a
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.database_extension import db
            from internal.service.embeddings_service import EmbeddingsService
            from sqlalchemy import text as sql

            owner = MemoryOwnerKey.parse(owner_key)
            # 把「节点 id 或 PG id」统一解析成 user_memory.id（问法表 FK 要求），
            # 用 owner 谓词同时锁主体：绝不让 A 主体的锚点写到 B 主体的记忆上。
            where, binds = owner.pg_sql_predicate("um")
            pg_id = db.session.execute(
                sql(
                    f"""SELECT um.id::text FROM user_memory um
                        WHERE {where}
                          AND (um.id::text = :mid OR um.embedding_node_id = :mid)
                        LIMIT 1"""
                ),
                {"mid": str(memory_id), **binds},
            ).scalar()
            if not pg_id:
                logger.info("问法向量跳过：解析不到 user_memory 行 memory=%s", memory_id)
                return
            embeddings = a._get_service(EmbeddingsService).embeddings
            vectors = embeddings.embed_documents(questions)
            if not vectors or len(vectors) != len(questions):
                return
            dim = len(vectors[0])
            if dim != 1536:
                logger.info("问法向量维度 %d != 1536，跳过写入", dim)
                return
            db.session.execute(
                sql("DELETE FROM user_memory_question_embedding_1536 WHERE memory_id = :m"),
                {"m": str(pg_id)},
            )
            # 四列主体归属与 user_memory 同构（user / admin / admin+agent），
            # 管理端与 Agent 对话因此也有问法通道（此前只有用户主体能建）。
            owner_cols = owner.pg_kwargs()
            for idx, (q, vec) in enumerate(zip(questions, vectors)):
                db.session.execute(
                    sql(
                        """INSERT INTO user_memory_question_embedding_1536
                           (memory_id, owner_type, owner_account_id,
                            owner_admin_user_id, owner_agent_id,
                            q_index, question, embedding)
                           VALUES (:m, :ot, :oa, :oadm, :oag, :i, :q, CAST(:v AS vector))"""
                    ),
                    {
                        "m": str(pg_id),
                        "ot": owner_cols["owner_type"],
                        "oa": owner_cols["owner_account_id"],
                        "oadm": owner_cols["owner_admin_user_id"],
                        "oag": owner_cols["owner_agent_id"],
                        "i": idx,
                        "q": q,
                        "v": str(list(vec)),
                    },
                )
            db.session.commit()
        except Exception:
            logger.warning("问法向量写入失败（忽略） memory=%s", memory_id, exc_info=True)
            try:
                from internal.extension.database_extension import db as _db

                _db.session.rollback()
            except Exception:
                pass

    # ------------------------------------------------------------------
    @staticmethod
    def _parse(content: str) -> dict:
        raw = str(content or "").strip()
        m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
        if m:
            raw = m.group(1).strip()
        s, e = raw.find("{"), raw.rfind("}")
        if s < 0 or e <= s:
            return {"aliases": [], "memory_point": "", "questions": []}
        try:
            data = json.loads(raw[s : e + 1])
        except Exception:
            return {"aliases": [], "memory_point": "", "questions": []}
        aliases = []
        for item in (data.get("aliases") or [])[:10]:
            token = str(item).strip()[:12]
            if 2 <= len(token) <= 12 and token not in aliases:
                aliases.append(token)
        point = str(data.get("memory_point") or "").strip()[:60]
        questions = []
        for item in (data.get("questions") or [])[:10]:
            q = str(item).strip()[:30]
            if 4 <= len(q) <= 30 and q not in questions:
                questions.append(q)
        return {"aliases": aliases, "memory_point": point, "questions": questions}


__all__ = ["MemoryAnchorService", "PROMPT_KEY"]
