"""完整写入路径的阶段剖析（并发下逐阶段计时）。

回答（2026-11-12）：60 条真实写入实测 9.6 条/分钟，但 16 并发按单次摘要曲线
理论应到 25–29 条/分钟 → 完整 `_write_full` 路径里还有隐藏串行点/重成本阶段。

本脚本对 `_write_full` 的五个阶段分别计时（per-thread 记录，避免多线程串值）：
- summary：摘要 LLM
- embed：内容向量（SiliconFlow）
- entities：实体/关系抽取 LLM
- ledger：图节点 + 投影 + 关系写入（Neo4j + PG）
- anchor：锚点（别名/记忆点/问法 LLM + 问法批量向量）

输出每阶段均值/max 与「并发墙钟 / 各阶段串行总时长」比值，判断：
- 各阶段均值之和 ≈ 单条串行成本 → 直接找最贵阶段优化；
- 并发墙钟 ≈ 最贵阶段 × 条数 + ... → 该阶段是串行点（有全局锁/单连接）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/profile_write_stages.py --n 16
"""

from __future__ import annotations

import argparse
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.http.app import app

_stage_records: list[tuple[str, float]] = []
_stage_lock = threading.Lock()


def _mark(name: str, ms: float) -> None:
    with _stage_lock:
        _stage_records.append((name, round(ms, 1)))


def _collect() -> dict[str, float]:
    """把全局记录按阶段聚合成均值（每线程每阶段调用一次）。"""
    from collections import defaultdict

    buckets: dict[str, list[float]] = defaultdict(list)
    for name, ms in _stage_records:
        buckets[name].append(ms)
    return {k: sum(v) / len(v) for k, v in buckets.items() if v}, {
        k: max(v) for k, v in buckets.items() if v
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=16)
    ap.add_argument("--domain", default="profile_writes.local")
    args = ap.parse_args()

    with app.app_context():
        import uuid as _uuid

        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.model.memory_models import EventSource, MemoryEvent
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        email = f"prof@{args.domain}"
        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
        ).scalar()
        if not acc_id:
            acc = Account(
                id=_uuid.uuid4(), name="阶段剖析", username="prof", email=email, status="active"
            )
            db.session.add(acc)
            db.session.commit()
            acc_id = str(acc.id)
        owner_key = MemoryOwnerKey.for_user(acc_id)

        svc = a._get_service(MemoryWriteService)
        orig = {
            "summary": svc.entity_extractor.generate_summary,
            "entities": svc.entity_extractor.extract_entities_and_relations,
            "embed": svc._embed_text,
            "ledger": svc.ledger_writer.write_full_path,
            "anchor": svc._attach_anchors,
        }

        def wrap(fn, name):
            def inner(*args, **kwargs):
                s = time.perf_counter()
                try:
                    return fn(*args, **kwargs)
                finally:
                    _mark(name, (time.perf_counter() - s) * 1000)

            return inner

        svc.entity_extractor.generate_summary = wrap(orig["summary"], "summary")
        svc.entity_extractor.extract_entities_and_relations = wrap(orig["entities"], "entities")
        svc._embed_text = wrap(orig["embed"], "embed")
        svc.ledger_writer.write_full_path = wrap(orig["ledger"], "ledger")
        svc._attach_anchors = wrap(orig["anchor"], "attach_write")

        # 锚点**生成**（LLM）已被 `_parallel_extract` 移到子线程，按类挂载点计时
        import internal.service.memory.memory_anchor_service as _anchor_mod

        _orig_anchor_extract = _anchor_mod.MemoryAnchorService.extract

        def _timed_anchor_extract(self, text):
            s0 = time.perf_counter()
            try:
                return _orig_anchor_extract(self, text)
            finally:
                _mark("anchor", (time.perf_counter() - s0) * 1000)

        _anchor_mod.MemoryAnchorService.extract = _timed_anchor_extract

        db.session.remove()

        sentences = [
            "我最近第%d次尝试做低油低盐的晚饭，主要用空气炸锅处理鸡胸肉和时蔬" % i
            for i in range(1, args.n + 1)
        ]

        def one(sentence: str) -> dict:
            with app.app_context():
                local_svc = a._get_service(MemoryWriteService)
                t0 = time.perf_counter()
                try:
                    event = MemoryEvent(
                        user_id=acc_id,
                        session_id="profile-stages",
                        content=sentence,
                        source=EventSource.USER_MESSAGE,
                        metadata={"source": "profile", "query": sentence},
                    )
                    local_svc._write_full(
                        event,
                        None,
                        owner_key=owner_key,
                        salience_score=0.6,
                        salience_source="profile",
                    )
                    ok = True
                except Exception as exc:
                    print("  err=%s" % str(exc)[:120], flush=True)
                    ok = False
                return {
                    "total_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "ok": ok,
                }

        t0 = time.perf_counter()
        rows = []
        with ThreadPoolExecutor(max_workers=args.n) as pool:
            for fut in as_completed([pool.submit(one, s) for s in sentences]):
                rows.append(fut.result())
        wall = time.perf_counter() - t0

        print("n=%d wall=%.1fs ok=%d" % (args.n, wall, len([r for r in rows if r["ok"]])), flush=True)
        print("%-12s %-10s %-10s %-10s" % ("stage", "avg_ms", "max_ms", "share"), flush=True)
        avgs, maxes = _collect()
        avg_total = statistics.mean([r["total_ms"] for r in rows if r["ok"]]) or 1
        for k in ("summary", "entities", "anchor", "embed", "attach_write", "ledger"):
            if k not in avgs:
                continue
            # share = 该阶段均值 / 单条总时长（>100% 说明多路并行重叠）
            print(
                "%-12s %-10.0f %-10.0f %-10.1f%%"
                % (k, avgs[k], maxes[k], avgs[k] / avg_total * 100),
                flush=True,
            )
        avg_total = statistics.mean([r["total_ms"] for r in rows if r["ok"]]) or 1
        print(
            "\n单条总计 avg=%.0fms；理论 16 并发吞吐=%.1f/min；实测=%.1f/min"
            % (avg_total, 16 * 60000 / avg_total if avg_total else 0, args.n / wall * 60),
            flush=True,
        )
        print(
            "判读：某阶段 share 高且 avg≈单条总时 → 该阶段独占；"
            "实测吞吐显著低于理论 → 存在并发争用（看该阶段 max_ms 远大于 avg_ms）。",
            flush=True,
        )


if __name__ == "__main__":
    main()
