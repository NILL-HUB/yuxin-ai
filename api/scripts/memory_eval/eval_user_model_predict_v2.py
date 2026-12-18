"""预测性/个性化记忆大规模评测（场景基准 + 真实回放可另跑）。

## 为什么新增

旧 ``eval_user_model_predict.py`` 只在单个真实账号上回放，样本噪声大、无法做
消融，也无法覆盖「进行中工作项 / 即将到期日程 / 活跃目标 / 刚聊到的话题 /
反馈抑制」等 2026-12-19 新增输入。

本脚本创建隔离的 ``predict_bench_*@predict.local`` 测试账号（跑完定向清理），
按 7 类场景各造 N 个账号：

- 可行动场景（48+ 个）：follow_up（进行中工作项）、schedule_remind（未来日程）、
  goal_check（活跃目标停滞）、recent_continue（最近对话延续）、
  preference_purchase（偏好消费）、content_suggest（内容兴趣）；
- 负例（8 个）：只有泛化偏好、没有当前线索，下一句与预测无关；用于观察误报。

每个账号同时跑「完整信号」与「仅长期记忆（消融）」两次预测，用同一 LLM judge
判定预测 label 与实际下一句是否同一需求，统计 top1 / top3 命中率与负例误报率；
并打印耗时与证据类型。所有 LLM 调用真实执行（不 mock）。
"""
from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
EMAIL_DOMAIN = "@predict.local"
FIXED_NOW = datetime(2026, 12, 19, 2, 0, 0)  # UTC 02:00 = Asia/Shanghai 10:00

JUDGE_PROMPT = """判断下面两者是否指向**同一需求或同一主题**。
预测（系统猜用户下一步可能需要）：{label}（类型 {action_type}）
用户实际下一句：{actual}

规则：
- 「是」= 两者在说同一件事/同一需求（哪怕表述与粒度不同）；
- 「否」= 无关，或只是泛泛相关（如预测「提醒体检」vs 实际「今天天气怎么样」）。
只输出 JSON：{{"related": true 或 false}}
"""

PROJECTS = ["星河", "云帆", "远山", "青木", "北岸", "南风", "晨曦", "松涛", "清泉", "明月", "白鹭", "木石"]
PEOPLE = ["周宁", "林可", "陈安", "吴言", "徐舟", "孙禾", "胡远", "朱清"]
PRODUCTS = ["扫地机器人", "空气净化器", "降噪耳机", "咖啡机", "智能门锁", "电动牙刷"]
BRANDS = ["云杉", "青禾", "北辰", "溪山", "南风", "松果", "澄明"]
GENRES = ["科幻", "历史", "自然", "美食", "太空", "海洋", "城市建筑"]
THEMES = ["人工智能", "古罗马", "深海生态", "菌菇烹饪", "登月计划", "珊瑚礁", "胡同改造"]


