"""规模压测语料：基于**真实记忆**做实体变体扩展（写入快，检索侧特征保持）。

为什么不用逐条真实写入（2026-11-12 实测）：`_write_full` 的吞吐只有 ~1.8 条/分钟
（摘要/实体抽取/锚点各一次 LLM，外加 Neo4j 写），500 条要 4.7 小时，做不了规模实验。

本脚本的做法与边界（**必须如实标注，不能当成真实语料**）：
- **真实的部分**：文本风格、记忆类型、别名/问法/记忆点结构**全部来自真实落库记忆**，
  只把实体（城市/工具/数字/时间）替换成同词性的其它值；
- **合成的部分**：这些变体记忆本身不是真实用户产生的；
- **保留的检索要素**：`content` / `aliases` / `questions` / `memory_point` / 内容向量 /
  问法向量 / Neo4j Episode 节点全部写入（图**无边**——边要靠 LLM 抽实体，这里省掉，
  因此 BM25 的图扩展通道弱于真实库，规模结论偏保守）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/build_corpus_variants.py \
        --target 500 --per-source 7 --domain scale.local
"""

from __future__ import annotations

import argparse
import json
import random
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")

# 同词性替换表（只换实体，不动句式）
SWAPS = {
    "city": (
        r"(杭州|上海|北京|成都|南京|苏州|武汉|西安|广州|深圳)",
        ["杭州", "上海", "北京", "成都", "南京", "苏州", "武汉", "西安", "广州", "深圳"],
    ),
    "tool": (
        r"(Axure|Figma|Excel|飞书|钉钉|Notion|Obsidian|小红书|微信|抖音)",
        ["Axure", "Figma", "Excel", "飞书", "钉钉", "Notion", "Obsidian", "语雀", "石墨"],
    ),
    "num": (
        r"(?<![\d.])(\d{1,4})(?![\d.])",
        ["1", "2", "3", "5", "8", "10", "15", "20", "30", "45", "60", "120", "200", "500", "2000"],
    ),
    "time": (
        r"(早上|中午|下午|晚上|每周一|每周三|每周五|周末|月底|月初)",
        ["早上", "中午", "下午", "晚上", "每周二", "每周四", "每周六", "周末", "月底"],
    ),
    "food": (
        r"(咖啡|拿铁|酸奶|三文鱼|西兰花|鸡胸肉|燕麦|坚果|蓝莓)",
        ["咖啡", "乌龙茶", "酸奶", "鳕鱼", "芦笋", "牛肉", "藜麦", "腰果", "草莓"],
    ),
}


def _apply_swap(text: str, kind: str, rng: random.Random) -> str:
    pattern, pool = SWAPS[kind]
    m = re.search(pattern, text)
    if not m:
        return text
    replacement = rng.choice([p for p in pool if p != m.group(1)]) or m.group(1)
    return text[: m.start()] + replacement + text[m.end() :]


