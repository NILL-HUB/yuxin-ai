#!/usr/bin/env python3
"""工具召回离线评测：用 routing_log 历史样本评估「向量缩窄」的召回损失。

背景：admin「工具选择器」的向量召回会在 LLM 语义选择前把候选缩到 top-k
（见 ``internal/service/tool_selector_service.py::_narrow_candidates_by_vector``）。
缩窄天然有漏召回风险——本脚本用真实历史数据量化该风险，供决定 `vector_top_k`
取值与是否开启通道：

    正样本 = ``routing_log.routing_decision -> tool_calls``（该请求**实际调用**的工具，
             由 Agent 思考事件的 tool 字段收集；direct_answer 请求为空，直接跳过）
    评估   = 这些工具在「当前候选池 + 向量缩窄到 top-k」后是否仍留在候选人选中
              （仍留在 → LLM 语义选择还有机会选中它；被缩掉 → 该通道永久失联）

注意（2026-10-15 两次口径修正的教训）：
- 不要用 ``tool_pool_hits`` 当正样本——它是「候选 + 分数」列表（含同分兜底项）；
- 不要回退 ``tool_subset.selected_tools``——那是"选了但没用"的候选（任何请求都会带）。
用它们评测都会得到虚假的召回失败。

用法（容器内或本机，需可连 DB；embedding 走 Redis 缓存、描述不变不重算）：
    python scripts/evaluate_tool_recall.py --limit 200 --top-k 40
    python scripts/evaluate_tool_recall.py --limit 200 --top-k 10 20 40   # 扫多个 k

输出：可评估样本数、各 top-k 的 recall@k、关键词通道对照、漏召回样例（前 10）。
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]

# 过短 query（如"你好"）没有语义选择价值，跳过
_MIN_QUERY_LEN = 4

# 人工标注 golden 集：明确任务 query → 期望工具（名字子串，任一命中即算召回成功）。
# 为什么需要它：历史日志里绝大多数真实调用是**预挂载工具**（不进候选池），且
# skill/MCP 运行时名与候选名口径不同——真实数据不足以评估池内工具的召回率
# （2026-10-15 实测：573 条日志仅 0 条可直接评估）。golden 集提供可靠的小样本口径。
_GOLDEN_SAMPLES: list[dict[str, object]] = [
    {"query": "帮我剪一条短视频，配上字幕和背景音乐", "expect_any": ["video_finish", "video_subtitle", "video_trim", "video_concat"]},
    {"query": "把这段整理好的内容导出成 Word 文档", "expect_any": ["export_document"]},
    {"query": "明天北京会下雨吗，天气怎么样", "expect_any": ["openweathermap_weather", "gaode_weather"]},
    {"query": "搜一下最近的人工智能行业新闻", "expect_any": ["web_search", "newsapi_search"]},
    {"query": "帮我在 GitHub 上找几个开源的语音识别项目", "expect_any": ["github_repo_search", "github_issue_search"]},
    {"query": "帮我创建一个知识库来存产品资料", "expect_any": ["create_knowledge_base"]},
    {"query": "每天早上九点提醒我看行业新闻", "expect_any": ["create_scheduled_task"]},
    {"query": "生成一张赛博朋克风格的城市夜景图", "expect_any": ["text_to_image"]},
    {"query": "帮我下载这个视频链接里的素材", "expect_any": ["media_fetch"]},
    {"query": "分析一下这份数据里各地区的销量趋势", "expect_any": ["execute_code", "csv", "table", "sheet"]},
    {"query": "帮我查一下从北京到上海的高铁怎么走", "expect_any": ["gaode_poi_search", "poi", "map"]},
    {"query": "看看这个仓库最近的提交记录", "expect_any": ["github"]},
]


def _load_runtime_dependencies():
    sys.path.insert(0, str(API_ROOT))
    from app.http.app import app
    from internal.extension.database_extension import db
    from pkg.env_loader import load_project_env

    return load_project_env, app, db


def _narrow_with_top_k(selector, module, query: str, candidates: list, top_k: int) -> list:
    """以指定 top_k 临时覆盖配置后执行向量缩窄（评估不同 k 的召回损失）。"""
    original = module._get_vector_recall_settings
    module._get_vector_recall_settings = lambda: (True, top_k)
    try:
        return selector._narrow_candidates_by_vector(query, candidates)
    finally:
        module._get_vector_recall_settings = original


def _build_collector(db):
    """构造与生产链路一致的候选收集器。

    必须带 ``builtin_tool_service``：手工构造（不走 DI）时若不传，内置工具会被
    静默跳过（ToolCandidateCollector 的 docstring 明确警告过）——2026-10-15 实测
    曾因此让候选池缺了全部 builtin（192 个候选里无 export_document/web_search 等）。
    """
    from app.http.module import injector
    from internal.service.builtin_tool_service import BuiltinToolService
    from internal.service.tool_inventory_service import ToolCandidateCollector

    return ToolCandidateCollector(
        session=db.session,
        builtin_tool_service=injector.get(BuiltinToolService),
    )


def _run_golden(db, args) -> None:
    """人工标注 golden 集评测：明确任务 query → 期望工具是否在向量 top-k 里。"""
    import uuid as uuid_module

    from internal.model import RoutingLog
    from internal.service import tool_selector_service as selector_module
    from internal.service.tool_selector_service import ToolSelectorService

    anchor = (
        db.session.query(RoutingLog)
        .filter(RoutingLog.account_id.isnot(None))
        .order_by(RoutingLog.created_at.desc())
        .limit(1)
        .all()
    )
    if not anchor:
        print("无可用账号样本，无法收集候选池")
        return
    account_id = uuid_module.UUID(str(anchor[0].account_id))
    selector = ToolSelectorService()
    candidates = selector._normalize_candidates(
        _build_collector(db).collect(account_id)
    )
    candidate_names = [str(c.get("tool_name") or "") for c in candidates]
    print("=" * 72)
    print(f"golden 集评测（候选池 {len(candidates)} 个工具，account={anchor[0].account_id}）")

    max_k = max(args.top_k)
    per_k_hits: dict[int, int] = {k: 0 for k in args.top_k}
    evaluated = 0

    for sample in _GOLDEN_SAMPLES:
        query = str(sample.get("query") or "")
        expect_tokens = [
            str(token)
            for token in list(sample.get("expect_any") or [])
            if any(str(token) in name for name in candidate_names)
        ]
        if not expect_tokens:
            print(f"[skip] 期望工具不在候选池: {query}")
            continue
        evaluated += 1
        narrowed = _narrow_with_top_k(selector, selector_module, query, candidates, max_k)
        narrowed_names = [str(c.get("tool_name") or "") for c in narrowed]
        hits = {
            k: any(
                any(token in name for name in narrowed_names[:k]) for token in expect_tokens
            )
            for k in args.top_k
        }
        for k, ok in hits.items():
            per_k_hits[k] += 1 if ok else 0
        flag = "✓" if hits[max_k] else "✗"
        print(f"[{flag}] {query}")
        print(f"      期望: {expect_tokens} | top-10: {'、'.join(narrowed_names[:10])}")

    print("-" * 72)
    print(f"可评估样本: {evaluated}/{len(_GOLDEN_SAMPLES)}")
    for k in args.top_k:
        rate = per_k_hits[k] / evaluated if evaluated else 0.0
        print(f"recall@{k}: {rate:.1%} ({per_k_hits[k]}/{evaluated})")
    print("=" * 72)


def main() -> int:
    parser = argparse.ArgumentParser(description="评估工具向量召回的 recall@k")
    parser.add_argument("--limit", type=int, default=200, help="最多采样多少条 routing_log")
    parser.add_argument(
        "--top-k", type=int, nargs="+", default=[40], help="要评估的缩窄条数（可多个）"
    )
    parser.add_argument(
        "--golden",
        action="store_true",
        help="跑人工标注 golden 集（明确任务 → 期望工具是否在向量 top-k 里）；"
        "不加则扫 routing_log 历史（受预挂载/命名口径限制，多数样本不可评估）",
    )
    args = parser.parse_args()

    load_project_env, app, db = _load_runtime_dependencies()
    load_project_env()

    with app.app_context():
        if args.golden:
            _run_golden(db, args)
            return 0

        from internal.model import RoutingLog
        from internal.service import tool_selector_service as selector_module
        from internal.service.tool_selector_service import ToolSelectorService

        rows = (
            db.session.query(RoutingLog)
            .filter(RoutingLog.user_query.isnot(None))
            .order_by(RoutingLog.created_at.desc())
            .limit(max(args.limit, 1))
            .all()
        )

        selector = ToolSelectorService()
        candidates_by_account: dict[str, list[dict]] = {}
        stats: dict[int, dict[str, int]] = {k: defaultdict(int) for k in args.top_k}
        keyword_stats = defaultdict(int)
        missed_examples: list[str] = []

        evaluated = 0
        skipped_no_candidates = 0
        skipped_no_hits = 0
        skipped_short = 0
        skipped_not_in_pool = 0

        for row in rows:
            query = str(row.user_query or "").strip()
            if len(query) < _MIN_QUERY_LEN:
                skipped_short += 1
                continue
            # 正样本 = 该请求**实际调用**的工具（routing_decision.tool_calls，由 Agent
            # 思考事件里的 tool 字段收集）。不能用 tool_pool_hits（候选+分数列表）或
            # tool_subset.selected_tools（**选了但没用**——direct_answer 请求从不用工具，
            # 却总会带着一份"假如要用"的候选）——用它们都会产生虚假的召回失败
            # （2026-10-15 两次口径修正的教训）。
            routing_decision = (
                row.routing_decision if isinstance(row.routing_decision, dict) else {}
            )
            target_names = {
                str(name) for name in (routing_decision.get("tool_calls") or []) if name
            }
            if not target_names:
                skipped_no_hits += 1
                continue

            account_id = str(row.account_id or "")
            if not account_id:
                continue
            if account_id not in candidates_by_account:
                try:
                    import uuid as uuid_module

                    account_uuid = uuid_module.UUID(account_id)
                    candidates_by_account[account_id] = _build_collector(db).collect(
                        account_uuid
                    )
                except Exception as exc:  # noqa: BLE001 - 评测脚本允许跳过异常样本
                    print(f"[warn] 收集候选失败 account={account_id}: {exc}")
                    candidates_by_account[account_id] = []
            raw_candidates = candidates_by_account[account_id]
            if not raw_candidates:
                skipped_no_candidates += 1
                continue

            candidates = selector._normalize_candidates(raw_candidates)
            candidate_names = {str(c.get("tool_name") or "") for c in candidates}
            # 只评估「实际调用过的工具仍在当前候选池」的样本
            # （池子已变、或属预挂载工具——预挂载不进候选池，无法用缩窄评估）
            evaluable_targets = target_names & candidate_names
            if not evaluable_targets:
                skipped_not_in_pool += 1
                continue
            evaluated += 1

            keyword_hits = selector._fast_keyword_match(
                query.lower(), candidates, max_tools=10_000
            )
            keyword_names = {str(h.get("tool_name") or "") for h in keyword_hits}
            if evaluable_targets & keyword_names:
                keyword_stats["hit"] += 1
            else:
                keyword_stats["miss"] += 1

            # 向量缩窄只跑一次（取最大 k）；各 k 用同一排序的稳定前缀切片
            max_k = max(args.top_k)
            narrowed_full = _narrow_with_top_k(
                selector, selector_module, query, candidates, max_k
            )
            narrowed_names_full = [str(c.get("tool_name") or "") for c in narrowed_full]
            for top_k in args.top_k:
                narrowed_names = set(narrowed_names_full[:top_k])
                if evaluable_targets & narrowed_names:
                    stats[top_k]["hit"] += 1
                else:
                    stats[top_k]["miss"] += 1
                    if len(missed_examples) < 10:
                        missed_examples.append(
                            f"top_k={top_k} query={query[:40]!r} "
                            f"丢失={sorted(evaluable_targets)[:3]}"
                        )

        print("=" * 72)
        print("工具召回离线评测（正样本 = routing_decision.tool_calls 实际调用）")
        print(f"采样日志: {len(rows)} | 可评估样本: {evaluated} | 跳过: query过短={skipped_short} "
              f"无调用标注={skipped_no_hits} 无候选={skipped_no_candidates} "
              f"工具不在候选池={skipped_not_in_pool}")
        if evaluated:
            kw_total = keyword_stats["hit"] + keyword_stats["miss"]
            kw_rate = keyword_stats["hit"] / kw_total if kw_total else 0.0
            print(f"关键词通道命中率（对照）: {kw_rate:.1%} ({keyword_stats['hit']}/{kw_total})")
            for top_k in args.top_k:
                bucket = stats[top_k]
                total = bucket["hit"] + bucket["miss"]
                rate = bucket["hit"] / total if total else 0.0
                print(f"向量缩窄 recall@{top_k}: {rate:.1%} ({bucket['hit']}/{total})")
            if missed_examples:
                print("-" * 72)
                print("漏召回样例（缩窄后不在候选中的实际调用工具）：")
                for line in missed_examples:
                    print(f"  - {line}")
        print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
