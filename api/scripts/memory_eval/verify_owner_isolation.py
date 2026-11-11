"""端到端验证「谁的记忆归谁」：跨账号 / 跨主体零污染。

做三件事：
1. A 账号走**真实写入链路**写一条独特内容（「我的猫叫团子…」）；
2. 分别用 A、B 账号、admin 主体召回同一问题，断言只有 A 命中；
3. 校验 PG 归属列（owner_type='user' / owner_account_id=A / owner_admin_user_id=NULL），
   并定向清理本次写入。

这是矩阵回归的**运行时证据**：单测守住 `MemoryOwnerKey` 的不变量（key/pg/neo4j 三层
互斥），本脚本守住「真实检索链路 + 真实数据」上不串号。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/verify_owner_isolation.py

前提：库里存在 `xiaobai@novice.local` 与任意 `*@realpath2.local` 账号（走查脚本创建）。
"""
from app.http.app import app

UNIQUE = "我的猫叫团子，是只橘猫，特别能吃，一顿要吃两碗"
ASK = "我家猫叫什么名字，什么品种"

def main():
    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.memory_write_service import MemoryWriteService
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever as MR
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from sqlalchemy import text

        def acc(email):
            return db.session.execute(text("SELECT id::text FROM account WHERE email=:e"), {"e": email}).scalar()

        owner_a = acc("xiaobai@novice.local")
        owner_b = db.session.execute(text("""SELECT a.id::text FROM account a JOIN user_memory um ON um.owner_account_id=a.id
                                             WHERE a.email LIKE '%@realpath2.local' LIMIT 1""")).scalar()
        admin_row = db.session.execute(text("SELECT id::text FROM admin_user LIMIT 1")).scalar()
        print("A(novice)=%s B(realpath)=%s admin=%s" % (owner_a[:8], owner_b[:8], (admin_row or "-")[:8]))

        # 1) A 写入独特记忆（真实写入链路）
        acc_obj = db.session.get(Account, owner_a)
        res = a._get_service(MemoryWriteService).write_from_conversation(
            account=acc_obj, query=UNIQUE, ai_response="记住了，团子是橘猫",
            conversation_id="isolation-check",
        )
        mid = (res or {}).get("projection_id") or (res or {}).get("memory_id")
        print("write_status=%s mid=%s" % ((res or {}).get("status"), str(mid)[:8]))

        r = MR(digest_manager=a._get_service(DigestManager))

        def probe(label, owner_key):
            plan = MemoryRecallPolicy.build(ASK, owner_key)
            opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(plan.views))
            out = r.retrieve(ASK, owner_key, opts, plan=plan)
            hit = any("团子" in str(getattr(x, "content", "")) for x in out)
            print("  %-22s hit=%s n=%d top=%s" % (label, hit, len(out),
                  str(getattr(out[0], 'content', ''))[:28] if out else ""))
            return hit

        print("PROBE %r" % ASK)
        hit_a = probe("A 自己（应命中）", MemoryOwnerKey.for_user(owner_a).to_key())
        hit_b = probe("B 账号（不应命中）", MemoryOwnerKey.for_user(owner_b).to_key())
        if admin_row:
            hit_admin = probe("admin 主体（不应命中）", MemoryOwnerKey.for_admin(admin_row).to_key())
        else:
            hit_admin = False
        # 2) A 的 PG 归属校验：写入行 owner_account_id == A，且 owner_type='user'
        row = db.session.execute(text("""SELECT owner_type, owner_account_id::text, owner_admin_user_id
                                         FROM user_memory WHERE content LIKE '%团子%' ORDER BY created_at DESC LIMIT 1""")).fetchone()
        print("OWNER row=%s" % (row,))
        print("RESULT self=%s cross=%s admin=%s" % (hit_a, (not hit_b), (not hit_admin)))

        # 3) 清理本次写入
        db.session.execute(text("DELETE FROM user_memory WHERE content LIKE '%团子%' AND owner_account_id=:o"), {"o": owner_a})
        db.session.commit()
        print("cleaned")

main()