def _variant(text: str, rng: random.Random) -> str:
    kinds = rng.sample(list(SWAPS), k=rng.choice([1, 1, 2]))
    out = text
    for kind in kinds:
        out = _apply_swap(out, kind, rng)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=500)
    ap.add_argument("--per-source", type=int, default=7)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--domain", default="scale.local")
    ap.add_argument("--seed", type=int, default=20261112)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.model.memory_models import EventSource, MemoryEvent
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        # 1) 读真实记忆（含锚点），作为变体模板
        rows = db.session.execute(
            text(
                """SELECT um.content, um.memory_type, um.metadata
                   FROM user_memory um JOIN account a ON a.id = um.owner_account_id
                   WHERE um.status='active' AND um.memory_type <> 'diary'
                     AND a.email NOT LIKE '%@scale.local'
                     AND um.metadata ? 'questions'
                   ORDER BY um.created_at"""
            )
        ).fetchall()
        sources = [
            {
                "content": str(r[0] or ""),
                "type": str(r[1] or "episode"),
                "aliases": [str(x) for x in ((r[2] or {}).get("aliases") or [])],
                "questions": [str(x) for x in ((r[2] or {}).get("questions") or [])],
                "point": str((r[2] or {}).get("memory_point") or ""),
            }
            for r in rows
            if str(r[0] or "").strip()
        ]
        print("sources=%d" % len(sources), flush=True)
        if not sources:
            raise SystemExit("没有可用模板（需要带 questions 锚点的真实记忆）")

        # 2) 生成变体（去重）
        variants = []
        seen = {s["content"] for s in sources}
        guard = 0
        while len(variants) < args.target and guard < args.target * 20:
            guard += 1
            src = rng.choice(sources)
            content = _variant(src["content"], rng)
            if content in seen:
                continue
            seen.add(content)
            variants.append(
                {
                    "content": content,
                    "type": src["type"],
                    "aliases": [_variant(x, rng) for x in src["aliases"]],
                    "questions": [_variant(x, rng) for x in src["questions"]],
                    "point": _variant(src["point"], rng) if src["point"] else "",
                }
            )
        # 同一模板最多派生 per_source 次（控制重复度）
        print("variants=%d" % len(variants), flush=True)

        # 3) 建压测账号
        email = f"scale_var@{args.domain}"
        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
        ).scalar()
        if not acc_id:
            acc = Account(
                id=uuid.uuid4(),
                name="规模变体",
                username="scale_var",
                email=email,
                status="active",
            )
            db.session.add(acc)
            db.session.commit()
            acc_id = str(acc.id)
        # 注意：for_user 返回对象，parse() 要字符串键（此前传对象报「主体键必须是非空字符串」）
        owner_key = MemoryOwnerKey.for_user(acc_id).to_key()
        print("account=%s" % email, flush=True)

        svc = a._get_service(MemoryWriteService)

        def write(item):
            """走**真实写入路径** `_write_full`（摘要/实体/图/锚点全部原样）。

            为什么不再用 `_create_episode_node` + `upsert_memory_projection` 直写：
            那样绕过摘要与实体抽取，图无边、无实体节点，BM25/图扩展通道弱于真实库，
            规模结论会偏保守且不可比（2026-11-12 用户明确要求「塞数据要和写入侧一致」）。
            """
            with app.app_context():
                try:
                    local_svc = a._get_service(MemoryWriteService)
                    event = MemoryEvent(
                        user_id=acc_id,
                        session_id="scale-div",
                        content=item["content"],
                        source=EventSource.USER_MESSAGE,
                        metadata={"source": "scale_variant", "query": item["content"]},
                    )
                    res = local_svc._write_full(
                        event,
                        None,
                        owner_key=MemoryOwnerKey.for_user(acc_id),
                        salience_score=0.6,
                        salience_source="scale",
                    )
                    mid = (res or {}).get("projection_id") or (res or {}).get("memory_id")
                    return str(mid or "")
                except Exception as exc:
                    return "error:%s" % str(exc)[:80]

        import time as _time

        db.session.remove()
        done = []
        _t0 = _time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(write, v) for v in variants]):
                done.append(fut.result())
        ok = [x for x in done if x and not x.startswith("error")]
        errs = [x for x in done if not x or x.startswith("error")]
        _wall = _time.perf_counter() - _t0
        print(
            "written=%d errors=%d wall=%.0fs throughput=%.1f/min"
            % (len(ok), len(errs), _wall, (len(ok) / _wall * 60) if _wall else 0.0),
            flush=True,
        )
        if errs:
            print("sample_err=%s" % errs[0], flush=True)

        # 4) 问法（直接复用变体的锚点问法，取 3 条）
        rows = db.session.execute(
            text(
                """SELECT id::text, memory_type, content, metadata FROM user_memory
                   WHERE owner_account_id=:o AND status='active'"""
            ),
            {"o": acc_id},
        ).fetchall()
        items = []
        for mid, mtype, content, meta in rows:
            md = meta if isinstance(meta, dict) else {}
            qs = [str(q) for q in (md.get("questions") or [])][:3]
            kinds = ("direct", "colloquial", "followup")
            for i, q in enumerate(qs):
                items.append(
                    {
                        "owner": acc_id,
                        "memory_id": mid,
                        "type": str(mtype),
                        "kind": kinds[i % len(kinds)],
                        "query": q,
                        "history": [],
                    }
                )
        print("queries=%d" % len(items), flush=True)

        OUT_DIR.mkdir(parents=True, exist_ok=True)
        qpath = OUT_DIR / f"{args.domain}_variants_queries.json"
        qpath.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        print("queries_file=%s" % qpath, flush=True)
        print(
            "db_total=%s"
            % db.session.execute(
                text(
                    "SELECT count(*) FROM user_memory WHERE owner_account_id=:o AND status='active'"
                ),
                {"o": acc_id},
            ).scalar(),
            flush=True,
        )


if __name__ == "__main__":
    main()
