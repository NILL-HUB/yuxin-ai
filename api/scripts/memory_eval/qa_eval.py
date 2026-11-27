"""端到端 QA 评估：单跳 / 多跳 / 冲突时效 三类。

为什么需要（2026-11-09 调研）：公开基准（LoCoMo / LongMemEval / DMR）判的是**最终答案
是否正确**（LLM-as-judge），而我们此前只判「目标记忆是否进 top-5」。记忆进去了但模型答错，
我们的指标看不出来；多跳与冲突时效两个维度则完全空白。

三类任务：
- ``single``   ：单跳事实题（问题→记忆→答案）
- ``multihop`` ：需要组合 2 条记忆的问题（先据 A 找到 B，再合并）
- ``conflict`` ：记忆里存在「原来…现在改成…」的更新，问**当前值**（旧值不得干扰）

每类都输出两个指标：
- ``retrieval``：所需记忆是否都被注入（单跳=1 条，多跳=2 条全覆盖）
- ``answer``   ：LLM 判官判定最终答案是否正确

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/qa_eval.py --mode single --n 150
    PYTHONPATH=/app/api python scripts/memory_eval/qa_eval.py --mode multihop --n 60
    PYTHONPATH=/app/api python scripts/memory_eval/qa_eval.py --mode conflict --n 40
"""

from __future__ import annotations

import argparse
import json
import random
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
CORPUS = OUT_DIR / "scale_corpus_v2.json"
QUERIES = OUT_DIR / "scale_queries_v21.json"
NL = chr(10)

ANSWER_PROMPT = """下面是从记忆里检索到的片段：
{ctx}

问题：{q}
请只根据上面的片段回答；片段里没有就说「不知道」。回答不超过 30 字。"""

JUDGE_PROMPT = """问题：{q}
参考答案：{gold}
助手回答：{ans}
助手回答是否与参考答案一致（同义即可，允许更简短）？只回答 yes 或 no。"""

MULTIHOP_GEN = """下面是同一个用户的两条记忆：
A：{a}
B：{b}

请生成一个**必须同时用到 A 和 B 才能回答**的问题，以及参考答案（≤20 字）。
JSON：{{"question":"...","answer":"..."}}
只输出 JSON。"""

SINGLE_GEN = """下面是一条用户记忆：
{content}

请生成一个**答案明确写在这条记忆里**的问题（≤15 字，口语化），以及参考答案（≤20 字）。
不要问需要推理、或记忆里没写的内容。
JSON：{{"question":"...","answer":"..."}}
只输出 JSON。"""

NEGATION_GEN = """下面是一条用户记忆：
{content}

请生成一个**否定/反事实方式提问**的问题（例如记忆说「喜欢A」→问「我不喜欢A，对吗？」），
以及参考答案（只答否定结论，如「不对」「没有」，≤10 字）。
JSON：{{"question":"...","answer":"..."}}
只输出 JSON。"""

CROSSLINGUAL_GEN = """下面是一条中文用户记忆：
{content}

请生成一个**英文问题**（答案明确写在这条记忆里），以及英文参考答案（≤20 words）。
JSON：{{"question":"...","answer":"..."}}
只输出 JSON。"""

CONFLICT_GEN = """下面是一条用户记忆（含信息更新）：
{content}

请生成一个询问**当前最新状态**的问题（≤15 字），以及参考答案（只答当前值，≤15 字）。
JSON：{{"question":"...","answer":"..."}}
只输出 JSON。"""


