#!/usr/bin/env python3
"""主页指代路由离线评估（合成语料；不依赖 DB / 模型）。

目的：给「上次那个视频怎么样了」这类路由一个**可复核的检索基线**。
本脚本只评估阶段 1（指代检测 + 词面检索）与阶段 3 的决策矩阵；
LLM 精判的质量需要真实模型 + 真实会话，另做在线评估。

指标：
- 明确用例：top1 / top3 命中率（目标会话是否被检索到前 1 / 前 3），以及高置信 resume 率；
- 歧义用例：无精判时是否转为 clarify（不静默跳错）；
- 无关用例：无指代时是否直接 new（零额外延迟路径）。

用法（任意环境，无需服务）：
  python scripts/home_route_eval.py
  python scripts/home_route_eval.py --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from internal.service.home_session_router import (
    build_candidates,
    decide_route,
    has_reference_marker,
)

SESSIONS = [
    {
        "conversation_id": "c-video",
        "title": "秋日穿搭视频",
        "summary": "导出视频《秋日穿搭》，进度 68%，预计 2 分钟",
        "recent_text": "视频导出 成片 秋日穿搭",
        "updated_at": 100,
    },
    {
        "conversation_id": "c-script",
        "title": "视频脚本 · 秋日穿搭",
        "summary": "已给三版脚本，用户选了更短的版本",
        "recent_text": "脚本 分镜 口播",
        "updated_at": 90,
    },
    {
        "conversation_id": "c-expense",
        "title": "核报销单",
        "summary": "打车 ¥380 超标准，等待确认按 ¥200 修改",
        "recent_text": "报销 打车 发票 标准",
        "updated_at": 95,
    },
    {
        "conversation_id": "c-weekly",
        "title": "周报改成老板爱看的版本",
        "summary": "给出两版周报，用户选了更短的一版",
        "recent_text": "周报 汇报 老板",
        "updated_at": 80,
    },
    {
        "conversation_id": "c-contract",
        "title": "合同总结",
        "summary": "合同三处风险：付款紧、违约金高、无验收标准",
        "recent_text": "合同 风险 验收",
        "updated_at": 85,
    },
    {
        "conversation_id": "c-resume",
        "title": "简历优化",
        "summary": "简历改了两版，补充了量化成果",
        "recent_text": "简历 面试 成果",
        "updated_at": 70,
    },
    {
        "conversation_id": "c-trip",
        "title": "成都三日游计划",
        "summary": "行程、酒店与预算已排好",
        "recent_text": "旅行 成都 酒店 预算",
        "updated_at": 60,
    },
    {
        "conversation_id": "c-paper",
        "title": "论文提纲",
        "summary": "第三章结构需要重写",
        "recent_text": "论文 提纲 第三章",
        "updated_at": 55,
    },
    {
        "conversation_id": "c-tax",
        "title": "个税汇算",
        "summary": "专项附加扣除已补充",
        "recent_text": "个税 汇算 扣除",
        "updated_at": 50,
    },
    {
        "conversation_id": "c-gift",
        "title": "给妈妈的生日礼物",
        "summary": "候选三件，价格 300-800",
        "recent_text": "礼物 生日 妈妈",
        "updated_at": 45,
    },
    {
        "conversation_id": "c-course",
        "title": "英语口语课程对比",
        "summary": "对比了三家机构的价格与课时",
        "recent_text": "英语 口语 课程 价格",
        "updated_at": 40,
    },
    {
        "conversation_id": "c-decor",
        "title": "客厅改造方案",
        "summary": "两套软装方案与预算",
        "recent_text": "客厅 装修 软装 预算",
        "updated_at": 35,
    },
]

# 明确用例：(目标会话, 查询)；标题或强特征足以唯一命中。
CLEAR_CASES = [
    ("c-video", "上次那个秋日穿搭视频怎么样了"),
    ("c-video", "秋日穿搭视频导出完了吗"),
    ("c-video", "继续秋日穿搭视频的导出"),
    ("c-script", "之前那个秋日穿搭视频脚本呢"),
    ("c-script", "上次说的视频脚本选了哪版"),
    ("c-expense", "上次那个报销单核到哪了"),
    ("c-expense", "报销单打车超标准那个事怎么样了"),
    ("c-weekly", "上次周报改成老板爱看的版本了吗"),
    ("c-weekly", "之前那个周报的更新呢"),
    ("c-contract", "上次那个合同总结的结论"),
    ("c-contract", "之前合同的三处风险是什么"),
    ("c-resume", "上次简历优化改到哪了"),
    ("c-resume", "之前那个简历面试的事"),
    ("c-trip", "上次成都三日游的计划"),
    ("c-trip", "之前那个成都旅行的预算"),
    ("c-paper", "上次论文提纲的第三章"),
    ("c-paper", "之前论文结构要重写那个"),
    ("c-tax", "上次个税汇算的扣除"),
    ("c-tax", "之前个税汇算弄完了吗"),
    ("c-gift", "上次给妈妈挑的生日礼物"),
    ("c-gift", "之前那个生日礼物候选"),
    ("c-course", "上次英语口语课程的对比"),
    ("c-course", "之前口语课价格那个"),
    ("c-decor", "上次客厅改造的方案"),
    ("c-decor", "之前客厅软装的预算"),
]

# 歧义用例：目标不唯一，期望 clarify（无精判时不能静默跳）。
AMBIGUOUS_CASES = [
    ("上次那个视频怎么样了", {"c-video", "c-script"}),
    ("之前那个合同的事", {"c-contract"}),
    ("上次那个预算呢", {"c-trip", "c-decor"}),
    ("之前那个课程价格", {"c-course"}),
    ("上次那个改版本的事", {"c-weekly", "c-resume"}),
    ("之前那个方案", {"c-decor", "c-trip"}),
]

# 无关用例：新话题，期望直接 new（不查库、不调模型）。
UNRELATED_CASES = [
    "帮我写三条小红书文案",
    "把这份 PDF 总结成三条要点",
    "明天天气怎么样",
    "帮我定一个周一早上九点的提醒",
    "把这张表格转成 CSV",
    "给我解释一下什么是向量数据库",
]


def _top_ids(candidates: list[dict], limit: int) -> list[str]:
    return [str(item.get("conversation_id")) for item in candidates[:limit]]


def run() -> dict:
    clear_total = len(CLEAR_CASES)
    top1_hits = 0
    top3_hits = 0
    resume_ok = 0
    clear_misses: list[dict] = []

    for target, query in CLEAR_CASES:
        candidates = build_candidates(query, SESSIONS, limit=3)
        ids = _top_ids(candidates, 3)
        if ids and ids[0] == target:
            top1_hits += 1
        if target in ids:
            top3_hits += 1
        verdict = {
            "decision": "resume",
            "conversation_id": target,
            "confidence": 0.95,
        }
        decision = decide_route(
            has_marker=has_reference_marker(query),
            candidates=candidates,
            llm_verdict=verdict,
            confidence_threshold=0.85,
        )
        if decision.decision == "resume" and decision.conversation_id == target:
            resume_ok += 1
        else:
            clear_misses.append(
                {
                    "query": query,
                    "target": target,
                    "top3": ids,
                    "decision": decision.decision,
                    "reason": decision.reason,
                }
            )

    ambiguous_total = len(AMBIGUOUS_CASES)
    clarify_ok = 0
    ambiguous_misses: list[dict] = []
    for query, _targets in AMBIGUOUS_CASES:
        candidates = build_candidates(query, SESSIONS, limit=3)
        decision = decide_route(
            has_marker=has_reference_marker(query),
            candidates=candidates,
            llm_verdict=None,
            confidence_threshold=0.85,
        )
        if decision.decision == "clarify":
            clarify_ok += 1
        else:
            ambiguous_misses.append(
                {
                    "query": query,
                    "decision": decision.decision,
                    "reason": decision.reason,
                }
            )

    unrelated_total = len(UNRELATED_CASES)
    new_ok = 0
    unrelated_misses: list[dict] = []
    for query in UNRELATED_CASES:
        marker = has_reference_marker(query)
        decision = decide_route(
            has_marker=marker,
            candidates=[],
            llm_verdict=None,
            confidence_threshold=0.85,
        )
        if decision.decision == "new":
            new_ok += 1
        else:
            unrelated_misses.append(
                {
                    "query": query,
                    "marker": marker,
                    "decision": decision.decision,
                }
            )

    # 误跳防护：模型编造候选外 id 时必须转 clarify。
    guard_candidates = build_candidates(CLEAR_CASES[0][1], SESSIONS, limit=3)
    guard = decide_route(
        has_marker=True,
        candidates=guard_candidates,
        llm_verdict={
            "decision": "resume",
            "conversation_id": "made-up-id",
            "confidence": 0.99,
        },
        confidence_threshold=0.85,
    )

    return {
        "clear_total": clear_total,
        "top1_hit_rate": round(top1_hits / clear_total, 4),
        "top3_hit_rate": round(top3_hits / clear_total, 4),
        "resume_rate": round(resume_ok / clear_total, 4),
        "clear_misses": clear_misses,
        "ambiguous_total": ambiguous_total,
        "clarify_rate": round(clarify_ok / ambiguous_total, 4),
        "ambiguous_misses": ambiguous_misses,
        "unrelated_total": unrelated_total,
        "new_rate": round(new_ok / unrelated_total, 4),
        "unrelated_misses": unrelated_misses,
        "guard_ok": guard.decision == "clarify",
    }


def print_report(result: dict) -> None:
    print("主页指代路由离线评估（合成语料）")
    print("-" * 48)
    print(
        f"明确用例 {result['clear_total']} 条："
        f"top1 {result['top1_hit_rate'] * 100:.1f}% · "
        f"top3 {result['top3_hit_rate'] * 100:.1f}% · "
        f"高置信 resume {result['resume_rate'] * 100:.1f}%"
    )
    print(
        f"歧义用例 {result['ambiguous_total']} 条："
        f"clarify {result['clarify_rate'] * 100:.1f}%"
    )
    print(
        f"无关用例 {result['unrelated_total']} 条："
        f"new {result['new_rate'] * 100:.1f}%"
    )
    print(f"误跳防护（编造 id → clarify）：{'通过' if result['guard_ok'] else '失败'}")
    if result["clear_misses"]:
        print("\n明确用例未命中：")
        for item in result["clear_misses"]:
            print(f"  - {item['query']} -> {item['decision']} ({item['reason']}) top3={item['top3']}")
    if result["ambiguous_misses"]:
        print("\n歧义用例未转反问：")
        for item in result["ambiguous_misses"]:
            print(f"  - {item['query']} -> {item['decision']} ({item['reason']})")
    if result["unrelated_misses"]:
        print("\n无关用例未直接新建：")
        for item in result["unrelated_misses"]:
            print(f"  - {item['query']} -> {item['decision']} (marker={item['marker']})")


def main() -> int:
    parser = argparse.ArgumentParser(description="主页指代路由离线评估")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()
    result = run()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_report(result)
    return 0 if result["guard_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
