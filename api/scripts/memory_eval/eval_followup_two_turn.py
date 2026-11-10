"""追问的两轮真实链路评估：第一轮跑真实召回，把结果当「助手上一轮回答」。

为什么需要这个口径（2026-11-10）：`eval_realpath_v2` 的 followup 只给了
**用户上一轮提问**，没有助手回复——这比真实生产**更严格**（生产里
`_recent_dialogue` 会带助手回复，实体常落在那里）。本脚本用系统自身的真实行为
补上第二轮上下文：

  第一轮：用「上一轮提问」检索 → 取 top-N 内容拼成「助手：…」
  第二轮：history = [用户：上一轮提问, 助手：…] → 消解 → 检索「追问」

第一轮的召回结果可能不包含 target（那正是「B 处断链」的形态），所以这个口径
既不完美也不作弊：它测的是「多轮链路在系统自身噪声下能否把追问接上」。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/eval_followup_two_turn.py \
        --queries-in /app/api/tmp/memory_eval/queries_realpath2.json --workers 3
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries-in", required=True)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--top-k", type=int, default=12)
    ap.add_argument("--first-turn-items", type=int, default=3)
    ap.add_argument("--out", default=str(OUT_DIR / "eval_followup_two_turn.json"))
    ap.add_argument("--details-out", default=str(OUT_DIR / "details_followup_two_turn.json"))
    args = ap.parse_args()

    frozen = json.loads(Path(args.queries_in).read_text(encoding="utf-8"))
    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """SELECT um.id::text, um.owner_account_id::text,
                          um.embedding_node_id::text, um.memory_type
                   FROM user_memory um WHERE um.status='active'"""
            )
        ).fetchall()
    meta = {r[0]: {"owner": r[1], "node_id": r[2], "type": r[3]} for r in rows}
    items = [
        {
            "memory_id": x["memory_id"],
            "node_id": meta.get(x["memory_id"], {}).get("node_id", ""),
            "owner": x.get("owner") or meta.get(x["memory_id"], {}).get("owner", ""),
            "query": x["query"],
            "history": x.get("history") or [],
            "kind": x.get("kind", ""),
        }
        for x in frozen
        if x.get("kind") == "followup" and meta.get(x["memory_id"])
    ]
    print("followup_queries=%d" % len(items), flush=True)

    def work(it):
        with app.app_context():
            from app.http import asgi_app as a
            from internal.model.memory_models import RetrievalOptions
            from internal.service.memory.digest_manager import DigestManager
            from internal.service.memory.recall_policy import MemoryRecallPolicy
            from internal.service.memory.retriever import MemoryRetriever

            target = it["memory_id"]
            node_id = it["node_id"]
            owner = it["owner"]
            q = it["query"]
            prev = (it["history"] or [""])[0]
            r = MemoryRetriever(digest_manager=a._get_service(DigestManager))
            opts = RetrievalOptions(top_k=args.top_k, prefer_deep=True)

            # 第一轮：真实召回，结果即「助手上一轮回答」
            p1 = MemoryRecallPolicy.build(prev, owner)
            opts1 = opts.model_copy(update={"view_names": list(p1.views)})
            r1 = r.retrieve(prev, owner, opts1, plan=p1)
            answer = "；".join(
                str(getattr(x, "content", "") or "")[:80]
                for x in r1[: args.first_turn_items]
            )
            history = ["用户：" + prev] + (["助手：" + answer] if answer else [])

            # 第二轮：带助手回复做消解 + 检索
            p2 = MemoryRecallPolicy.build(q, owner)
            opts2 = opts.model_copy(update={"view_names": list(p2.views)})
            coref = r._coref_queries(q, history)
            r2 = r.retrieve(q, owner, opts2, plan=p2, extra_queries=coref)
            ids = [str(x.memory_id) for x in r2]
            hit = target in ids or (bool(node_id) and node_id in ids)
            return {
                "memory_id": target,
                "query": q,
                "prev": prev,
                "assistant_turn": answer[:200],
                "coref": coref,
                "hit": hit,
                "n": len(ids),
                "first_turn_had_target": target in [
                    str(x.memory_id) for x in r1
                ] or (bool(node_id) and node_id in [str(x.memory_id) for x in r1]),
            }

    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for fut in as_completed([pool.submit(work, it) for it in items]):
            results.append(fut.result())

    hit = sum(1 for x in results if x["hit"])
    summary = {
        "followup_n": len(results),
        "hit_rate": round(hit / max(len(results), 1) * 100, 1),
        "first_turn_carried_target": sum(1 for x in results if x["first_turn_had_target"]),
        "with_assistant_reply": sum(1 for x in results if x["assistant_turn"]),
        "coref_changed": sum(
            1 for x in results if x["coref"] and x["coref"][0] != x["query"]
        ),
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.details_out).write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    for x in results:
        if not x["hit"]:
            print(
                "[MISS] %s\n  prev=%s\n  coref=%s\n  assistant=%s"
                % (x["query"], x["prev"], x["coref"], x["assistant_turn"][:90]),
                flush=True,
            )


if __name__ == "__main__":
    main()
