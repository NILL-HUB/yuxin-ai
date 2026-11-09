"""造「像真人」的规模语料：persona × 时间线 × 冲突更新 × 三类问法。

为什么需要（2026-11-08）：现有基准的两个硬伤——
1. 单用户记忆量只有 20 条（真实库里有 154 条的账号），规模效应测不出来；
2. 问法一律「不复述原文关键词」，**系统性削弱实体/词面通道**，与真实用户不符。

本脚本产出：
- **3 个 persona × 200 条记忆**（600 条），带职业/城市/家庭/兴趣一致性；
- 每条记忆带**时间桶**（今天/本周/本月/半年前/两年前），落库后回写 created_at；
- 约 10% 是**更新/作废**对（换工作、搬家、调价、目标变更），用于测冲突消解；
- 内容**带实体**（品牌/地点/产品/技能），让实体通道可测；
- 每条记忆生成**三类问法**：
  * ``direct``：像真人一样带实体词提问（「我常喝的那个牌子咖啡叫什么」）
  * ``colloquial``：口语改写、不复述关键词（「早上提神那玩意儿」）
  * ``followup``：需要上一轮上下文的追问（history 字段）

产物（冻结，后续所有实验复用）::

    api/tmp/memory_eval/scale_corpus_v2.json    # persona + 落库后的记忆
    api/tmp/memory_eval/scale_queries_v2.json   # 三类问法

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/build_realistic_corpus.py --personas 3 --per 200
"""

from __future__ import annotations

import argparse
import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
CORPUS = OUT_DIR / "scale_corpus_v2.json"
QUERIES = OUT_DIR / "scale_queries_v2.json"
DOMAIN = "@synth2.local"
TYPES = ("preference", "identity", "habit", "goal", "episode")
BUCKETS = ("today", "this_week", "this_month", "half_year", "two_years")
BUCKET_DAYS = {"today": 0, "this_week": 3, "this_month": 20, "half_year": 180, "two_years": 730}
NL = chr(10)

PERSONA_PROMPT = """生成 1 个虚拟用户画像（中文），字段：
name（化名，不要真实姓名）、age、city、job、family、interests（3 个）、domains（最常聊的 4 个生活领域）。
只输出 JSON 对象。"""

MEMORY_PROMPT = """你是「{name}」，{age} 岁，在{city}做{job}，{family}，兴趣是{interests}。
请生成 {n} 条**你会主动告诉助手**的记忆，主题集中在：{domains}。

要求：
1. 类型混合：preference 4 成、identity 2 成、habit 2 成、goal 1 成、episode 1 成；
2. 每条 15–70 字、第一人称、自包含；**必须包含具体实体**（品牌/店名/地名/产品/技能/数字），
   例如「我在用 NESTA 的折叠收纳箱」「每周六去镇上赶集」；
3. 约 1/10 是**更新**：写成「原来…现在改成…」「…已经作废，现在是…」这类，模拟真实变更；
4. 每条带 time_bucket，取值只能是 {buckets} 之一（today/this_week/this_month/half_year/two_years）；
5. 不要出现真实手机号/身份证/详细住址；不要重复上一条。
只输出 JSON 数组：[{{"type":"preference","time_bucket":"this_month","text":"..."}}]"""

QUERY_PROMPT = """下面是一条用户记忆。请生成 3 个该用户以后可能问的问题，严格按 JSON 输出：
{{"direct":"...","colloquial":"...","followup":"..."}}

- direct：像真人一样**带上记忆里的实体词**提问（如「NESTA 那个收纳箱好用吗」）；
- colloquial：口语化、**不要复述原文关键词**（如「那个能折叠的箱子咋样」）；
- followup：一句**依赖上一轮的追问**（如「那它贵不贵」），并给 prev（上一轮的问题，12 字内）。

每条 ≤15 字，只输出 JSON。记忆：{content}"""