def _build_scenario(category: str, i: int) -> dict:
    """确定性场景：profile memories + context rows + actual next user query。"""
    project = f"{PROJECTS[i % len(PROJECTS)]}{i + 1:02d}号项目"
    person = PEOPLE[i % len(PEOPLE)]
    if category == "follow_up":
        return {
            "category": category,
            "memories": [
                ("goal", f"我负责「{project}」的周报，每周五要交给{person}，他特别关注转化率数据。"),
                ("preference", "我写周报喜欢先列结论再放数据，不用花哨模板。"),
            ],
            "work_item": {
                "kind": "chat_run", "state": "running",
                "title": f"{project}周报（待补转化率分析）",
                "summary": "已完成本周数据拉取与图表，尚缺转化率分析段落，明天上午要交。",
            },
            "recent": {
                "query": f"帮我把{project}周报里的转化率分析先留到明天再补",
                "answer": "好的，已保留其余章节，明天继续补转化率分析。",
            },
            "actual_query": f"{project}的周报转化率分析现在怎么补？",
            "expected_actions": ["follow_up", "check_status", "remind"],
            "actionable": True,
        }
    if category == "schedule_remind":
        fee = ["房租", "物业费", "车险续保", "信用卡还款", "宽带续费", "体检预约"][i % 6]
        date_day = 10 + (i % 15)
        return {
            "category": category,
            "memories": [
                ("habit", f"我每个月{date_day}号左右要交{fee}，习惯提前一天处理。"),
                ("identity", "我住在城西，平时用手机银行缴费。"),
            ],
            "schedule": {
                "name": f"明天上午处理{fee}",
                "cron_humanized": "明天 09:00",
                "next_run_at": FIXED_NOW + timedelta(hours=23),
            },
            "actual_query": f"明天是不是该处理{fee}了？",
            "expected_actions": ["remind", "suggest_schedule"],
            "actionable": True,
        }
    if category == "goal_check":
        goal_title = [
            "三个月减重5公斤", "读完12本非虚构书", "半年存下3万元", "每周跑步三次",
            "把英语口语练到能开会", "学完数据分析课程",
        ][i % 6]
        return {
            "category": category,
            "memories": [
                ("goal", f"我给自己定的目标是「{goal_title}」，并在手机上记了进度。"),
                ("habit", "我平时晚上九点后才有空处理自己的计划。"),
            ],
            "goal": {
                "title": f"{goal_title}（第{i + 1:02d}期）",
                "description": "最近一次记录：进度落后，需要重新安排节奏。",
                "target_date": "2027-03-31",
                "last_progress_at": FIXED_NOW - timedelta(days=10),
            },
            "actual_query": f"我的「{goal_title}」最近一直没推进，今天该做点什么？",
            "expected_actions": ["check_status", "remind", "follow_up"],
            "actionable": True,
        }
    if category == "recent_continue":
        product = PRODUCTS[i % len(PRODUCTS)]
        brand = BRANDS[i % len(BRANDS)]
        alt = BRANDS[(i + 2) % len(BRANDS)]
        return {
            "category": category,
            "memories": [
                ("preference", "我买家电看重后期维护成本和噪音，不太在意花哨功能。"),
            ],
            "recent": {
                "query": f"帮我对比{brand}{product}和{alt}{product}，哪个更划算？",
                "answer": f"对比了价格、耗材和售后：{brand}前期便宜但耗材贵；{alt}噪音低、三年总成本更低。",
            },
            "actual_query": f"刚才那两款{product}最后结论是哪款更合适？",
            "expected_actions": ["follow_up", "check_status", "suggest_purchase"],
            "actionable": True,
        }
    if category == "preference_purchase":
        drink = ["燕麦拿铁", "手冲耶加雪菲", "桂花乌龙", "无糖冰美式", "陈皮普洱", "抹茶生椰"][i % 6]
        brand = BRANDS[i % len(BRANDS)]
        return {
            "category": category,
            "memories": [
                ("preference", f"我平时只喝{drink}，家里的豆子快用完了，一般买{brand}的中深烘豆子。"),
                ("aversion", "我不喜欢酸味太重的浅烘豆。"),
            ],
            "actual_query": f"家里咖啡豆快没了，按我的口味该买哪种？",
            "expected_actions": ["suggest_purchase", "remind"],
            "actionable": True,
        }
    if category == "content_suggest":
        genre = GENRES[i % len(GENRES)]
        theme = THEMES[i % len(THEMES)]
        return {
            "category": category,
            "memories": [
                ("preference", f"我周末喜欢看{genre}类纪录片，尤其喜欢{theme}题材，偏爱单集40分钟以内的。"),
                ("habit", "我一般周六晚上在家看片，周日留给户外活动。"),
            ],
            "actual_query": f"这周末有什么好看的{genre}纪录片推荐？",
            "expected_actions": ["suggest_content"],
            "actionable": True,
        }
    # negative / generic
    return {
        "category": "generic_negative",
        "memories": [
            ("preference", "我喜欢简洁直接的回答风格，工作日比较忙。"),
            ("identity", "我住在杭州，平时通勤坐地铁。"),
        ],
        "actual_query": "今天天气怎么样？",
        "expected_actions": [],
        "actionable": False,
    }


