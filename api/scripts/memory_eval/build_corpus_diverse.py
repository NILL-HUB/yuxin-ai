"""多样化规模语料生成器（带**主题密度门禁**），用于真实测量规模精度。

## 为什么需要它（2026-11-12 实测结论）

此前用「一次 prompt 生成 25 条 × 20 批」造 500 条，结果每条记忆平均有 **219 条**
同主题近邻（cos>0.75），而真实用户只有 **1.1 条**（nill 实测）。这导致 top-12
精确命中的数学上限只有 5%，测出来的 26.4% 是语料的性质，不是架构能力。

## 本脚本怎么保证分布接近真实

1. **主题先行**：先让模型列出 N 个**互不重复**的生活主题（覆盖 30+ 领域），
   再按主题**逐条独立生成**——批量生成是同质化的根源（模型在一批里反复用同批实体）；
2. **实时去重**：每条生成后立刻 embedding，与已接受集合的最大余弦 > `--max-cos`
   （默认 0.85）即丢弃；这是把「主题密度」从结果指标变成**准入条件**；
3. **可回答性**：问法生成后逐条判定「记忆能否回答」，不达标的问法丢弃
   （实测普通合成语料 52% 问法问了记忆里没有的信息）；
4. **报告门禁**：结束时打印 mean_neighbors（cos>0.75 的近邻数）、问法可回答率，
   只有达标才建议用于精度评测。

## 用法（容器内）

    PYTHONPATH=/app/api python scripts/memory_eval/build_corpus_diverse.py \
        --target 500 --max-cos 0.68 --domain diverse.local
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

DOMAINS = (
    "饮食与口味、做饭与厨具、健康与体检、运动与健身、睡眠与作息、情绪与压力、"
    "工作与职业、职业技能、学习与考试、通勤与交通、出行与旅行、理财与储蓄、"
    "消费与购物、家庭与亲属、亲密关系、育儿与教育、宠物、住房与租住、装修与家居、"
    "医疗与用药、社交与人际、娱乐与影视、音乐与演出、游戏与电竞、数码与设备、"
    "汽车与驾驶、穿搭与护肤、阅读与书籍、摄影与摄像、手工与创作、收藏与爱好、"
    "保险与法律、志愿服务、语言学习、时间管理、目标与计划、习惯养成、清洁与家务、"
    "园艺与植物、宗教与信仰"
)

TOPIC_PROMPT = """列出 {n} 个**互不重复**的「个人生活事实主题」，每条 6-14 字。

要求：
- 覆盖尽量多不同领域，参考：{domains}
- 每个主题落到**具体的一件事/一个偏好/一个习惯/一个设备/一次经历**，
  不要写成「饮食习惯」这种大类，要写成「早餐固定吃什么」「通勤耳机型号」这种粒度
- 两两之间不得语义重叠（不能既出「咖啡口味」又出「每天喝什么咖啡」）

只输出 JSON：["主题1", "主题2", ...]
"""

FACT_PROMPT = """请写 1 条**用户第一人称的自述事实**，主题必须是：{topic}

要求：
1. 15–60 字，像真人对助手随口说的；
2. 必须带**具体实体**（品牌 / 地名 / 产品名 / 数字 / 时间 / 技能名）；
3. 只讲这一个主题，不要夹带其它主题的信息；
4. 不要出现真实姓名 / 手机号 / 身份证 / 详细住址。

只输出这一条文本（不要引号、不要解释）。
"""

QUERY_PROMPT = """下面是一条用户记忆：
{content}

请生成 2 个他以后**可能问**的问题，且**必须能被这条记忆回答**（不能问记忆里没有的信息）。
只输出 JSON：{{"direct":"...","colloquial":"..."}}
- direct：带记忆里的实体词（≤15 字）
- colloquial：口语化、不复述原文关键词（≤15 字）
"""

ANSWERABLE_PROMPT = """判断：这条记忆能否**直接回答**这个问题？

记忆：{content}
问题：{query}