EXCLUDE = re.compile(r"手机号|联系方式|身份证|详细住址|密码|验证码")


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _json(raw: str, opener: str):
    raw = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    s, e = raw.find(opener), raw.rfind("]" if opener == "[" else "}")
    if s < 0 or e <= s:
        return None
    try:
        return json.loads(raw[s : e + 1])
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--personas", type=int, default=3)
    ap.add_argument("--per", type=int, default=200)
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.extension.neo4j_extension import neo4j_driver
        from internal.model.account import Account
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.ledger_writer import LedgerWriter
        from sqlalchemy import text

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        lw = a._get_service(LedgerWriter)

        # 1) persona
        personas = []
        for i in range(args.personas):
            try:
                p = _json(_text_of(llm.invoke(PERSONA_PROMPT)), "{") or {}
            except Exception:
                p = {}
            p.setdefault("name", f"用户{i}")
            p.setdefault("age", 30 + i * 5)
            p.setdefault("city", "杭州")
            p.setdefault("job", "职员")
            p.setdefault("family", "独居")
            p.setdefault("interests", ["跑步", "做饭", "看剧"])
            p.setdefault("domains", ["饮食", "工作", "家庭", "出行"])
            p["email"] = f"synth2_p{i}{DOMAIN}"
            personas.append(p)
        print("personas=%d" % len(personas), flush=True)

        # 2) 账号
        for p in personas:
            row = db.session.execute(
                text("SELECT id::text FROM account WHERE email=:e"), {"e": p["email"]}
            ).fetchone()
            if row:
                p["account_id"] = row[0]
            else:
                acc = Account(
                    id=uuid.uuid4(),
                    name=p["name"],
                    username=p["email"].split("@")[0],
                    email=p["email"],
                    status="active",
                )
                db.session.add(acc)
                db.session.commit()
                p["account_id"] = str(acc.id)
            p["owner_key"] = MemoryOwnerKey.for_user(p["account_id"])

        # 3) 生成记忆（并发）
        def gen_chunk(persona, start, end):
            prompt = MEMORY_PROMPT.format(
                name=persona["name"],
                age=persona["age"],
                city=persona["city"],
                job=persona["job"],
                family=persona["family"],
                interests="、".join(persona["interests"]),
                domains="、".join(persona["domains"]),
                n=end - start,
                buckets="/".join(BUCKETS),
            )
            try:
                data = _json(_text_of(llm.invoke(prompt)), "[") or []
            except Exception:
                data = []
            out = []
            for item in data:
                if not isinstance(item, dict):
                    continue
                t = str(item.get("type") or "")
                c = str(item.get("text") or "").strip()
                b = str(item.get("time_bucket") or "this_month")
                if t in TYPES and 15 <= len(c) <= 80 and b in BUCKETS and not EXCLUDE.search(c):
                    out.append({"type": t, "text": c, "bucket": b})
            return out

        jobs = []
        for p in personas:
            for s in range(0, args.per, args.batch):
                jobs.append((p, s, min(s + args.batch, args.per)))
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(gen_chunk, p, s, e): p for p, s, e in jobs}
            for fut in as_completed(futs):
                futs[fut].setdefault("mems", []).extend(fut.result())
        total = sum(len(p.get("mems", [])) for p in personas)
        print("generated=%d" % total, flush=True)

        # 4) 落库（真实写入路径）+ 回写时间
        def write_one(persona, mem):
            try:
                mid = lw.write_agent_curated(
                    owner_key=persona["owner_key"],
                    content=mem["text"],
                    memory_type=mem["type"],
                )
                return (persona["email"], mid, mem["bucket"])
            except Exception:
                return (persona["email"], None, mem["bucket"])

        writes = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for p in personas:
                for m in p.get("mems", []):
                    writes.append(pool.submit(write_one, p, m))
            results = [f.result() for f in as_completed(writes)]
        ok = [r for r in results if r[1]]
        print("written=%d/%d" % (len(ok), len(results)), flush=True)

        # 回写 created_at（PG + Neo4j），让时间桶生效
        by_email = {p["email"]: p["account_id"] for p in personas}
        for email, mid, bucket in ok:
            days = BUCKET_DAYS.get(bucket, 20)
            ts = datetime.now(UTC) - timedelta(days=days)
            try:
                db.session.execute(
                    text(
                        "UPDATE user_memory SET created_at=:t WHERE id=:i"
                    ),
                    {"t": ts.replace(tzinfo=None), "i": mid},
                )
                if neo4j_driver is not None:
                    with neo4j_driver.session() as s:
                        s.run(
                            "MATCH (n:Episode) WHERE n.node_id=$n SET n.created_at=$t",
                            n=mid,
                            t=ts.isoformat(),
                        )
            except Exception:
                pass
        db.session.commit()
        print("timestamps backfilled", flush=True)

        # 5) 读回落库结果
        for p in personas:
            rows = db.session.execute(
                text(
                    """SELECT id::text, memory_type, content, created_at FROM user_memory
                       WHERE owner_account_id::text=:o AND status='active'
                         AND memory_type = ANY(:t)"""
                ),
                {"o": p["account_id"], "t": list(TYPES)},
            ).fetchall()
            p["landed"] = [
                {
                    "memory_id": r[0],
                    "type": str(r[1]),
                    "content": str(r[2]),
                    "created_at": r[3].isoformat() if r[3] else None,
                }
                for r in rows
            ]
            p.pop("owner_key", None)
            p.pop("mems", None)
            print("[%s] landed=%d" % (p["name"], len(p["landed"])), flush=True)

        CORPUS.write_text(json.dumps({"personas": personas}, ensure_ascii=False, indent=2), encoding="utf-8")

        # 6) 三类问法
        def gen_q(persona, mem):
            try:
                data = _json(
                    _text_of(llm.invoke(QUERY_PROMPT.format(content=mem["content"][:120]))),
                    "{",
                ) or {}
            except Exception:
                data = {}
            out = []
            d = str(data.get("direct") or "").strip()[:40]
            c = str(data.get("colloquial") or "").strip()[:40]
            f = str(data.get("followup") or "").strip()[:40]
            prev = str(data.get("prev") or "").strip()[:30]
            base = {
                "owner": persona["account_id"],
                "memory_id": mem["memory_id"],
                "type": mem["type"],
            }
            if d:
                out.append({**base, "kind": "direct", "query": d, "history": []})
            if c:
                out.append({**base, "kind": "colloquial", "query": c, "history": []})
            if f and prev:
                out.append({**base, "kind": "followup", "query": f, "history": [prev]})
            return out

        items = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = []
            for p in personas:
                for m in p["landed"]:
                    futs.append(pool.submit(gen_q, p, m))
            for f in as_completed(futs):
                items.extend(f.result())
        QUERIES.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        kinds = {}
        for it in items:
            kinds[it["kind"]] = kinds.get(it["kind"], 0) + 1
        print("queries=%d %s" % (len(items), kinds), flush=True)


if __name__ == "__main__":
    main()
