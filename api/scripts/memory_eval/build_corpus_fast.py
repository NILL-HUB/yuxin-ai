"""快速规模语料：>300 条记忆，用于规模压测（精度/延迟随记忆量衰减）。

与 `build_corpus_real_path.py` 的差别与理由：
- **相同**：仍走真实写入路径的**核心** `MemoryWriteService._write_full` —— 摘要（LLM）、
  实体/关系抽取（LLM）、向量、图节点、**锚点（别名/记忆点/问法 + 问法向量）**全部原样；
- **不同**：跳过 `EncodingPolicy.assess` 的四次 LLM 评分（显式检测/显著性/情志/冲突）。
  它只决定「这条值不值得记 / 走哪条路径」，**不参与检索**；而真实链路速率实测
  ~1.8 条/分钟（每条 4–5 次 LLM），300 条要 3 小时，无法做规模实验。

产物：`<domain>_fast_corpus.json`（落库记忆）与 `<domain>_fast_queries.json`
（direct/colloquial/followup 三类问法，格式与 `eval_realpath_v2 --queries-in` 兼容）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/build_corpus_fast.py \
        --per 500 --workers 8 --domain scale.local
"""

from __future__ import annotations

import argparse
import json
import re
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")

FACT_PROMPT = """你在为一个「个人助理的用户画像」造语料。请写出 {n} 条**用户第一人称的自述**，
每条 15–60 字，覆盖不同主题（饮食/健康/工作/家庭/出行/消费/兴趣/数码/社交/目标）。

要求：
1. 每条都是**用户会主动告诉助手的具体事实**（偏好、习惯、身份、目标、能力、反感）；
2. 必须带**具体实体**（品牌/地名/产品/数字/时间/技能名），不要空泛；
3. 不要出现真实姓名/手机号/身份证/详细住址；不要重复；
4. 只输出 JSON 数组：["...", "..."]

已写过的（不要重复）：
{seen}
"""

QUERY_PROMPT = """下面是一条用户记忆：
{content}

请生成 3 个他以后可能问的问题，只输出 JSON：
{{"direct":"...","colloquial":"...","followup":"...","prev":"..."}}
- direct：带记忆里的实体词（≤15 字）
- colloquial：口语化、不要复述原文关键词（≤15 字）
- followup：依赖上一轮的追问（≤15 字），prev 是上一轮问题（≤12 字）
"""

_NL = chr(10)


