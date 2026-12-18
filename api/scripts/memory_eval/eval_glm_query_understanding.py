"""记忆查询理解能力专项评测（2026-12-19）。

绑定任务（公共 AI feature ``memory_query_rewrite``）：
1. 跨语言翻译 translate_to_chinese（英文/混合语言查询 → 中文检索查询）
2. 多轮指代消解 resolve（history + 本轮追问 → 自包含检索问题）
3. 弱命中查询改写 rewrite（口语问句 → 完整检索查询）

直接调用**相同的 prompt / model / _normalize**（与 MemoryQueryRewriter 生产实现一致），
统计：
- 原始模型成功/异常/空输出/无效（与原句相同）率；
- 生产超时预算（读取 QueryRewriteConfig.timeout_seconds）内可用率；
- 关键实体（引号内名称、编号、检查锚点）保留率；
- 独立 judge 语义保真/不编造判定（默认走 ``memory_entity_extraction`` 绑定模型；
  ``--judge-provider/--judge-model`` 可指定非候选模型，避免同模型自评）；
- 延迟 p50/p95/max；
- 下游真实检索 retrieval_full（跨语言/追问，workers=4）。

历史：首轮用于评测 GLM-4-9B（迁移 e4c5d6e7f8a9）；2026-12-19 回绑 DeepSeek
（迁移 c4f2a7d9e1b3）后用同一脚本重测，--out 区分结果文件。
"""
from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
TIMEOUT_SECONDS = 2.5