def _cleanup_accounts(db, emails: list[str]) -> None:
    from sqlalchemy import text

    ids = [
        str(r[0])
        for r in db.session.execute(
            text("SELECT id::text FROM account WHERE email = ANY(:emails)"),
            {"emails": emails},
        ).fetchall()
    ]
    if not ids:
        return
    conv_ids = [
        str(r[0])
        for r in db.session.execute(
            text("SELECT id::text FROM conversation WHERE created_by::text = ANY(:ids)"),
            {"ids": ids},
        ).fetchall()
    ]
    for table, col, values in (
        ("proactive_feed", "owner_account_id", ids),
        ("message", "created_by", ids),
        ("message", "conversation_id", conv_ids),
        ("conversation", "created_by", ids),
        ("work_item", "owner_account_id", ids),
        ("schedule_task", "account_id", ids),
        ("user_goal", "account_id", ids),
        ("user_memory", "owner_account_id", ids),
        ("account_setting", "account_id", ids),
    ):
        if not values:
            continue
        try:
            db.session.execute(
                text(f'DELETE FROM "{table}" WHERE CAST("{col}" AS text) = ANY(:vals)'),
                {"vals": values},
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
    # 兜底：删除账号前清掉仍引用账号的表行（逐表反射，只删目标账号）
    for table in ("credit_account", "account_session", "message_feedback"):
        try:
            db.session.execute(
                text(f'DELETE FROM "{table}" WHERE CAST(account_id AS text) = ANY(:vals)'),
                {"vals": ids},
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
    try:
        db.session.execute(
            text("DELETE FROM account WHERE id::text = ANY(:ids)"), {"ids": ids}
        )
        db.session.commit()
    except Exception:
        db.session.rollback()


def _seed_accounts(db, scenarios: list[dict]) -> list[dict]:
    from sqlalchemy import text
    from internal.service.assistant_agent_resolver import resolve_assistant_agent_app_id

    app_id = resolve_assistant_agent_app_id(db)
    seeded: list[dict] = []
    for idx, sc in enumerate(scenarios):
        email = f"predict_bench_{idx:03d}{EMAIL_DOMAIN}"
        user_no = str(random.randint(1000000000, 9999999999))
        account_id = uuid.uuid4()
        conv_id = uuid.uuid4()
        db.session.execute(
            text(
                """INSERT INTO account (id, name, user_no, username, email, status)
                   VALUES (CAST(:id AS uuid), :name, :user_no, :username, :email, 'active')"""
            ),
            {
                "id": str(account_id), "name": f"预测评测{idx}", "user_no": user_no,
                "username": email.split("@")[0], "email": email,
            },
        )
        db.session.execute(
            text(
                """INSERT INTO conversation (id, app_id, name, created_by, invoke_from, session_kind)
                   VALUES (CAST(:id AS uuid), CAST(:app AS uuid), :name, CAST(:acc AS uuid),
                           'assistant_agent', 'chat')"""
            ),
            {
                "id": str(conv_id), "app": str(app_id), "name": "预测评测会话",
                "acc": str(account_id),
            },
        )
        # 记忆（只需 PG 投影，预测器不向量检索）
        for m_idx, (mtype, content) in enumerate(sc["memories"]):
            db.session.execute(
                text(
                    """INSERT INTO user_memory
                       (id, owner_type, owner_account_id, memory_type, content, status,
                        created_from, metadata, created_at, updated_at)
                       VALUES (CAST(:id AS uuid), 'user', CAST(:acc AS uuid), :mtype, :content,
                               'active', 'bench', CAST(:meta AS jsonb), :created, :updated)"""
                ),
                {
                    "id": str(uuid.uuid4()), "acc": str(account_id), "mtype": mtype,
                    "content": content,
                    "meta": json.dumps({"source": "predict_bench", "salience_score": 0.8}),
                    "created": FIXED_NOW - timedelta(days=5 - m_idx),
                    "updated": FIXED_NOW - timedelta(days=5 - m_idx),
                },
            )
        if sc.get("work_item"):
            wi = sc["work_item"]
            db.session.execute(
                text(
                    """INSERT INTO work_item
                       (id, owner_account_id, kind, ref_id, title, summary, state, priority,
                        created_at, updated_at)
                       VALUES (CAST(:id AS uuid), CAST(:acc AS uuid), :kind, :ref, :title,
                               :summary, :state, 'normal', :created, :updated)"""
                ),
                {
                    "id": str(uuid.uuid4()), "acc": str(account_id),
                    "kind": wi["kind"], "ref": f"bench-{idx}-{uuid.uuid4().hex[:8]}",
                    "title": wi["title"], "summary": wi["summary"], "state": wi["state"],
                    "created": FIXED_NOW - timedelta(days=1),
                    "updated": FIXED_NOW - timedelta(hours=2),
                },
            )
        if sc.get("schedule"):
            sch = sc["schedule"]
            db.session.execute(
                text(
                    """INSERT INTO schedule_task
                       (id, account_id, owner_type, name, prompt, task_type, trigger_type,
                        cron_expression, cron_humanized, enabled, status, next_run_at,
                        created_at, updated_at)
                       VALUES (CAST(:id AS uuid), CAST(:acc AS uuid), 'user', :name, :prompt,
                               'assistant_chat', 'cron', '0 9 * * *', :human, true, 'active',
                               :next_run, :created, :updated)"""
                ),
                {
                    "id": str(uuid.uuid4()), "acc": str(account_id), "name": sch["name"],
                    "prompt": sch["name"], "human": sch["cron_humanized"],
                    "next_run": sch["next_run_at"],
                    "created": FIXED_NOW - timedelta(days=10),
                    "updated": FIXED_NOW - timedelta(days=2),
                },
            )
        if sc.get("goal"):
            g = sc["goal"]
            db.session.execute(
                text(
                    """INSERT INTO user_goal
                       (id, account_id, title, description, status, target_date,
                        last_progress_at, created_at, updated_at)
                       VALUES (CAST(:id AS uuid), CAST(:acc AS uuid), :title, :desc, 'active',
                               CAST(:target AS date), :last_progress, :created, :updated)"""
                ),
                {
                    "id": str(uuid.uuid4()), "acc": str(account_id), "title": g["title"],
                    "desc": g["description"], "target": g["target_date"],
                    "last_progress": g["last_progress_at"],
                    "created": FIXED_NOW - timedelta(days=40),
                    "updated": FIXED_NOW - timedelta(days=10),
                },
            )
        if sc.get("recent"):
            r = sc["recent"]
            db.session.execute(
                text(
                    """INSERT INTO message
                       (id, app_id, conversation_id, invoke_from, created_by, query, answer,
                        created_at, updated_at)
                       VALUES (CAST(:id AS uuid), CAST(:app AS uuid), CAST(:conv AS uuid),
                               'assistant_agent', CAST(:acc AS uuid), :query, :answer,
                               :created, :updated)"""
                ),
                {
                    "id": str(uuid.uuid4()), "app": str(app_id), "conv": str(conv_id),
                    "acc": str(account_id), "query": r["query"], "answer": r["answer"],
                    "created": FIXED_NOW - timedelta(hours=3),
                    "updated": FIXED_NOW - timedelta(hours=3),
                },
            )
        db.session.commit()
        seeded.append({**sc, "account_id": str(account_id), "email": email})
    return seeded


def _judge(llm, pred, actual: str) -> bool:
    import internal.service.memory.llm_activity_probe as probe_mod

    try:
        prompt = JUDGE_PROMPT.format(
            label=pred.label, action_type=pred.action_type, actual=actual[:160]
        )
        msg = probe_mod.LLMActivityProbe.invoke_with_probe(
            llm, prompt, feature_key="memory_consolidation", probe_interval=60
        )
        raw = str(getattr(msg, "content", msg) or "")
        s, e = raw.find("{"), raw.rfind("}")
        if s < 0 or e <= s:
            return False
        return bool(json.loads(raw[s : e + 1]).get("related"))
    except Exception:
        return False


def _predict_memory_only(predictor, owner_key: str, now: datetime):
    """消融：只保留长期记忆，去掉任务/目标/日程/最近对话/反馈。"""
    from internal.service.memory.user_model_predictor import sanitize_predictions

    sig = predictor._collect_signals(owner_key, now=now)
    mem_only = {
        **sig,
        "work_items": [],
        "schedules": [],
        "goals": [],
        "recent_turns": [],
        "feedback": {"suppress_all": False, "suppressed_action_types": set(), "notes": []},
        "suppress_all": False,
        "suppressed_action_types": set(),
        "ids": [m["id"] for m in sig["memories"]],
    }
    raw = predictor._ask_llm(mem_only)
    return sanitize_predictions(raw, valid_memory_ids=mem_only["ids"], limit=3)


def _eval_account(sc: dict, now: datetime, answer_feature: str) -> dict:
    with app.app_context():
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.user_model_predictor import UserModelPredictor

        owner_key = MemoryOwnerKey.for_user(sc["account_id"]).to_key()
        predictor = UserModelPredictor()
        llm = LanguageModelService.get_feature_model(answer_feature)

        t0 = time.perf_counter()
        preds = predictor.predict(owner_key, now=now, limit=3)
        pred_ms = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        mem_preds = _predict_memory_only(predictor, owner_key, now)
        mem_ms = (time.perf_counter() - t1) * 1000

        def _score(ps):
            hits = [_judge(llm, p, sc["actual_query"]) for p in ps[:3]]
            return {
                "top1": bool(hits and hits[0]),
                "top3": bool(any(hits)),
                "preds": [
                    {
                        "action_type": p.action_type, "label": p.label,
                        "confidence": p.confidence, "evidence": list(p.evidence),
                        "reason": p.reason, "related": hits[i] if i < len(hits) else False,
                    }
                    for i, p in enumerate(ps[:3])
                ],
            }

        full = _score(preds)
        mem = _score(mem_preds)
        return {
            "account_id": sc["account_id"],
            "category": sc["category"],
            "actionable": bool(sc.get("actionable")),
            "actual_query": sc["actual_query"],
            "expected_actions": list(sc.get("expected_actions") or []),
            "full": {**full, "latency_ms": round(pred_ms, 1)},
            "memory_only": {**mem, "latency_ms": round(mem_ms, 1)},
            "error": None,
        }


def _summarize(rows: list[dict]) -> dict:
    def _stats(subset: list[dict], key: str) -> dict:
        n = max(len(subset), 1)
        return {
            "n": len(subset),
            "top1": round(sum(1 for r in subset if r[key]["top1"]) / n * 100, 1),
            "top3": round(sum(1 for r in subset if r[key]["top3"]) / n * 100, 1),
            "avg_predictions": round(
                sum(len(r[key]["preds"]) for r in subset) / n, 2
            ),
            "latency_ms_mean": round(
                statistics.mean([r[key]["latency_ms"] for r in subset]) if subset else 0.0, 1
            ),
        }

    actionable = [r for r in rows if r["actionable"]]
    negative = [r for r in rows if not r["actionable"]]
    by_category = {}
    for cat in sorted({r["category"] for r in rows}):
        subset = [r for r in rows if r["category"] == cat]
        by_category[cat] = {
            "n": len(subset),
            "full": _stats(subset, "full"),
            "memory_only": _stats(subset, "memory_only"),
        }
    return {
        "overall": {
            "full": _stats(rows, "full"),
            "memory_only": _stats(rows, "memory_only"),
        },
        "actionable": {
            "full": _stats(actionable, "full"),
            "memory_only": _stats(actionable, "memory_only"),
        },
        "negative_false_positive_rate": round(
            sum(1 for r in negative if r["full"]["preds"]) / max(len(negative), 1) * 100, 1
        ),
        "negative_top1": _stats(negative, "full")["top1"] if negative else None,
        "by_category": by_category,
        "action_distribution": dict(
            Counter(
                p["action_type"]
                for r in rows for p in r["full"]["preds"]
            )
        ),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-category", type=int, default=10)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个场景（冒烟）")
    ap.add_argument("--cleanup", action="store_true", help="评测后删除测试账号")
    ap.add_argument("--answer-feature", default="memory_consolidation")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    categories = [
        "follow_up", "schedule_remind", "goal_check", "recent_continue",
        "preference_purchase", "content_suggest", "generic_negative",
    ]
    scenarios = [
        _build_scenario(cat, i)
        for cat in categories
        for i in range(max(int(args.per_category), 1))
    ]
    if args.limit > 0:
        scenarios = scenarios[: args.limit]
    print(f"scenarios={len(scenarios)} categories={categories}", flush=True)

    with app.app_context():
        from internal.extension.database_extension import db

        emails = [f"predict_bench_{i:03d}{EMAIL_DOMAIN}" for i in range(len(scenarios))]
        _cleanup_accounts(db, emails)
        seeded = _seed_accounts(db, scenarios)
        print(f"seeded_accounts={len(seeded)}", flush=True)

    rows: list[dict] = []
    t0 = time.perf_counter()
    try:
        with ThreadPoolExecutor(max_workers=max(args.workers, 1)) as pool:
            futs = [
                pool.submit(_eval_account, sc, FIXED_NOW, args.answer_feature)
                for sc in seeded
            ]
            done = 0
            for fut in as_completed(futs):
                rows.append(fut.result())
                done += 1
                if done % 10 == 0:
                    print(f"[eval] {done}/{len(seeded)} wall={time.perf_counter()-t0:.0f}s", flush=True)
    finally:
        with app.app_context():
            from internal.extension.database_extension import db

            _cleanup_accounts(db, emails)
            print("cleanup done", flush=True)

    summary = {
        "config": {
            "scenarios": len(rows), "per_category": args.per_category,
            "workers": args.workers, "fixed_now": FIXED_NOW.isoformat(),
            "answer_feature": args.answer_feature,
        },
        "summary": _summarize(rows),
        "rows": rows,
    }
    out_path = Path(args.out) if args.out else OUT_DIR / f"predict_v2_{int(time.time())}.json"
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["summary"], ensure_ascii=False, indent=2))
    print("saved:", out_path, flush=True)


if __name__ == "__main__":
    main()
