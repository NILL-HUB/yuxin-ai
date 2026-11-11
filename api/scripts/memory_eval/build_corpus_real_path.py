"""用**真实写入链路**造语料：用户对话消息 → EncodingPolicy → 摘要/实体 → 落库。

为什么必须这样做（2026-11-09 用户指出）：此前的语料是直接调 `write_agent_curated`
把「已经写好的记忆句子」塞进库，与真实用户的写入路径完全不同——真实路径会：
  1. 先过 ExplicitStatementDetector（正则预筛 + LLM 确认）；
  2. 由 EncodingPolicy 决定写长期记忆 / 只写日记 / 拒绝；
  3. 摘要 prompt 把用户原话**重写成 50 字以内的要点**（保留锚点、不推断）；
  4. 抽实体/关系建图（TKG 边的来源）；
  5. 写时冲突消解。
因此真实库里的记忆文本、类型分布、图结构都和「直接塞」不一样，用它测出来的分数
不能代表线上表现。

本脚本：
- 生成**用户会说的话**（不是记忆句子）；
- 逐条走 `MemoryWriteService.write_from_conversation`；
- 从库里读回**真实落库结果**（类型/文本/长度/图边），并以它作为评估目标；
- 为每条落库记忆生成三类问法（direct / colloquial / followup）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/build_corpus_real_path.py \
        --personas 3 --per 120 --workers 8
"""

from __future__ import annotations

import argparse
import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
CORPUS = OUT_DIR / "realpath_corpus.json"
QUERIES = OUT_DIR / "realpath_queries.json"
DOMAIN = "@realpath.local"
NL = chr(10)

PERSONA_PROMPT = """生成 1 个虚拟用户画像（中文）：name（化名）、age、city、job、family、
interests（3 个）、domains（最常聊的 4 个生活领域）。只输出 JSON 对象。"""

UTTER_PROMPT = """你是「{name}」，{age} 岁，在{city}做{job}，{family}，兴趣是{interests}。
请写出 {n} 句**你会在聊天里对助手说的话**（不是记忆条目，就是日常说话），主题集中在：{domains}。

要求：
1. 至少 7 成是**主动告知个人信息**的说法，例如「我特别喜欢…」「我每天早上都…」
   「我是…」「我打算今年…」——这类才会被系统写进长期记忆；
2. 其余可以是自然的日常叙述（「上周…」「今天…」）；
3. 每条 15–70 字，第一人称，**带具体实体**（品牌/地名/产品/数字/技能）；
4. 不要出现真实姓名/手机号/身份证/详细住址；不要重复；
5. 只输出 JSON 数组：["...", "..."]"""

QUERY_PROMPT = """下面是一条用户记忆（由系统从他自己的话里提炼的）：
{content}

请生成 3 个他以后可能问的问题，JSON：
{{"direct":"...","colloquial":"...","followup":"...","prev":"..."}}
- direct：像真人一样**带上记忆里的实体词**（≤15 字）
- colloquial：口语化、**不要复述原文关键词**（≤15 字）
- followup：依赖上一轮的追问（≤15 字），prev 是上一轮问题（≤12 字）
只输出 JSON。"""

EXCLUDE = re.compile(r"手机号|身份证|详细住址|密码|验证码")