def _text(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _json(raw: str):
    raw = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    s, e = raw.find("{"), raw.rfind("}")
    if s < 0 or e <= s:
        return {}
    try:
        return json.loads(raw[s : e + 1])
    except Exception:
        return {}


def _format_lines(text: str, type_of: dict, labels: dict, mode: str) -> str:
    """给注入条目加序号/类型前缀，帮模型在相似记忆之间指认。

    动机（2026-11-09）：冲突题失败样本多是「多条相似记忆并存，模型挑错」——
    例如同时注入「支付宝账本」「随手记」「飞书表格」三条记账记忆。
    加类型前缀与序号让它有可引用的坐标，而不是在一堆并列句里猜。
    """
    out = []
    for i, line in enumerate(str(text or "").split(NL), 1):
        raw = line.strip()
        if not raw:
            continue
        prefix = ""
        if mode in ("num", "both"):
            prefix += "%d. " % i
        if mode in ("type", "both"):
            mtype = ""
            for content, t in type_of.items():
                if content[:30] and content[:30] in raw:
                    mtype = labels.get(t, t)
                    break
            if mtype:
                prefix += "[" + mtype + "] "
        out.append(prefix + raw)
    return NL.join(out)


_UPDATE_RE = re.compile(
    r"原来(?P<old>[^，。；]{2,20})[，,]?(?:现在)?(?:改成|改为|变成|是|用)(?P<new>[^。；]{2,30})"
)


def _annotate_updates(text: str) -> str:
    """把记忆里的更新句标注成「（当前）新值；（原为）旧值 已作废」。

    确定性改写，不调模型：只处理「原来A…现在改成B」这类显式更新句式。
    目的：让模型不必自己推断哪句是当前状态（实测冲突题答对率只有 75%，
    失败样本多数是「选了旧值」或「把多个相似记忆并列」）。
    """

    def _sub(m):
        old, new = m.group("old").strip(), m.group("new").strip()
        return "（当前）%s；（原为）%s（已作废）" % (new, old)

    out = []
    for line in str(text or "").split(NL):
        out.append(_UPDATE_RE.sub(_sub, line))
    return NL.join(out)


def _yes(resp) -> bool:
    return bool(re.match(r"^[\s`*\"']*(yes|是)", _text(resp).strip().lower()))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--mode",
        choices=["single", "multihop", "conflict", "negation", "crosslingual"],
        required=True,
    )
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument(
        "--corpus",
        default="",
        help="语料文件路径；默认使用 scale_corpus_v2.json。"
        "语料账号被清理后需用当前账号重建（见 build_corpus_from_db.py）",
    )
    ap.add_argument("--out", default="")
    ap.add_argument(
        "--annotate",
        action="store_true",
        help="注入前把「原来A现在改成B」标注成「（当前）B；（原为）A 已作废」",
    )
    ap.add_argument(
        "--format",
        choices=["plain", "type", "num", "both"],
        default="plain",
        help="注入格式：plain=现状；type=前缀记忆类型；num=加序号；both=两者都加",
    )
    args = ap.parse_args()

    corpus = json.loads(
        (Path(args.corpus) if args.corpus else CORPUS).read_text(encoding="utf-8")
    )
    mems = [m for p in corpus["personas"] for m in p["landed"]]
    owner_of = {m["memory_id"]: p["account_id"] for p in corpus["personas"] for m in p["landed"]}
    content = {m["memory_id"]: m["content"] for m in mems}
    queries = json.loads(QUERIES.read_text(encoding="utf-8"))
    type_of: dict[str, str] = {m["content"]: m["type"] for m in mems}
    TYPE_LABEL = {
        "preference": "偏好",
        "habit": "习惯",
        "identity": "身份",
        "goal": "目标",
        "episode": "事件",
    }
    rng = random.Random(20261109)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.retriever import MemoryRetriever

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        dm = a._get_service(DigestManager)

        # ---------- 构造任务 ----------
        tasks: list[dict] = []
        if args.mode == "single":
            # 必须**现场生成**问答对：复用现成问法会把「记忆里根本没写答案」的问法算成
            # 系统答错（2026-11-09 实测：旧口径下 answer_correct 只有 31.3%，抽样发现
            # 问「那个植物奶顺口吗」而记忆只写了「改成加燕麦奶」——问法本身不可回答）。
            pool = rng.sample(mems, min(args.n, len(mems)))

            def gen_single(m):
                try:
                    data = _json(_text(llm.invoke(SINGLE_GEN.format(content=m["content"][:150]))))
                except Exception:
                    data = {}
                q = str(data.get("question") or "").strip()[:30]
                ans = str(data.get("answer") or "").strip()[:30]
                if not q or not ans:
                    return None
                return {
                    "query": q,
                    "owner": owner_of[m["memory_id"]],
                    "need": [m["memory_id"]],
                    "gold": ans,
                }

            with ThreadPoolExecutor(max_workers=args.workers) as pool_th:
                for fut in as_completed([pool_th.submit(gen_single, m) for m in pool]):
                    r = fut.result()
                    if r:
                        tasks.append(r)

        elif args.mode == "multihop":
            by_owner: dict[str, list[dict]] = {}
            for m in mems:
                by_owner.setdefault(owner_of[m["memory_id"]], []).append(m)

            def gen_pair(pair):
                a_, b_ = pair
                try:
                    data = _json(
                        _text(
                            llm.invoke(
                                MULTIHOP_GEN.format(a=a_["content"][:100], b=b_["content"][:100])
                            )
                        )
                    )
                except Exception:
                    data = {}
                q = str(data.get("question") or "").strip()[:40]
                ans = str(data.get("answer") or "").strip()[:40]
                if not q or not ans:
                    return None
                return {
                    "query": q,
                    "owner": owner_of[a_["memory_id"]],
                    "need": [a_["memory_id"], b_["memory_id"]],
                    "gold": ans,
                }

            pairs = []
            for owner, ms in by_owner.items():
                for _ in range(args.n // max(len(by_owner), 1) // 2 + 1):
                    if len(ms) >= 2:
                        pairs.append(tuple(rng.sample(ms, 2)))
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(gen_pair, p) for p in pairs[: args.n]]):
                    r = fut.result()
                    if r:
                        tasks.append(r)

        elif args.mode == "negation":
            # 否定/反事实：问题用否定方式提问，模型必须识别「这不是事实」
            pool = rng.sample(mems, min(args.n, len(mems)))

            def gen_neg(m):
                try:
                    data = _json(
                        _text(llm.invoke(NEGATION_GEN.format(content=m["content"][:150])))
                    )
                except Exception:
                    data = {}
                q = str(data.get("question") or "").strip()[:40]
                ans = str(data.get("answer") or "").strip()[:20]
                if not q or not ans:
                    return None
                return {
                    "query": q,
                    "owner": owner_of[m["memory_id"]],
                    "need": [m["memory_id"]],
                    "gold": ans,
                }

            with ThreadPoolExecutor(max_workers=args.workers) as pool_th:
                for fut in as_completed([pool_th.submit(gen_neg, m) for m in pool]):
                    r = fut.result()
                    if r:
                        tasks.append(r)

        elif args.mode == "crosslingual":
            # 跨语言：中文记忆 → 英文提问；检索命中与最终答案分别计分
            pool = rng.sample(mems, min(args.n, len(mems)))

            def gen_cross(m):
                try:
                    data = _json(
                        _text(
                            llm.invoke(
                                CROSSLINGUAL_GEN.format(content=m["content"][:150])
                            )
                        )
                    )
                except Exception:
                    data = {}
                q = str(data.get("question") or "").strip()[:120]
                ans = str(data.get("answer") or "").strip()[:80]
                if not q or not ans:
                    return None
                return {
                    "query": q,
                    "owner": owner_of[m["memory_id"]],
                    "need": [m["memory_id"]],
                    "gold": ans,
                }

            with ThreadPoolExecutor(max_workers=args.workers) as pool_th:
                for fut in as_completed([pool_th.submit(gen_cross, m) for m in pool]):
                    r = fut.result()
                    if r:
                        tasks.append(r)

        else:  # conflict
            ups = [
                m
                for m in mems
                if any(k in m["content"] for k in ("改成", "作废", "原来是", "现在已经", "调整"))
            ][: args.n]

            def gen_conf(m):
                try:
                    data = _json(_text(llm.invoke(CONFLICT_GEN.format(content=m["content"][:150]))))
                except Exception:
                    data = {}
                q = str(data.get("question") or "").strip()[:30]
                ans = str(data.get("answer") or "").strip()[:30]
                if not q or not ans:
                    return None
                return {
                    "query": q,
                    "owner": owner_of[m["memory_id"]],
                    "need": [m["memory_id"]],
                    "gold": ans,
                }

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(gen_conf, m) for m in ups]):
                    r = fut.result()
                    if r:
                        tasks.append(r)

        print("tasks=%d mode=%s" % (len(tasks), args.mode), flush=True)

        def work(t):
            with app.app_context():
                r = MemoryRetriever(digest_manager=dm)
                try:
                    # 与生产一致：gated_recall 现在按 assemble_max_items（12）取
                    ctx = r.retrieve_for_chat(
                        t["query"], t["owner"], top_k=12, max_chars=6000
                    )
                except Exception:
                    ctx = ""
                if args.format != "plain":
                    ctx = _format_lines(ctx or "", type_of, TYPE_LABEL, args.format)
                if args.annotate:
                    ctx = _annotate_updates(ctx or "")
                covered = sum(1 for mid in t["need"] if content.get(mid, "")[:40] in (ctx or ""))
                try:
                    ans = _text(
                        llm.invoke(ANSWER_PROMPT.format(ctx=(ctx or "（无）")[:3000], q=t["query"]))
                    ).strip()[:60]
                except Exception:
                    ans = ""
                try:
                    ok = _yes(
                        llm.invoke(
                            JUDGE_PROMPT.format(q=t["query"], gold=t["gold"], ans=ans or "（空）")
                        )
                    )
                except Exception:
                    ok = False
                return {
                    "query": t["query"],
                    "need_n": len(t["need"]),
                    "covered": covered,
                    "full_retrieval": covered == len(t["need"]),
                    "answer": ans,
                    "gold": t["gold"][:60],
                    "correct": ok,
                    "ctx_tokens": len((ctx or "")) // 2,
                }

        rows = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(work, t) for t in tasks]):
                rows.append(fut.result())

    n = max(len(rows), 1)
    summary = {
        "mode": args.mode,
        "n": len(rows),
        "retrieval_full": round(sum(1 for x in rows if x["full_retrieval"]) / n * 100, 1),
        "answer_correct": round(sum(1 for x in rows if x["correct"]) / n * 100, 1),
        "avg_ctx_chars": round(sum(x["ctx_tokens"] for x in rows) / n, 1),
        "samples": [
            {"q": r["query"], "gold": r["gold"], "ans": r["answer"], "ok": r["correct"]}
            for r in rows[:10]
        ],
        "rows": rows,
    }
    out = Path(args.out or OUT_DIR / ("qa_%s.json" % args.mode))
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("rows", "samples")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
