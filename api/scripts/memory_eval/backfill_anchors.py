"""回填记忆锚点（重新生成 aliases / memory_point / questions + 问法向量）。

用途：改了 `memory_anchor` prompt（如 2026-11-12 新增「取值直问」类意图）后，
把已有记忆的锚点按新 prompt 重建。锚点只影响召回增强，不改 content/向量。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/backfill_anchors.py \
        --email niah@niah500.local --workers 16
    # 全部账号：--email ""（谨慎；按规模耗时）
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.http.app import app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", default="", help="只回填该账号；空 = 全部账号")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--limit", type=int, default=0, help="最多处理 N 条（0=不限）")
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.service.memory.memory_anchor_service import MemoryAnchorService
        from sqlalchemy import text

        where = "m.status='active'"
        binds: dict = {}
        if args.email:
            where += " AND a.email = :e"
            binds["e"] = args.email
        sql = (
            "SELECT m.id::text, m.owner_account_id::text, m.content, m.owner_type, "
            "coalesce(m.owner_admin_user_id::text,''), coalesce(m.owner_agent_id::text,'') "
            "FROM user_memory m JOIN account a ON a.id = m.owner_account_id "
            f"WHERE {where} ORDER BY m.created_at"
        )
        rows = db.session.execute(text(sql), binds).fetchall()
        if args.limit:
            rows = rows[: args.limit]
        print("targets=%d email=%s" % (len(rows), args.email or "<all>"), flush=True)
        db.session.remove()

        def one(row):
            mid, acc_id, content, owner_type, admin_id, agent_id = row
            with app.app_context():
                try:
                    # 主体键必须与写入时一致（user / admin / admin+agent）
                    if str(owner_type or "user") == "admin":
                        owner = (
                            MemoryOwnerKey.for_admin(admin_id, agent_id=agent_id or None)
                            if agent_id
                            else MemoryOwnerKey.for_admin(admin_id)
                        )
                    else:
                        owner = MemoryOwnerKey.for_user(acc_id)
                    service = MemoryAnchorService()
                    anchors = service.extract(str(content or ""))
                    service.attach_precomputed(mid, owner.to_key(), anchors)
                    return len(anchors.get("questions") or [])
                except Exception as exc:
                    return "error:%s" % str(exc)[:70]

        import time as _time

        t0 = _time.perf_counter()
        done = 0
        errs = 0
        q_total = 0
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(one, r) for r in rows]):
                r = fut.result()
                done += 1
                if isinstance(r, int):
                    q_total += r
                else:
                    errs += 1
                if done % 100 == 0:
                    print("  progress %d/%d" % (done, len(rows)), flush=True)
        wall = _time.perf_counter() - t0
        print(
            "backfilled=%d errors=%d questions=%d wall=%.0fs throughput=%.1f/min"
            % (done - errs, errs, q_total, wall, (done / wall * 60) if wall else 0),
            flush=True,
        )


if __name__ == "__main__":
    main()
