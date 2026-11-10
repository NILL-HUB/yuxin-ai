"""实测：一条全新的真实对话写入，是否带上「别名 + 记忆点 + 问法 + 问法向量」。

为什么必须实测（2026-11-10）：锚点是写入侧产物，评估语料是**回填**出来的——
回填走的是同一个 `MemoryAnchorService.attach`，但它绕过了 `MemoryWriteService`
的接线。只有真的走一次 `write_from_conversation`，才能证明「新记忆自动带锚点」。

跑完会**定向删除**本次写入的记忆（不整库清空），保证评估语料仍是 38 条。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/verify_write_path_anchors.py
"""

from __future__ import annotations

import json

from app.http.app import app

# 与语料完全无关的一句话：避免和已有 38 条记忆撞语义
QUERY = "我最近每周六下午去城西的工作室学陶艺，拉坯老是塌，但特别解压"
ANSWER = "学陶艺拉坯容易塌是新手常见问题，多练找重心就好了。"
# 用户以后可能怎么问（换说法、不带「陶艺」二字）
PROBES = ["捏泥巴还顺利吗", "周末那个手工课怎么样了", "城西那家工作室好玩吗"]


def main() -> None:
    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        row = db.session.execute(
            text(
                """SELECT a.id FROM account a JOIN user_memory um ON um.owner_account_id=a.id
                   WHERE a.email LIKE '%@realpath2.local' LIMIT 1"""
            )
        ).scalar()
        account = db.session.get(Account, row)
        print("account=%s" % account.email, flush=True)

        before = db.session.execute(
            text("SELECT count(*) FROM user_memory WHERE owner_account_id=:o"),
            {"o": account.id},
        ).scalar()

        # 生产用 DI 装配（6 个依赖），不能用无参构造
        result = a._get_service(MemoryWriteService).write_from_conversation(
            account=account,
            query=QUERY,
            ai_response=ANSWER,
            conversation_id="verify-write-anchors",
        )
        print("write_result=%s" % json.dumps(result, ensure_ascii=False, default=str)[:400], flush=True)

        after_rows = db.session.execute(
            text(
                """SELECT um.id::text, um.embedding_node_id::text, um.memory_type,
                          um.content, um.metadata,
                          (SELECT count(*) FROM user_memory_question_embedding_1536 q
                            WHERE q.memory_id = um.id) AS qvec
                   FROM user_memory um
                   WHERE um.owner_account_id=:o AND um.status='active'
                     AND um.created_at > now() - interval '5 minutes'
                   ORDER BY um.created_at DESC"""
            ),
            {"o": account.id},
        ).fetchall()
        print("new_rows=%d (before=%s)" % (len(after_rows), before), flush=True)

        for r in after_rows:
            meta = r[4] if isinstance(r[4], dict) else {}
            print(
                "\n[%s] type=%s qvec=%s\n  content=%s\n  aliases=%s\n  point=%s\n  questions=%s"
                % (
                    r[0][:8], r[2], r[5], str(r[3])[:70],
                    (meta.get("aliases") or [])[:6],
                    str(meta.get("memory_point") or "")[:30],
                    (meta.get("questions") or [])[:4],
                ),
                flush=True,
            )

        # 召回验证：用「换了说法」的问法，看新记忆能否被找回
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever
        from app.http import asgi_app as a

        retriever = MemoryRetriever(digest_manager=a._get_service(DigestManager))
        target_ids = {r[0] for r in after_rows} | {r[1] for r in after_rows if r[1]}
        for probe in PROBES:
            plan = MemoryRecallPolicy.build(probe, str(account.id))
            opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(plan.views))
            res = retriever.retrieve(probe, str(account.id), opts, plan=plan)
            ids = {str(x.memory_id) for x in res}
            hit = bool(target_ids & ids)
            print("probe=%r hit=%s n=%d" % (probe, hit, len(res)), flush=True)

        # 定向删除本次写入的记忆（不整库清空）
        for r in after_rows:
            node_id = r[1] or r[0]
            try:
                from internal.service.memory.memory_governor import MemoryGovernor

                MemoryGovernor().hard_delete_memory(node_id, str(account.id))
                print("deleted %s" % node_id[:8], flush=True)
            except Exception:
                db.session.execute(
                    text("DELETE FROM user_memory WHERE id::text=:i OR embedding_node_id=:i"),
                    {"i": node_id},
                )
                db.session.commit()
                print("deleted(pg only) %s" % node_id[:8], flush=True)

        left = db.session.execute(
            text("SELECT count(*) FROM user_memory WHERE owner_account_id=:o AND status='active'"),
            {"o": account.id},
        ).scalar()
        print("\nfinal_active=%s (restored)" % left, flush=True)


if __name__ == "__main__":
    main()
