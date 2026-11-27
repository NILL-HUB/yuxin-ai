"""从数据库现有记忆重建 qa_eval 语料文件。

为什么需要
----------
`scale_corpus_v2.json` 里的 `account_id` 指向历史测试账号；数据清理后这些账号
不存在，`qa_eval` 按 owner 召回必然为空（2026-11-28 实测 negation retrieval=0，
不是记忆功能故障）。本脚本按 email 读取当前 active 记忆，输出同结构 corpus，
供 `qa_eval.py --corpus <file>` 使用。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/build_corpus_from_db.py \
        --email realpath_p0@scale500.local \
        --out /app/api/tmp/memory_eval/scale_corpus_realpath500.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True, help="语料所在账号邮箱")
    ap.add_argument("--out", default="", help="输出路径，默认 scale_corpus_<local>.json")
    ap.add_argument(
        "--exclude-source",
        default="topic_aggregate",
        help="排除该 metadata.source 的条目（默认排除聚合摘要，避免混入评测基线）",
    )
    args = ap.parse_args()

    with app.app_context():
        from sqlalchemy import text

        from internal.extension.database_extension import db

        account = db.session.execute(
            text("select id::text from account where email=:e"), {"e": args.email}
        ).scalar()
        if not account:
            raise SystemExit(f"账号不存在：{args.email}")

        rows = db.session.execute(
            text(
                """
                select id::text, content, metadata, created_at
                from user_memory
                where owner_account_id=:a and status='active'
                  and coalesce(metadata->>'source','') <> :ex
                order by created_at
                """
            ),
            {"a": account, "ex": args.exclude_source},
        ).all()

        landed = []
        for memory_id, content, metadata, created_at in rows:
            meta = metadata or {}
            landed.append(
                {
                    "memory_id": memory_id,
                    "type": str(meta.get("memory_type") or "episode"),
                    "content": str(content or ""),
                    "created_at": created_at.isoformat() if created_at else "",
                }
            )

        corpus = {
            "domain": args.email,
            "personas": [{"account_id": account, "landed": landed}],
        }
        out = (
            Path(args.out)
            if args.out
            else OUT_DIR / ("scale_corpus_%s.json" % args.email.split("@")[0])
        )
        out.write_text(
            json.dumps(corpus, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"written {out}  entries={len(landed)}  account={account}")


if __name__ == "__main__":
    main()
