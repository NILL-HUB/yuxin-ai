"""召回缓存新鲜度真实探测（2026-12-19）：缓存开启时删除记忆，后续召回不得返回旧记忆。

流程（需目标测试账号仍存在）：
1. 用 corpus 中一条跨语言任务的真实 query 连续召回两次（预热查询理解/向量/rerank 缓存）；
2. 记录 query 理解/重排缓存键存在且第二次命中快路径；
3. 调用 MemoryGovernor.hard_delete_memory 定向物理删除该条记忆（同时触发主体缓存清理）；
4. 验证该主体召回缓存键被清理，且再次召回不再包含已删目标（无陈旧记忆召回）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")


def _keys_for_owner(redis_client, owner: str) -> list[bytes]:
    prefix = "memory:recall_cache:v1:"
    if redis_client is None:
        return []
    return list(redis_client.scan_iter(match=f"{prefix}*:{owner}:*"))


def main() -> None:
    corpus = json.loads((OUT_DIR / "memopt_corpus.json").read_text(encoding="utf-8"))
    landed = corpus["landed"]
    owner = corpus["owner_key"]
    # 选一条仍处于 active、有跨语言 query 且带唯一 check 的目标事实（允许多次探测）
    active_ids: set[str] = set()
    with app.app_context():
        from internal.extension.database_extension import db
        from sqlalchemy import text as _sql

        active_ids = {
            str(row)
            for row in db.session.execute(
                _sql(
                    "SELECT id FROM user_memory "
                    "WHERE owner_account_id::text = :o AND status = 'active'"
                ),
                {"o": corpus["account_id"]},
            ).scalars()
        }

    fact = next(
        (
            f
            for f in landed
            if "crosslingual" in (f.get("queries") or {})
            and str(f.get("check") or "").strip()
            and str(f.get("node_id") or f.get("memory_id") or "") in active_ids
        ),
        None,
    )
    if fact is None:
        raise SystemExit("no active crosslingual fact in corpus")
    query = str(fact["queries"]["crosslingual"]["q"])
    check = str(fact["check"])
    memory_id = str(fact.get("node_id") or fact.get("memory_id") or "")
    out = {"query": query, "check": check, "memory_id": memory_id}

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.memory_governor import MemoryGovernor
        from internal.service.memory.retriever import MemoryRetriever

        dm = a._get_service(DigestManager)
        redis_client = app.extensions.get("redis")

        def _recall() -> tuple[str, float]:
            t0 = time.perf_counter()
            ctx = MemoryRetriever(digest_manager=dm).retrieve_for_chat(
                query, owner, top_k=20, max_chars=6000
            ) or ""
            return ctx, (time.perf_counter() - t0) * 1000.0

        ctx_cold, ms_cold = _recall()
        ctx_warm, ms_warm = _recall()
        out["before_delete"] = {
            "covered_cold": check in ctx_cold,
            "covered_warm": check in ctx_warm,
            "cold_ms": round(ms_cold, 1),
            "warm_ms": round(ms_warm, 1),
            "owner_cache_keys": len(_keys_for_owner(redis_client, owner)),
        }

        deleted = MemoryGovernor(redis_client=redis_client).hard_delete_memory(memory_id, owner)
        out["deleted"] = bool(deleted)
        out["owner_cache_keys_after_delete"] = len(_keys_for_owner(redis_client, owner))

        ctx_after, ms_after = _recall()
        out["after_delete"] = {
            "covered": check in ctx_after,
            "ms": round(ms_after, 1),
            "target_content_leaked": str(fact.get("text") or "")[:40] in ctx_after,
        }

    (OUT_DIR / "recall_cache_freshness_probe.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