规则：能 = 记忆包含回答问题所需事实（可一步推理）；不能 = 问的是记忆里不存在的信息。
只输出 JSON：{{"answerable": true 或 false}}
"""

_NL = chr(10)


def _json(raw: str, opener: str):
    raw = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    s, e = (raw.find("["), raw.rfind("]")) if opener == "[" else (raw.find("{"), raw.rfind("}"))
    if s < 0 or e <= s:
        return None
    try:
        return json.loads(raw[s : e + 1])
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=500)
    ap.add_argument("--generate", type=int, default=0, help="候选条数（默认 target*1.5）")
    ap.add_argument(
        "--max-cos",
        type=float,
        default=0.85,
        help="与已接受集合的最大余弦上限。**注意基线偏高**（实测不同主题的句子也常 >0.7，"
        "真实用户记忆 p95≈0.78），阈值设 0.68 会把 97%% 的候选丢掉；0.85 只丢近重复，"
        "接受后再看 mean_neighbors(>0.75) 是否落在 1–5（真实用户≈1.1）",
    )
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--domain", default="diverse.local")
    ap.add_argument("--seed-facts", default="", help="复用已生成的候选 JSON（断点续跑）")
    args = ap.parse_args()

    want = args.generate or int(args.target * 1.5)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.model.memory_models import EventSource, MemoryEvent
        from internal.service.embeddings_service import EmbeddingsService
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.llm_activity_probe import LLMActivityProbe
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        OUT_DIR.mkdir(parents=True, exist_ok=True)
        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        embeddings = a._get_service(EmbeddingsService).embeddings

        def _llm_text(prompt: str, timeout: int = 120) -> str:
            try:
                msg = LLMActivityProbe.invoke_with_probe(
                    llm, prompt, feature_key="diverse_corpus", probe_interval=timeout
                )
                return str(getattr(msg, "content", msg) or "").strip()
            except Exception as exc:
                print("  llm_err=%s" % str(exc)[:80], flush=True)
                return ""

        # ── 1) 主题清单 ──
        cand_path = OUT_DIR / f"{args.domain}_facts.jsonl"
        facts: list[str] = []
        if args.seed_facts and Path(args.seed_facts).exists():
            facts = [
                json.loads(line)["content"]
                for line in Path(args.seed_facts).read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            print("reused_facts=%d" % len(facts), flush=True)
        elif cand_path.exists():
            facts = [
                json.loads(line)["content"]
                for line in cand_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            print("resume_facts=%d" % len(facts), flush=True)

        topics: list[str] = []
        seen_topic: set[str] = set()
        batch = 40
        guard = 0
        while len(topics) < want and guard < want:
            guard += 1
            n = min(batch, want - len(topics))
            text_ = _llm_text(
                TOPIC_PROMPT.format(n=n, domains=DOMAINS), timeout=150
            )
            for item in _json(text_, "[") or []:
                t = str(item).strip()
                if 4 <= len(t) <= 20 and t not in seen_topic:
                    seen_topic.add(t)
                    topics.append(t)
            print("  topics=%d/%d" % (len(topics), want), flush=True)
            if not topics:
                break

        # ── 2) 逐条按主题生成（并发；每条独立 prompt → 不同质）──
        if len(facts) < len(topics):
            todo = topics[len(facts) :]

            def gen(topic: str):
                return topic, _llm_text(FACT_PROMPT.format(topic=topic), timeout=90)

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = [pool.submit(gen, t) for t in todo]
                for fut in as_completed(futs):
                    topic, raw = fut.result()
                    line = raw.splitlines()[0].strip() if raw else ""
                    line = line.strip("「」\"'“”")
                    if 12 <= len(line) <= 90:
                        facts.append(line)
                        with cand_path.open("a", encoding="utf-8") as fh:
                            fh.write(
                                json.dumps({"topic": topic, "content": line}, ensure_ascii=False)
                                + _NL
                            )
            print("generated_facts=%d" % len(facts), flush=True)

        # ── 3) embedding + 贪心去重（主题密度门禁）──
        def _norm(v):
            n = sum(x * x for x in v) ** 0.5 or 1.0
            return [x / n for x in v]

        accepted: list[str] = []
        accepted_vecs: list[list[float]] = []
        dropped = 0
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            vecs = list(pool.map(lambda s: _norm(embeddings.embed_query(s)), facts))
        for text_, vec in zip(facts, vecs):
            max_sim = max(
                (sum(a * b for a, b in zip(vec, av)) for av in accepted_vecs), default=0.0
            )
            if max_sim > args.max_cos:
                dropped += 1
                continue
            accepted.append(text_)
            accepted_vecs.append(vec)
            if len(accepted) >= args.target:
                break
        print(
            "dedup: accepted=%d dropped=%d (max_cos=%.2f)"
            % (len(accepted), dropped, args.max_cos),
            flush=True,
        )
        if len(accepted) < args.target:
            print(
                "WARN 接受条数不足目标：建议提高 --generate（当前 %d < %d）"
                % (len(accepted), args.target),
                flush=True,
            )

        # ── 4) 密度报告（与真实用户可比的关键指标）──
        neighbours = []
        for i, vec in enumerate(accepted_vecs):
            c = sum(
                1
                for j, other in enumerate(accepted_vecs)
                if i != j and sum(x * y for x, y in zip(vec, other)) > 0.75
            )
            neighbours.append(c)
        if neighbours:
            neighbours.sort()
            print(
                "density: n=%d mean_neighbors=%.1f p50=%d p90=%d max=%d "
                "(真实用户基线≈1.1)"
                % (
                    len(neighbours),
                    sum(neighbours) / len(neighbours),
                    neighbours[len(neighbours) // 2],
                    neighbours[int(len(neighbours) * 0.9)],
                    neighbours[-1],
                ),
                flush=True,
            )

        # ── 5) 建账号 + 真实写入路径 ──
        email = f"div2@{args.domain}"
        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
        ).scalar()
        if not acc_id:
            acc = Account(
                id=uuid.uuid4(),
                name="多样语料",
                username="div2",
                email=email,
                status="active",
            )
            db.session.add(acc)
            db.session.commit()
            acc_id = str(acc.id)
        owner_key = MemoryOwnerKey.for_user(acc_id)
        print("account=%s" % email, flush=True)
        db.session.remove()

        def write(sentence: str):
            with app.app_context():
                try:
                    svc = a._get_service(MemoryWriteService)
                    event = MemoryEvent(
                        user_id=acc_id,
                        session_id="diverse",
                        content=sentence,
                        source=EventSource.USER_MESSAGE,
                        metadata={"source": "diverse", "query": sentence},
                    )
                    res = svc._write_full(
                        event,
                        None,
                        owner_key=owner_key,
                        salience_score=0.6,
                        salience_source="diverse",
                    )
                    mid = (res or {}).get("projection_id") or (res or {}).get("memory_id")
                    return str(mid or "")
                except Exception as exc:
                    return "error:%s" % str(exc)[:80]

        import time as _time

        t0 = _time.perf_counter()
        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(write, s) for s in accepted]):
                results.append(fut.result())
        wall = _time.perf_counter() - t0
        ok = [r for r in results if r and not r.startswith("error")]
        err = [r for r in results if not r or r.startswith("error")]
        print(
            "written=%d errors=%d wall=%.0fs throughput=%.1f/min"
            % (len(ok), len(err), wall, (len(ok) / wall * 60) if wall else 0),
            flush=True,
        )
        if err:
            print("  sample_err=%s" % err[0][:90], flush=True)

        # ── 6) 问法 + 可回答性过滤（问法必须能被记忆回答）──
        rows = db.session.execute(
            text(
                """SELECT id::text, content FROM user_memory
                   WHERE owner_account_id=:o AND status='active' ORDER BY created_at"""
            ),
            {"o": acc_id},
        ).fetchall()

        def gen_q(row):
            mid, content = row[0], str(row[1])
            out = []
            data = _json(_llm_text(QUERY_PROMPT.format(content=content[:180]), 90), "{") or {}
            for kind in ("direct", "colloquial"):
                q = str(data.get(kind) or "").strip()[:40]
                if not q:
                    continue
                verdict = _json(
                    _llm_text(ANSWERABLE_PROMPT.format(content=content[:180], query=q), 60),
                    "{",
                ) or {}
                if not verdict.get("answerable"):
                    continue
                out.append(
                    {"owner": acc_id, "memory_id": mid, "type": "episode",
                     "kind": kind, "query": q, "history": []}
                )
            return out

        queries = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(gen_q, r) for r in rows]):
                queries.extend(fut.result())
        from collections import Counter

        print(
            "queries=%d %s" % (len(queries), dict(Counter(q["kind"] for q in queries))),
            flush=True,
        )

        qpath = OUT_DIR / f"{args.domain}_queries.json"
        qpath.write_text(json.dumps(queries, ensure_ascii=False, indent=2), encoding="utf-8")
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