def _json(raw: str, opener: str):
    raw = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    if opener == "[":
        s, e = raw.find("["), raw.rfind("]")
    else:
        s, e = raw.find("{"), raw.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        return json.loads(raw[s : e + 1])
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per", type=int, default=500)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--domain", default="scale.local")
    ap.add_argument("--batch", type=int, default=25)
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.model.memory_models import EventSource, MemoryEvent
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        email = f"scale_fast@{args.domain}"
        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
        ).scalar()
        if not acc_id:
            acc = Account(
                id=uuid.uuid4(),
                name="规模压测",
                username="scale_fast",
                email=email,
                status="active",
            )
            db.session.add(acc)
            db.session.commit()
            acc_id = str(acc.id)
        account = db.session.get(Account, acc_id)
        owner_key = MemoryOwnerKey.for_user(acc_id)
        print("account=%s" % email, flush=True)

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        def _llm_text(prompt: str, timeout: int = 120, feature: str = "scale_corpus") -> str:
            """带活性探针的 LLM 调用：超过 timeout 秒无新 token 即放弃。

            2026-11-12 实测：裸 ``llm.invoke`` 在 provider 抖动时会无限挂起
            （facts 生成卡在 125/425 超过 5 分钟无任何输出），必须用项目既有的
            LLMActivityProbe 兜底，失败返回空串由调用方跳过该批。
            """
            from internal.service.memory.llm_activity_probe import LLMActivityProbe

            try:
                msg = LLMActivityProbe.invoke_with_probe(
                    llm, prompt, feature_key=feature, probe_interval=timeout
                )
                return str(getattr(msg, "content", msg) or "")
            except Exception as exc:
                print("  llm_err=%s" % str(exc)[:90], flush=True)
                return ""

        # 1) 分批生成「用户自述事实」（落盘 + 断点续跑：进程中断不丢已生成部分）
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        facts_path = OUT_DIR / f"{args.domain}_facts.jsonl"
        facts: list[str] = []
        if facts_path.exists():
            for line in facts_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    facts.append(str(json.loads(line)["content"]))
                except Exception:
                    continue
            print("  resume_facts=%d" % len(facts), flush=True)
        seen_desc = ""
        guard = 0
        while len(facts) < args.per and guard < args.per * 3:
            guard += 1
            n = min(args.batch, args.per - len(facts))
            data = _json(
                _llm_text(FACT_PROMPT.format(n=n, seen=seen_desc[-1200:] or "（无）")), "["
            ) or []
            fresh = []
            for item in data:
                item_s = str(item).strip()
                if 10 <= len(item_s) <= 80 and item_s not in facts and item_s not in fresh:
                    fresh.append(item_s)
            if not fresh:
                print("  no fresh facts, stop", flush=True)
                break
            facts.extend(fresh)
            with facts_path.open("a", encoding="utf-8") as fh:
                for item_s in fresh:
                    fh.write(json.dumps({"content": item_s}, ensure_ascii=False) + _NL)
            seen_desc += _NL + _NL.join(fresh)
            print("  facts=%d/%d" % (len(facts), args.per), flush=True)
        print("facts_total=%d path=%s" % (len(facts), facts_path), flush=True)

        # 2) 并发走真实写入核心（_write_full：摘要/实体/向量/图/锚点）
        #
        # **必须每线程独立 app context**（2026-11-12 实测）：`LedgerWriter.db` 是
        # Flask-SQLAlchemy 的 scoped_session **代理**，会解析到「当前 app context
        # 所属线程」的 session。若在单个 `app.app_context()` 里起多线程，全部线程
        # 共享同一个 Session（非线程安全），并发退化成串行——历史「8 并发仅
        # 1.8 条/分钟」就是此假象，实测独立 context 下 16 并发有 12.3 倍加速。
        def write(sentence: str):
            with app.app_context():
                try:
                    # 线程内取服务，确保依赖（db 代理）落在本线程 context 上
                    svc = a._get_service(MemoryWriteService)
                    event = MemoryEvent(
                        user_id=acc_id,
                        session_id="scale-fast",
                        content=sentence,
                        source=EventSource.USER_MESSAGE,
                        metadata={"source": "scale_fast", "query": sentence},
                    )
                    res = svc._write_full(
                        event,
                        None,
                        owner_key=owner_key,
                        salience_score=0.6,
                        importance="normal",
                        retention="normal",
                        salience_source="scale",
                    )
                    mid = (res or {}).get("projection_id") or (res or {}).get("memory_id")
                    return (sentence, str(mid or ""))
                except Exception as exc:
                    return (sentence, "error:%s" % str(exc)[:60])

        # 主线程事务先归还，避免与 worker 线程争连接池
        db.session.remove()

        written: list[tuple[str, str]] = []
        import time as _time

        _tw = _time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(write, s) for s in facts]):
                written.append(fut.result())
        ok = [w for w in written if w[1] and not w[1].startswith("error")]
        err = [w for w in written if w[1].startswith("error")]
        _wall = _time.perf_counter() - _tw
        print(
            "written=%d errors=%d wall=%.1fs throughput=%.1f/min"
            % (len(ok), len(err), _wall, (len(ok) / _wall * 60) if _wall else 0.0),
            flush=True,
        )
        if err:
            print("  sample_err=%s" % err[0][1], flush=True)

        # 3) 从落库文本生成三类问法
        rows = db.session.execute(
            text(
                """SELECT id::text, memory_type, content FROM user_memory
                   WHERE owner_account_id=:o AND status='active' ORDER BY created_at"""
            ),
            {"o": acc_id},
        ).fetchall()
        mems = [
            {"owner": acc_id, "memory_id": r[0], "type": str(r[1]), "content": str(r[2])}
            for r in rows
        ]
        print("db_memories=%d" % len(mems), flush=True)

        def gen_q(m):
            try:
                data = _json(
                    _llm_text(
                        QUERY_PROMPT.format(content=m["content"][:140]),
                        timeout=90,
                        feature="scale_queries",
                    ),
                    "{",
                ) or {}
            except Exception:
                data = {}
            base = {"owner": m["owner"], "memory_id": m["memory_id"], "type": m["type"]}
            out = []
            for kind in ("direct", "colloquial"):
                q = str(data.get(kind) or "").strip()[:40]
                if q:
                    out.append({**base, "kind": kind, "query": q, "history": []})
            q = str(data.get("followup") or "").strip()[:40]
            prev = str(data.get("prev") or "").strip()[:30]
            if q and prev:
                out.append({**base, "kind": "followup", "query": q, "history": [prev]})
            return out

        items = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(gen_q, m) for m in mems]):
                items.extend(fut.result())
        print("queries=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))), flush=True)

        OUT_DIR.mkdir(parents=True, exist_ok=True)
        corpus_path = OUT_DIR / f"{args.domain}_fast_corpus.json"
        queries_path = OUT_DIR / f"{args.domain}_fast_queries.json"
        corpus_path.write_text(json.dumps({"memories": mems}, ensure_ascii=False, indent=2), encoding="utf-8")
        queries_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        print("corpus=%s" % corpus_path, flush=True)
        print("queries_file=%s" % queries_path, flush=True)


if __name__ == "__main__":
    main()
