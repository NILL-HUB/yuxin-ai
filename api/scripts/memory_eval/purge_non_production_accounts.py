"""清理非生产测试账号及其全部关联数据（默认 dry-run，必须显式指定保留账号）。

适用场景：开发/测试环境账号列表被压测与自动化测试账号淹没（实测 147 个账号里
93 个 email 为空），需要一次性清掉。**不是**删记忆（那是
`purge_non_production_memories.py` 的职责），而是删**账号本身**。

安全设计：
- 必须显式传 `--keep-email`（可多次），否则拒绝执行；
- 默认 dry-run：先列出「将保留 / 将删除」的账号与各表待删行数；
- 删除顺序按依赖分层：先二级子表（`work_item_event`、知识库分片向量），
  再直接引用 account 的表（知识库/工作项/定时任务/审计等），最后删 account；
- 同步清孤儿 session/draft 与**孤儿 conversation/message**（created_by 无 FK，
  删账号不会自动清，会留下对话列表里的空壳）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/purge_non_production_accounts.py \
        --keep-email nill.accept@example.com --keep-email xiaobai@novice.local \
        --keep-email realpath_p0@realpath2.local --keep-email admin@example.com
    # 确认清单后加 --apply
"""

from __future__ import annotations

import argparse

from app.http.app import app

# 二级依赖：子表没有 account 列，必须通过父表 id 子查询删（否则父表删除会 FK 失败）
_CHILD_OF_PARENT = (
    ("work_item_event", "work_item_id", "work_item", "owner_account_id"),
    ("knowledge_segment_embedding_1024", "knowledge_base_id", "knowledge_base", "owner_account_id"),
    ("knowledge_segment_embedding_1536", "knowledge_base_id", "knowledge_base", "owner_account_id"),
)

# 直接引用 account 的表（顺序：子 → 父）
_ORDER = (
    ("knowledge_segment", "owner_account_id"),
    ("knowledge_document", "owner_account_id"),
    ("knowledge_base", "owner_account_id"),
    ("work_mandate", "owner_account_id"),
    ("work_item", "owner_account_id"),
    ("schedule_task_run", "account_id"),
    ("schedule_task", "account_id"),
    ("agent_action_review", "account_id"),
    ("agent_undo_entry", "account_id"),
    ("tool_confirmation", "owner_account_id"),
    ("user_goal", "account_id"),
    ("proactive_feed", "owner_account_id"),
    ("account_storage_usage", "account_id"),
    ("account_setting", "account_id"),
    ("user_memory_embedding_1536", "owner_account_id"),
    ("user_memory_embedding_1024", "owner_account_id"),
    ("user_memory", "owner_account_id"),
    ("app", "account_id"),
    ("routing_log", "account_id"),
    ("audit_log", "account_id"),
    ("platform_draft", "owner_account_id"),
    ("platform_session", "owner_account_id"),
    ("video_draft", "owner_account_id"),
    ("external_data_source", "owner_account_id"),
    ("api_tool_provider", "account_id"),
    ("mcp_provider", "account_id"),
    ("cli_provider", "account_id"),
    ("workflow", "account_id"),
    ("user_tool_grant", "account_id"),
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-email", action="append", default=[], help="保留的账号 email（可多次）")
    ap.add_argument("--apply", action="store_true", help="真正执行（默认只看清单）")
    args = ap.parse_args()
    if not args.keep_email:
        raise SystemExit("拒绝执行：必须至少指定一个 --keep-email")

    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        keep = {
            str(r[0])
            for r in db.session.execute(
                text("SELECT id::text FROM account WHERE email = ANY(:e)"),
                {"e": args.keep_email},
            ).fetchall()
        }
        rows = db.session.execute(
            text("SELECT id::text, name, email FROM account ORDER BY created_at")
        ).fetchall()
        drop = [r[0] for r in rows if str(r[0]) not in keep]
        print("accounts=%d keep=%d drop=%d" % (len(rows), len(keep), len(drop)))
        for oid, name, email in rows:
            print("  %-4s %-12s %s" % ("KEEP" if oid in keep else "DROP", name, email))

        total = 0
        for tbl, col in _ORDER:
            try:
                n = db.session.execute(
                    text(f"SELECT count(*) FROM {tbl} WHERE {col}::text = ANY(:ids)"),
                    {"ids": drop},
                ).scalar()
                if n:
                    total += int(n)
                    print("  will delete %-32s %d" % (tbl, n))
            except Exception:
                db.session.rollback()
        print("rows_to_delete≈%d" % total)

        if not args.apply:
            print("\nDRY-RUN：加 --apply 执行（不可逆）")
            return

        deleted = 0
        for child, fk, parent, pcol in _CHILD_OF_PARENT:
            try:
                n = db.session.execute(
                    text(
                        f"DELETE FROM {child} WHERE {fk} IN "
                        f"(SELECT id FROM {parent} WHERE {pcol}::text = ANY(:ids))"
                    ),
                    {"ids": drop},
                ).rowcount
                db.session.commit()
                deleted += n or 0
            except Exception:
                db.session.rollback()
        pending = list(_ORDER)
        for _ in range(3):
            rest = []
            for tbl, col in pending:
                try:
                    n = db.session.execute(
                        text(f"DELETE FROM {tbl} WHERE {col}::text = ANY(:ids)"),
                        {"ids": drop},
                    ).rowcount
                    db.session.commit()
                    deleted += n or 0
                except Exception:
                    db.session.rollback()
                    rest.append((tbl, col))
            if len(rest) == len(pending):
                break
            pending = rest
        if pending:
            print("UNRESOLVED tables: %s" % pending)

        n = db.session.execute(
            text("DELETE FROM account WHERE id::text = ANY(:ids)"), {"ids": drop}
        ).rowcount
        deleted += n or 0
        db.session.commit()
        # 孤儿对话/消息：created_by 无 FK，删账号不会自动清
        m = db.session.execute(
            text(
                "DELETE FROM message WHERE NOT EXISTS "
                "(SELECT 1 FROM account a WHERE a.id = message.created_by)"
            )
        ).rowcount
        c = db.session.execute(
            text(
                "DELETE FROM conversation c WHERE NOT EXISTS "
                "(SELECT 1 FROM account a WHERE a.id = c.created_by)"
            )
        ).rowcount
        db.session.commit()
        print(
            "deleted_rows=%d accounts_deleted=%d orphan_messages=%d orphan_conversations=%d"
            % (deleted, n, m, c)
        )
        print(
            "accounts_left=%s"
            % db.session.execute(text("SELECT count(*) FROM account")).scalar()
        )


if __name__ == "__main__":
    main()
