"""写入并发探针：判定「并发写入慢」是架构串行，还是测试脚本共享 session 的假象。

背景（2026-11-12）：`build_corpus_fast` 用 8 线程走 `_write_full`，实测仅 ~1.8 条/分钟，
用户据此提出「能不能多路模型并发写入 / 用户多了是不是只能排队」。

已定位的可疑点：`EntityExtractor.generate_summary` /
`extract_entities_and_relations` 每次调用前都会
`SystemPromptLibraryService().get_prompt_or_default(...)` **查一次 DB**，
走 Flask-SQLAlchemy 的 scoped session。而压测脚本是「单个 `app.app_context()`
+ 多线程」——**所有线程共享同一个 Session**，SQLAlchemy Session 非线程安全，
会把本可并行的 LLM 调用退化成串行。

三段实验（只调 `generate_summary`，1 次 prompt 查库 + 1 次 LLM，最快出结论）：
- **base**：串行 1 条，得单条耗时；
- **A 共享 context**：`app.app_context()` 内起 N 线程（复刻压测脚本写法）；
- **B 独立 context**：每个线程自己 `app.app_context().push()`（复刻生产请求模型）。

判读：B 相对 base 的加速比 ≈ N → 生产（每请求独立 context）并发有效，
压测脚本是假象，重新按 B 方式造语料即可；
A 明显慢于 B → 证实共享 session 是串行点。

用法（容器内）::

    PYTHONPATH=/app/api nohup python scripts/memory_eval/profile_write_concurrency.py \
        --n 6 > /app/api/tmp/profile_write.log 2>&1 &
"""

from __future__ import annotations

import argparse
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.http.app import app

TEXTS = [
    "我最近第%d次尝试做低油低盐的晚饭，主要用空气炸锅处理鸡胸肉和时蔬，感觉比外卖省心"
    % i
    for i in range(1, 33)
]


def _summary_once(text: str) -> tuple[bool, float]:
    """一次摘要（含 prompt 查库 + LLM），返回 (ok, ms)。"""
    from internal.service.memory.entity_extractor import MemoryEntityExtractor

    t0 = time.perf_counter()
    try:
        out = MemoryEntityExtractor().generate_summary(text)
        return bool(out), (time.perf_counter() - t0) * 1000
    except Exception as exc:
        print("  err=%s" % str(exc)[:100], flush=True)
        return False, (time.perf_counter() - t0) * 1000


def _run_pool(n: int, per_thread_ctx: bool, workers: int = 0) -> tuple[float, int, float, int]:
    """跑 n 条摘要（并发 workers，默认 = n），返回 (wall_s, ok, p50_ms, err)。"""
    t0 = time.perf_counter()
    rows = []
    workers = workers or n

    def worker(i: int):
        if per_thread_ctx:
            with app.app_context():
                return _summary_once(TEXTS[i])
        return _summary_once(TEXTS[i])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(worker, i) for i in range(n)]):
            rows.append(fut.result())
    wall = time.perf_counter() - t0
    oks = [ms for ok, ms in rows if ok]
    return wall, len(oks), (statistics.median(oks) if oks else 0.0), len(rows) - len(oks)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--levels", default="", help="并发曲线，如 1,2,4,8,16（留空则跑 A/B 对比）")
    args = ap.parse_args()
    n = max(2, args.n)
    levels = [int(x) for x in args.levels.split(",") if x.strip()]

    # base：串行单条（放在 app context 内，和真实调用一致）
    with app.app_context():
        base_wall, base_ok, base_p50, _ = _run_pool(1, False)
    print("base     n=1  wall=%.1fs ok=%d p50=%.0fms" % (base_wall, base_ok, base_p50), flush=True)
    single = base_p50 or base_wall * 1000

    print("%-9s %-6s %-9s %-5s %-9s %-6s %-8s" % ("mode", "n", "wall_s", "ok", "p50_ms", "err", "speedup"), flush=True)

    # 并发曲线：固定抽样数 = max(levels)，每档都能算相对单条串行的实际并发度
    if levels:
        span = max(levels)
        for workers in levels:
            wall, ok, p50, err = _run_pool(span, True, workers)
            ideal = single * span / 1000.0
            eff = ideal / wall if wall else 0.0
            print(
                "%-9s %-6d %-9.1f %-5d %-9.0f %-6d %-8.2f"
                % ("own_ctx", workers, wall, ok, p50, err, eff),
                flush=True,
            )
        print(
            "\n判读：eff=实际并发度（相对单条串行）。它随 workers 上升并在某点饱和 → 上游限流；"
            "一直 ≈1 → 真串行点。",
            flush=True,
        )
        return

    for mode, per_ctx in (("share_ctx", False), ("own_ctx", True)):
        wall, ok, p50, err = _run_pool(n, per_ctx)
        speedup = (single * n / 1000.0) / wall if wall else 0.0
        print(
            "%-9s %-6d %-9.1f %-5d %-9.0f %-6d %-8.2f"
            % (mode, n, wall, ok, p50, err, speedup),
            flush=True,
        )

    print(
        "\n判读：speedup≈%.1f 表示完全并行；≈1 表示串行点。\n"
        "若 own_ctx 明显快于 share_ctx，则压测脚本的共享 session 是假象，生产（每请求独立 context）不受影响。"
        % float(n),
        flush=True,
    )


if __name__ == "__main__":
    main()