_PUNCT_RE = re.compile(r"[\s？?。.，,、:：；;!！\"'“”‘’《》「」『』（）()【】\[\]]+")
_QUOTE_RE = re.compile(r"[「《“\"]([^」》”\"]+)[」》”\"]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_DIGIT_RE = re.compile(r"\d+")

TRANS_JUDGE = """原英文问题：{orig}
中文翻译：{out}
判断中文翻译是否准确传达原问题含义、保留原句全部专有名词/数字/编号，且没有新增原句没有的具体事实。
只输出 JSON：{{"ok": true 或 false, "reason": "不超过20字"}}"""

REWRITE_JUDGE = """原始用户提问：{orig}
改写后的检索查询：{out}
判断改写是否保持原题意图、没有新增原句没有的具体事实、没有丢掉关键对象/时间/地点，适合用于检索中文长期记忆。
只输出 JSON：{{"ok": true 或 false, "reason": "不超过20字"}}"""

COREF_JUDGE = """最近对话：{hist}
本轮追问：{q}
消解结果：{out}
判断消解结果是否把追问里的指代/省略补成了对话中确实存在的正确对象（允许合理简称），
保留本轮追问的意图，且没有编造对话里不存在的事实。
只输出 JSON：{{"ok": true 或 false, "reason": "不超过20字"}}"""


def _norm(text: str) -> str:
    return _PUNCT_RE.sub("", str(text or "")).lower()


def _chunks(text: str) -> list[str]:
    out = []
    for m in _QUOTE_RE.finditer(str(text or "")):
        s = m.group(1).strip()
        if s:
            out.append(s)
    return out


def _expected_anchors(fact: dict, text: str) -> list[str]:
    anchors = _chunks(text)
    check = str(fact.get("check") or "")
    if check and check in str(text or ""):
        anchors.append(check)
    # 去重且忽略过短/纯泛化词
    out = []
    for a in anchors:
        a = a.strip()
        if len(a) >= 2 and a not in out:
            out.append(a)
    return out


def _anchor_preserved(anchor: str, output: str) -> bool:
    a_norm = _norm(anchor)
    out_norm = _norm(output)
    if a_norm and a_norm in out_norm:
        return True
    # 容忍括号内容被去掉：如 Deep Work（第8卷笔记）→ Deep Work
    primary = re.split(r"[（(]", anchor, 1)[0].strip()
    p_norm = _norm(primary)
    return bool(len(p_norm) >= 4 and p_norm in out_norm)


def _json_ok(raw: str) -> tuple[bool, str]:
    text = str(raw or "").strip()
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e <= s:
        return False, "judge_no_json"
    try:
        data = json.loads(text[s : e + 1])
    except Exception:
        return False, "judge_json_error"
    return bool(data.get("ok")), str(data.get("reason") or "")[:40]


def _pick_stratified(landed: list[dict], predicate, n: int, rng: random.Random) -> list[dict]:
    pool = [f for f in landed if predicate(f)]
    # 按 fact key 前缀分层，避免全部落在同一模板
    groups: dict[str, list[dict]] = defaultdict(list)
    for f in pool:
        groups[str(f["key"]).split("_")[0]].append(f)
    keys = sorted(groups)
    picked: list[dict] = []
    idx = {k: 0 for k in keys}
    for k in keys:
        rng.shuffle(groups[k])
    while len(picked) < min(n, len(pool)):
        progressed = False
        for k in keys:
            if idx[k] < len(groups[k]) and len(picked) < min(n, len(pool)):
                picked.append(groups[k][idx[k]])
                idx[k] += 1
                progressed = True
        if not progressed:
            break
    return picked


def _raw_call(llm, prompt: str) -> dict:
    if not prompt:
        return {"raw": "", "ms": 0.0, "error": "empty_prompt"}
    t0 = time.perf_counter()
    try:
        msg = llm.invoke(prompt)
        raw = str(getattr(msg, "content", msg) or "")
        return {"raw": raw, "ms": (time.perf_counter() - t0) * 1000.0, "error": None}
    except Exception as exc:
        return {
            "raw": "",
            "ms": (time.perf_counter() - t0) * 1000.0,
            "error": f"{type(exc).__name__}: {str(exc)[:120]}",
        }


_JUDGE_LOCAL = threading.local()
_JUDGE_PROVIDER = ""
_JUDGE_MODEL = ""


def _get_judge_llm():
    llm = getattr(_JUDGE_LOCAL, "llm", None)
    if llm is None:
        from internal.service.language_model_service import LanguageModelService

        if _JUDGE_PROVIDER and _JUDGE_MODEL:
            from types import SimpleNamespace

            llm = LanguageModelService._instantiate_model_from_pool_config(
                SimpleNamespace(provider=_JUDGE_PROVIDER, model_name=_JUDGE_MODEL)
            )
        else:
            llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        _JUDGE_LOCAL.llm = llm
    return llm


def _judge_one(llm, prompt: str) -> tuple[bool, str]:
    try:
        with app.app_context():
            msg = _get_judge_llm().invoke(prompt)
        return _json_ok(str(getattr(msg, "content", msg) or ""))
    except Exception as exc:
        return False, f"judge_error:{type(exc).__name__}"


def _summarize(rows: list[dict]) -> dict:
    n = max(len(rows), 1)
    lat = sorted(r["latency_ms"] for r in rows)
    p50 = lat[min(n - 1, int(0.50 * n))]
    p95 = lat[min(n - 1, max(0, int(0.95 * n) - 1))]
    valid = [r for r in rows if r["valid"]]
    anchor_rows = [r for r in rows if r["anchors"]]
    anchor_hits = sum(1 for r in anchor_rows if r["anchors_preserved"])
    judged = [r for r in rows if r.get("judge_ok") is not None]
    reason = Counter(r["failure_kind"] for r in rows if not r["production_usable"])
    return {
        "n": n,
        "raw_error": sum(1 for r in rows if r["raw_error"]),
        "raw_empty": sum(1 for r in rows if not r["raw"].strip() and not r["raw_error"]),
        "normalized_valid": len(valid),
        "normalized_valid_rate": round(len(valid) / n * 100, 1),
        "production_usable": sum(1 for r in rows if r["production_usable"]),
        "production_usable_rate": round(
            sum(1 for r in rows if r["production_usable"]) / n * 100, 1
        ),
        "timeout_over_budget": sum(1 for r in rows if r["latency_ms"] > TIMEOUT_SECONDS * 1000),
        "anchor_checked": len(anchor_rows),
        "anchor_preserved": anchor_hits,
        "anchor_preserved_rate": round(anchor_hits / max(len(anchor_rows), 1) * 100, 1),
        "judge_ok": sum(1 for r in judged if r["judge_ok"]),
        "judge_ok_rate": round(
            sum(1 for r in judged if r["judge_ok"]) / max(len(judged), 1) * 100, 1
        ) if judged else None,
        "failure_kinds": dict(reason),
        "latency_ms": {
            "mean": round(statistics.mean(lat), 1),
            "p50": round(p50, 1),
            "p95": round(p95, 1),
            "max": round(max(lat), 1),
        },
        "failures": [
            {
                "q": r["query"][:120], "history": r.get("history"),
                "anchors": r["anchors"], "raw": r["raw"][:220],
                "out": r["out"], "latency_ms": round(r["latency_ms"], 1),
                "failure_kind": r["failure_kind"],
                "judge_reason": r.get("judge_reason"),
                "raw_error": r["raw_error"],
            }
            for r in rows
            if not r["production_usable"] or (r.get("judge_ok") is False)
        ][:8],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100, help="每类采样条数")
    ap.add_argument("--downstream-n", type=int, default=60)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--judge-workers", type=int, default=6)
    ap.add_argument("--corpus", default=str(OUT_DIR / "memopt_corpus.json"))
    ap.add_argument("--out", default=str(OUT_DIR / "glm_query_understanding_eval.json"))
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--judge-provider", default="", help="独立 judge 模型 provider（留空则用 memory_entity_extraction 绑定）")
    ap.add_argument("--judge-model", default="", help="独立 judge 模型名（与 judge-provider 成对）")
    args = ap.parse_args()

    corpus = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    landed = corpus["landed"]
    owner_key = corpus["owner_key"]

    # 选样
    rng = random.Random(20261219)
    cross = _pick_stratified(landed, lambda f: "crosslingual" in (f.get("queries") or {}), args.n, rng)
    follow = _pick_stratified(landed, lambda f: "followup" in (f.get("queries") or {}), args.n, rng)
    rewrite = _pick_stratified(landed, lambda f: "colloquial" in (f.get("queries") or {}), args.n, rng)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.config.memory_settings import settings as _memory_settings
        from internal.service.language_model_service import LanguageModelService
        from internal.service.prompt_sync_service import PromptSyncService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.query_rewriter import MemoryQueryRewriter
        from internal.service.memory.retriever import MemoryRetriever

        global TIMEOUT_SECONDS, _JUDGE_PROVIDER, _JUDGE_MODEL
        TIMEOUT_SECONDS = float(
            getattr(_memory_settings.query_rewrite, "timeout_seconds", 10.0) or 10.0
        )
        _JUDGE_PROVIDER = str(args.judge_provider or "").strip()
        _JUDGE_MODEL = str(args.judge_model or "").strip()
        glm = LanguageModelService.get_feature_model("memory_query_rewrite")
        try:
            bound_model = str(
                LanguageModelService.get_feature_credentials("memory_query_rewrite").get("model")
                or ""
            )
        except Exception:
            bound_model = ""
        judge_label = (
            f"{_JUDGE_PROVIDER}:{_JUDGE_MODEL}"
            if _JUDGE_PROVIDER and _JUDGE_MODEL
            else str(
                LanguageModelService.get_feature_credentials("memory_entity_extraction").get("model")
                or "memory_entity_extraction"
            )
        )
        print(
            "eval_bound_model=%s timeout=%ss judge=%s"
            % (bound_model or "unknown", TIMEOUT_SECONDS, judge_label),
            flush=True,
        )
        judge_llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        dm = a._get_service(DigestManager)
        rw = MemoryQueryRewriter()

        # ---------- 1. 直连 GLM 质量/延迟评测（串行，排除并发排队影响） ----------
        def eval_cross(f: dict) -> dict:
            qi = f["queries"]["crosslingual"]
            query = str(qi["q"])
            prompt = PromptSyncService.get_prompt(
                "memory_crosslingual", query=query[:120]
            )
            r = _raw_call(glm, prompt or "")
            out = rw._normalize(r["raw"], query) or ""
            anchors = _expected_anchors(f, query)
            valid = bool(out and _CJK_RE.search(out))
            if not r["error"] and not r["raw"].strip():
                kind = "empty_output"
            elif r["error"]:
                kind = "model_error"
            elif not out:
                kind = "invalid_or_unchanged"
            elif not valid:
                kind = "no_chinese"
            elif anchors and not all(_anchor_preserved(x, out) for x in anchors):
                kind = "anchor_lost"
            elif r["ms"] > TIMEOUT_SECONDS * 1000:
                kind = "timeout_over_budget"
            else:
                kind = "ok"
            return {
                "task": "crosslingual", "key": f["key"], "query": query,
                "out": out, "anchors": anchors,
                "anchors_preserved": bool(anchors and all(_anchor_preserved(x, out) for x in anchors)),
                "raw": r["raw"], "raw_error": r["error"], "latency_ms": r["ms"],
                "valid": valid, "production_usable": kind == "ok",
                "failure_kind": kind, "judge_ok": None, "judge_reason": "",
            }

        def eval_follow(f: dict) -> dict:
            qi = f["queries"]["followup"]
            query = str(qi["q"])
            hist = str(qi.get("hist") or "")
            history = [hist] if hist else []
            prompt = PromptSyncService.get_prompt(
                "memory_coreference",
                history=" / ".join(history[-6:])[:400],
                query=query[:120],
            )
            r = _raw_call(glm, prompt or "")
            out = rw._normalize(r["raw"], query) or ""
            anchors = _expected_anchors(f, hist)
            valid = bool(out)
            if r["error"]:
                kind = "model_error"
            elif not r["raw"].strip():
                kind = "empty_output"
            elif not out:
                kind = "invalid_or_unchanged"
            elif anchors and not all(_anchor_preserved(x, out) for x in anchors):
                kind = "anchor_lost"
            elif r["ms"] > TIMEOUT_SECONDS * 1000:
                kind = "timeout_over_budget"
            else:
                kind = "ok"
            return {
                "task": "coref", "key": f["key"], "query": query, "history": hist,
                "out": out, "anchors": anchors,
                "anchors_preserved": bool(anchors and all(_anchor_preserved(x, out) for x in anchors)),
                "raw": r["raw"], "raw_error": r["error"], "latency_ms": r["ms"],
                "valid": valid, "production_usable": kind == "ok",
                "failure_kind": kind, "judge_ok": None, "judge_reason": "",
            }

        def eval_rewrite(f: dict) -> dict:
            qi = f["queries"]["colloquial"]
            query = str(qi["q"])
            prompt = rw._build_prompt(query[:120])
            r = _raw_call(glm, prompt or "")
            out = rw._normalize(r["raw"], query) or ""
            anchors = _expected_anchors(f, query)
            orig_digits = set(_DIGIT_RE.findall(query))
            out_digits = set(_DIGIT_RE.findall(out))
            invented_digits = sorted(out_digits - orig_digits)
            valid = bool(out)
            if r["error"]:
                kind = "model_error"
            elif not r["raw"].strip():
                kind = "empty_output"
            elif not out:
                kind = "invalid_or_unchanged"
            elif anchors and not all(_anchor_preserved(x, out) for x in anchors):
                kind = "anchor_lost"
            elif invented_digits:
                kind = "invented_number"
            elif r["ms"] > TIMEOUT_SECONDS * 1000:
                kind = "timeout_over_budget"
            else:
                kind = "ok"
            return {
                "task": "rewrite", "key": f["key"], "query": query,
                "out": out, "anchors": anchors,
                "anchors_preserved": bool(anchors and all(_anchor_preserved(x, out) for x in anchors)),
                "raw": r["raw"], "raw_error": r["error"], "latency_ms": r["ms"],
                "valid": valid, "production_usable": kind == "ok",
                "failure_kind": kind, "judge_ok": None, "judge_reason": "",
                "invented_digits": invented_digits,
            }

        print("direct_eval_start", flush=True)
        cross_rows = [eval_cross(f) for f in cross]
        print("cross_done", len(cross_rows), flush=True)
        follow_rows = [eval_follow(f) for f in follow]
        print("follow_done", len(follow_rows), flush=True)
        rewrite_rows = [eval_rewrite(f) for f in rewrite]
        print("rewrite_done", len(rewrite_rows), flush=True)

        # ---------- 2. 语义 judge（默认 memory_entity_extraction；可用 --judge-* 指定独立模型） ----------
        if not args.no_judge:
            def judge_cross(row: dict) -> None:
                if not row["valid"]:
                    row["judge_ok"] = False
                    row["judge_reason"] = "invalid_output"
                    return
                ok, reason = _judge_one(
                    judge_llm,
                    TRANS_JUDGE.format(orig=row["query"], out=row["out"]),
                )
                row["judge_ok"], row["judge_reason"] = ok, reason

            def judge_follow(row: dict) -> None:
                if not row["valid"]:
                    row["judge_ok"] = False
                    row["judge_reason"] = "invalid_output"
                    return
                ok, reason = _judge_one(
                    judge_llm,
                    COREF_JUDGE.format(
                        hist=row.get("history", ""), q=row["query"], out=row["out"]
                    ),
                )
                row["judge_ok"], row["judge_reason"] = ok, reason

            def judge_rewrite(row: dict) -> None:
                if not row["valid"]:
                    row["judge_ok"] = False
                    row["judge_reason"] = "invalid_output"
                    return
                ok, reason = _judge_one(
                    judge_llm,
                    REWRITE_JUDGE.format(orig=row["query"], out=row["out"]),
                )
                row["judge_ok"], row["judge_reason"] = ok, reason

            for label, rows, fn in (
                ("cross", cross_rows, judge_cross),
                ("follow", follow_rows, judge_follow),
                ("rewrite", rewrite_rows, judge_rewrite),
            ):
                with ThreadPoolExecutor(max_workers=args.judge_workers) as pool:
                    futs = [pool.submit(fn, r) for r in rows]
                    for fut in as_completed(futs):
                        fut.result()
                print(f"judge_{label}_done", flush=True)

        # ---------- 3. 下游真实检索（workers 并发，验证生产路径/预算） ----------
        def downstream_cross(f: dict) -> dict:
            qi = f["queries"]["crosslingual"]
            q = str(qi["q"])
            with app.app_context():
                st = {}
                t0 = time.perf_counter()
                try:
                    ctx = MemoryRetriever(digest_manager=dm).retrieve_for_chat(
                        q, owner_key, top_k=20, max_chars=6000, status=st
                    ) or ""
                    err = None
                except Exception as exc:
                    ctx = ""
                    err = f"{type(exc).__name__}: {str(exc)[:100]}"
                return {
                    "task": "crosslingual_downstream", "key": f["key"], "query": q,
                    "covered": bool(f["check"] in ctx), "lines": len([x for x in ctx.splitlines() if x.strip()]),
                    "ms": (time.perf_counter() - t0) * 1000.0, "error": err,
                }

        def downstream_follow(f: dict) -> dict:
            qi = f["queries"]["followup"]
            q = str(qi["q"])
            hist = [str(qi.get("hist") or "")] if qi.get("hist") else []
            with app.app_context():
                t0 = time.perf_counter()
                try:
                    ctx = MemoryRetriever(digest_manager=dm).retrieve_for_chat(
                        q, owner_key, top_k=20, max_chars=6000, history=hist
                    ) or ""
                    err = None
                except Exception as exc:
                    ctx = ""
                    err = f"{type(exc).__name__}: {str(exc)[:100]}"
                return {
                    "task": "followup_downstream", "key": f["key"], "query": q,
                    "covered": bool(f["check"] in ctx), "lines": len([x for x in ctx.splitlines() if x.strip()]),
                    "ms": (time.perf_counter() - t0) * 1000.0, "error": err,
                }

        ds_cross = cross[: args.downstream_n]
        ds_follow = follow[: args.downstream_n]
        print("downstream_start", len(ds_cross), len(ds_follow), flush=True)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            cs = list(pool.map(downstream_cross, ds_cross))
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            fl = list(pool.map(downstream_follow, ds_follow))
        print("downstream_done", flush=True)

    def _ds_summary(rows: list[dict]) -> dict:
        n = max(len(rows), 1)
        ms = sorted(r["ms"] for r in rows)
        return {
            "n": len(rows),
            "retrieval_full": round(sum(1 for r in rows if r["covered"]) / n * 100, 1),
            "errors": [r["error"] for r in rows if r["error"]][:5],
            "latency_ms": {
                "mean": round(statistics.mean(ms), 1),
                "p50": round(ms[min(n - 1, int(0.5 * n))], 1),
                "p95": round(ms[min(n - 1, max(0, int(0.95 * n) - 1))], 1),
                "max": round(ms[-1], 1),
            },
        }

    summary = {
        "config": {
            "n_per_task": args.n, "downstream_n": args.downstream_n,
            "timeout_seconds": TIMEOUT_SECONDS, "bound_model": bound_model or "unknown",
            "judge_model": judge_label,
            "feature_key": "memory_query_rewrite",
        },
        "crosslingual_translate": _summarize(cross_rows),
        "coreference_resolve": _summarize(follow_rows),
        "query_rewrite": _summarize(rewrite_rows),
        "downstream_crosslingual": _ds_summary(cs),
        "downstream_followup": _ds_summary(fl),
        "rows": {
            "crosslingual": cross_rows,
            "coref": follow_rows,
            "rewrite": rewrite_rows,
            "downstream_cross": cs,
            "downstream_follow": fl,
        },
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    public = {k: v for k, v in summary.items() if k != "rows"}
    print(json.dumps(public, ensure_ascii=False, indent=2), flush=True)
    print("saved:", args.out, flush=True)


if __name__ == "__main__":
    main()
