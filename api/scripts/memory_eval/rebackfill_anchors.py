"""按最新 prompt 重建指定语料域的检索锚点（别名 + 记忆点 + 问法 + 问法向量）。

覆盖所有 memory_type（**包括 diary**）：diary 自 2026-11-10 起也挂锚点，
回填时必须一起处理，否则「当天说的话」在 prompt 升级后仍是旧锚点。

为什么需要：锚点是**写入时**生成的产物，prompt 升级后历史记忆不会自动更新；
评估语料必须与「新写入」同源，否则测的是旧锚点。真实用户升级后由
admin/运维按需重跑本脚本（幂等：按 memory_id 覆盖 metadata 与问法向量）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/rebackfill_anchors.py \
        --domain realpath2.local --workers 4
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.http.app import app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="realpath2.local")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument(
        "--owner-type",
        choices=("user", "admin", "all"),
        default="user",
        help="回填哪类主体：user（按域名）/ admin（管理端与 Agent 记忆）/ all",
    )
    args = ap.parse_args()

    with app.app_context():
        from internal.extension.database_extension import db
        from internal.service.prompt_sync_service import PromptSyncService
        from sqlalchemy import text

        synced = PromptSyncService().sync_yaml_to_db()
        print("prompt_sync:", synced, flush=True)

        items: list[tuple[str, str, str]] = []
        if args.owner_type in ("user", "all"):
            rows = db.session.execute(
                text(
                    """SELECT um.id::text, um.owner_account_id::text, um.content
                       FROM user_memory um JOIN account a ON a.id = um.owner_account_id
                       WHERE a.email LIKE :p AND um.status='active'
                       ORDER BY um.created_at"""
                ),
                {"p": "%@" + args.domain},
            ).fetchall()
            items.extend((r[0], r[1], str(r[2] or "")) for r in rows)
        if args.owner_type in ("admin", "all"):
            from internal.entity.memory_owner_entity import MemoryOwnerKey

            rows = db.session.execute(
                text(
                    """SELECT um.id::text, um.owner_admin_user_id::text,
                              um.owner_agent_id::text, um.content
                       FROM user_memory um
                       WHERE um.owner_type='admin' AND um.status='active'
                         AND um.owner_admin_user_id IS NOT NULL
                       ORDER BY um.created_at"""
                )
            ).fetchall()
            for mid, admin_id, agent_id, content in rows:
                owner = MemoryOwnerKey.for_admin(admin_id, agent_id=agent_id).to_key()
                items.append((mid, owner, str(content or "")))
        print("memories=%d" % len(items), flush=True)

    def work(item):
        mid, owner, content = item
        with app.app_context():
            from internal.service.memory.memory_anchor_service import MemoryAnchorService

            anchors = MemoryAnchorService().attach(mid, owner, content)
            return {
                "memory_id": mid,
                "aliases": len(anchors.get("aliases") or []),
                "questions": len(anchors.get("questions") or []),
                "point": bool(anchors.get("memory_point")),
            }

    done, empty = [], 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for fut in as_completed([pool.submit(work, it) for it in items]):
            r = fut.result()
            done.append(r)
            if not r["questions"]:
                empty += 1

    q_total = sum(r["questions"] for r in done)
    print(
        "done=%d empty_questions=%d avg_aliases=%.1f avg_questions=%.1f rows=%d"
        % (
            len(done),
            empty,
            sum(r["aliases"] for r in done) / max(len(done), 1),
            q_total / max(len(done), 1),
            q_total,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