def _text(resp) -> str:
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
    ap.add_argument("--per", type=int, default=120)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--domain", default="realpath.local", help="账号邮箱域名（区分批次）")
    ap.add_argument("--suffix", default="", help="输出文件后缀（区分批次产物）")
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.extension.neo4j_extension import neo4j_driver
        from internal.model.account import Account
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        svc = a._get_service(MemoryWriteService)

        # 1) persona + 账号
        personas = []
        for i in range(args.personas):
            try:
                p = _json(_text(llm.invoke(PERSONA_PROMPT)), "{") or {}
            except Exception:
                p = {}
            p.setdefault("name", f"用户{i}")
            p.setdefault("age", 30 + i * 5)
            p.setdefault("city", "杭州")
            p.setdefault("job", "职员")
            p.setdefault("family", "独居")
            p.setdefault("interests", ["跑步", "做饭", "看剧"])
            p.setdefault("domains", ["饮食", "工作", "家庭", "出行"])
            p["email"] = f"realpath_p{i}@{args.domain}"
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
            personas.append(p)
        print("personas=%d" % len(personas), flush=True)

        # 2) 生成「用户会说的话」
        def gen_utts(p):
            """分批生成：单次让模型写 300 条会被输出上限截断（实测卡住/只回几十条）。"""
            out: list[str] = []
            seen: set[str] = set()
            remaining = max(int(args.per), 1)
            batch = 25
            while remaining > 0:
                n = min(batch, remaining)
                prompt = UTTER_PROMPT.format(
                    name=p["name"],
                    age=p["age"],
                    city=p["city"],
                    job=p["job"],
                    family=p["family"],
                    interests="、".join(p["interests"]),
                    domains="、".join(p["domains"]),
                    n=n,
                )
                try:
                    data = _json(_text(llm.invoke(prompt)), "[") or []
                except Exception:
                    data = []
                got = 0
                for item in data:
                    s = str(item).strip()
                    if 15 <= len(s) <= 90 and not EXCLUDE.search(s) and s not in seen:
                        seen.add(s)
                        out.append(s)
                        got += 1
                if got == 0:
                    break  # 连续无产出，避免死循环
                remaining -= n
                print("  utts=%d/%d" % (len(out), args.per), flush=True)
            return out[: args.per]

        with ThreadPoolExecutor(max_workers=len(personas)) as pool:
            futs = {pool.submit(gen_utts, p): p for p in personas}
            for fut in as_completed(futs):
                futs[fut]["utts"] = fut.result()
        total_utts = sum(len(p.get("utts", [])) for p in personas)
        print("utterances=%d" % total_utts, flush=True)

        # 3) 走真实写入链路（并发）
        def write(p, utt):
            try:
                acc = db.session.get(Account, uuid.UUID(p["account_id"]))
                res = svc.write_from_conversation(
                    acc,
                    query=utt,
                    ai_response="好的，我记住了。",
                    conversation_id=str(uuid.uuid4()),
                )
                return (p["email"], utt, (res or {}).get("status"), (res or {}).get("memory_id"))
            except Exception as exc:
                return (p["email"], utt, "error:%s" % str(exc)[:60], None)

        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = []
            for p in personas:
                for utt in p.get("utts", []):
                    futs.append(pool.submit(write, p, utt))
            for f in as_completed(futs):
                results.append(f.result())
        from collections import Counter

        stat = Counter(r[2] or "none" for r in results)
        print("write_status=%s" % dict(stat), flush=True)

        # 4) 读回真实落库结果
        for p in personas:
            rows = db.session.execute(
                text(
                    """SELECT um.id::text, um.memory_type, um.content,
                              coalesce(um.metadata->>'explicit_category','') AS cat,
                              char_length(um.content) AS len
                       FROM user_memory um
                       WHERE um.owner_account_id::text=:o AND um.status='active'
                         AND um.memory_type IN
                             ('episode','preference','identity','habit','goal','aversion')"""
                ),
                {"o": p["account_id"]},
            ).fetchall()
            p["landed"] = [
                {"memory_id": r[0], "type": str(r[1]), "content": str(r[2]), "len": int(r[4] or 0)}
                for r in rows
            ]
            diary = db.session.execute(
                text(
                    """SELECT count(*) FROM user_memory WHERE owner_account_id::text=:o
                       AND status='active' AND memory_type='diary'"""
                ),
                {"o": p["account_id"]},
            ).scalar()
            # 图边情况（实体覆盖率）
            ents = 0
            if neo4j_driver is not None:
                with neo4j_driver.session() as s:
                    ents = s.run(
                        """MATCH (e:Episode)-[:CONTAINS]->(:Entity)
                           WHERE e.user_id=$o RETURN count(DISTINCT e) AS c""",
                        o=p["account_id"],
                    ).single()["c"]
            p["diary_rows"] = int(diary or 0)
            p["episodes_with_entities"] = int(ents or 0)
            print(
                "[%s] landed=%d diary=%d episodes_with_entity=%d"
                % (p["name"], len(p["landed"]), p["diary_rows"], p["episodes_with_entities"]),
                flush=True,
            )

        corpus_path = OUT_DIR / ("realpath_corpus%s.json" % args.suffix)
        corpus_path.write_text(
            json.dumps({"personas": personas}, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 5) 从**落库文本**生成问法
        def gen_q(p, m):
            try:
                data = _json(
                    _text(llm.invoke(QUERY_PROMPT.format(content=m["content"][:140]))), "{"
                ) or {}
            except Exception:
                data = {}
            base = {"owner": p["account_id"], "memory_id": m["memory_id"], "type": m["type"]}
            out = []
            for kind, key in (("direct", "direct"), ("colloquial", "colloquial")):
                q = str(data.get(key) or "").strip()[:40]
                if q:
                    out.append({**base, "kind": kind, "query": q, "history": []})
            q = str(data.get("followup") or "").strip()[:40]
            prev = str(data.get("prev") or "").strip()[:30]
            if q and prev:
                out.append({**base, "kind": "followup", "query": q, "history": [prev]})
            return out

        items = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = []
            for p in personas:
                for m in p["landed"]:
                    futs.append(pool.submit(gen_q, p, m))
            for f in as_completed(futs):
                items.extend(f.result())
        queries_path = OUT_DIR / ("realpath_queries%s.json" % args.suffix)
        queries_path.write_text(
            json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        kinds = Counter(x["kind"] for x in items)
        print("queries=%d %s" % (len(items), dict(kinds)), flush=True)


if __name__ == "__main__":
    main()
