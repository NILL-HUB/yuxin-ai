"""针毡测试（Needle-in-a-Haystack）：规模下**架构召回能力**的直接度量。

## 为什么不用「合成语料 × 全量问法」

2026-11-12 实测：LLM 生成的 500 条「用户自述事实」在语义空间里天然塌缩——
每条平均有 219 条 `cos>0.75` 的近邻，而真实用户只有 1.1 条。即便改成「逐条按
不同主题生成 + 0.85 去重」，密度仍是 32.9：LLM 造不出真实用户的语义跨度
（身份级 / 项目级 / 生活杂事级混在一起）。在这种语料上测「target 是否在 top-12」，
测到的是语料性质，不是架构能力（top-12 的数学上限本就只有 5%）。

## 本脚本测什么

在 N 条**干草堆**记忆里埋 K 条**针**（高信息量、实体唯一的事实，如车牌号、
药名剂量、保单号、纪念日），然后只用针的问法测召回。针的密度天然极低，
所以：

- **命中率 = 架构能否在海量记忆中精确找回用户说过的事**，与干草堆密度无关；
- 可以做**规模曲线**（100 / 500 / 1000 条）——直接看出架构的规模上限；
- 可加**干扰针**（同字段、不同值，如「朋友的车牌」）测抗混淆能力。

判读：针召回率 ≥95% 即可认为该规模下架构可靠；随规模显著下滑则说明
候选池/rerank 需要按规模调参。

## 用法（容器内）

    PYTHONPATH=/app/api python scripts/memory_eval/eval_needle_in_haystack.py \
        --haystack 450 --needles 50 --domain niah.local

干草堆由 `build_corpus_diverse.py` 产出的普通记忆复用（若该账号已有记忆则直接扩展）。
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")

# 针的字段模板：每类都带**唯一标识符**（编号/型号/日期/数值），确保语义独特
NEEDLE_FIELDS = (
    "车牌号（省份简称+字母+5位）",
    "社保卡号后 8 位",
    "商业保险保单号",
    "家庭住址门牌号（小区名+楼栋+房号）",
    "宠物名与品种",
    "过敏药物名称",
    "长期服用药名与每日剂量",
    "孩子生日（年月日）",
    "结婚纪念日（年月日）",
    "银行卡尾号",
    "公司工号",
    "常用邮箱地址",
    "个人域名",
    "家里 Wi-Fi 名称",
    "快递柜取件码",
    "宽带账号",
    "最近一次体检的血红蛋白数值",
    "血型",
    "鞋码（欧码）",
    "眼镜度数（左右眼）",
    "每日咖啡因摄入上限（毫克）",
    "房贷利率与还款日",
    "租约到期日",
    "疫苗批号",
    "驾照档案编号",
    "护照号后 6 位",
    "公积金账号",
    "常用药品的规格（毫克/片）",
    "家里的车位编号",
    "公司门禁卡号后 4 位",
    "会员卡号（健身房）",
    "孩子的学校与班级",
    "常用快递收件人手机尾号",
    "家里的净水器滤芯型号",
    "汽车保养里程数（公里）",
    "电费户号",
    "燃气户号",
    "常用登机牌常旅客号",
    "医保卡号后 6 位",
    "家里的路由器型号",
)

NEEDLE_PROMPT = """请写 1 条**用户第一人称的自述事实**，字段必须是：{field}

要求：
1. 12–45 字，像真人对助手随口说的；
2. **必须包含具体的唯一值**（编号 / 型号 / 日期 / 数值），不能含糊；
3. 只讲这一个字段，不要夹带别的信息；
4. 不要出现真实姓名 / 完整身份证号 / 完整手机号。

只输出这一条文本（不要引号、不要解释）。
"""

QUERY_PROMPT = """下面是一条用户记忆：
{content}

请生成 3 个他以后**可能问**的问题，且**必须能被这条记忆回答**。
只输出 JSON：{{"direct":"...","colloquial":"...","followup":"...","prev":"..."}}
- direct：带记忆里的关键字（≤15 字）
- colloquial：口语化、不复述原文关键词（≤15 字）
- followup：依赖上一轮的追问（≤15 字），prev 是上一轮问题（≤12 字）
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
    ap.add_argument("--haystack", type=int, default=450, help="干草堆条数（普通日常记忆）")
    ap.add_argument("--needles", type=int, default=50, help="针的数量（唯一事实）")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--domain", default="niah.local")
    ap.add_argument("--skip-write", action="store_true", help="只生成问法并评测（复用已写数据）")
    ap.add_argument("--reset", action="store_true", help="评测前清空该账号的记忆（重复试跑用）")
    ap.add_argument(
        "--reuse-queries",
        action="store_true",
        help="复用已落盘的问法（严格对比：同一批问法，只改锚点/prompt 后重测）",
    )
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.model.memory_models import EventSource, MemoryEvent
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.llm_activity_probe import LLMActivityProbe
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        OUT_DIR.mkdir(parents=True, exist_ok=True)
        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        def _llm_text(prompt: str, timeout: int = 120) -> str:
            try:
                msg = LLMActivityProbe.invoke_with_probe(
                    llm, prompt, feature_key="niah", probe_interval=timeout
                )
                return str(getattr(msg, "content", msg) or "").strip()
            except Exception as exc:
                print("  llm_err=%s" % str(exc)[:80], flush=True)
                return ""

        email = f"niah@{args.domain}"
        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
        ).scalar()
        if not acc_id:
            acc = Account(
                id=uuid.uuid4(), name="针毡测试", username="niah", email=email, status="active"
            )
            db.session.add(acc)
            db.session.commit()
            acc_id = str(acc.id)
        owner_key = MemoryOwnerKey.for_user(acc_id)
        print("account=%s" % email, flush=True)

        if args.reset:
            db.session.execute(
                text(
                    "DELETE FROM user_memory_question_embedding_1536 WHERE owner_account_id=:o"
                ),
                {"o": acc_id},
            )
            db.session.execute(
                text("DELETE FROM user_memory_embedding_1536 WHERE owner_account_id=:o"),
                {"o": acc_id},
            )
            db.session.execute(
                text("DELETE FROM user_memory WHERE owner_account_id=:o"), {"o": acc_id}
            )
            db.session.commit()
            drv0 = app.extensions.get("neo4j")
            with drv0.session() as s0:
                s0.run("MATCH (n) WHERE n.user_id=$u DETACH DELETE n", {"u": acc_id})
            print("reset=done", flush=True)

        # ── 1) 生成针（落盘复用：--skip-write 时若重新生成会与已写入的文本对不上）──
        needles_path = OUT_DIR / f"{args.domain}_needles.json"
        if needles_path.exists():
            needles = [
                (int(n["idx"]), str(n["field"]), str(n["content"]))
                for n in json.loads(needles_path.read_text(encoding="utf-8"))
            ]
            print("reused_needles=%d" % len(needles), flush=True)
        needle_fields = [NEEDLE_FIELDS[i % len(NEEDLE_FIELDS)] for i in range(args.needles)]

        def gen_needle(idx_field):
            idx, field = idx_field
            raw = _llm_text(NEEDLE_PROMPT.format(field=field), 90)
            line = (raw.splitlines()[0].strip() if raw else "").strip("「」\"'“”")
            return idx, field, line

        needles: list[tuple[int, str, str]] = locals().get("needles") or []
        if not needles:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed(
                    [pool.submit(gen_needle, (i, f)) for i, f in enumerate(needle_fields)]
                ):
                    idx, field, line = fut.result()
                    if 12 <= len(line) <= 90:
                        needles.append((idx, field, line))
            needles.sort()
            needles_path.write_text(
                json.dumps(
                    [{"idx": i, "field": f, "content": c} for i, f, c in needles],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        print("needles=%d" % len(needles), flush=True)

        # ── 2) 干草堆（普通日常记忆，复用 diverse 语料或现生成）──
        hay_path = OUT_DIR / f"{args.domain}_haystack.json"
        haystack: list[str] = []
        if hay_path.exists():
            haystack = json.loads(hay_path.read_text(encoding="utf-8"))
        if len(haystack) < args.haystack:
            # 干草堆优先用**同质日常语料**（更能压测「同质噪声中找回独特事实」）：
            # diverse 的 100 条 + scale 的 425 条合并取前 N 条。
            pool: list[str] = []
            for name in ("diverse.local_facts.jsonl", "scale.local_facts.jsonl"):
                fp = OUT_DIR / name
                if fp.exists():
                    for line in fp.read_text(encoding="utf-8").splitlines():
                        if line.strip():
                            pool.append(json.loads(line)["content"])
        # 计数截断必须在 if 之外：否则缓存文件条数多于本次要求时
        # （如复用 450 条缓存、本次只要 100 条）会**静默沿用全量**。
        haystack = haystack[: args.haystack]
        hay_path.write_text(json.dumps(haystack, ensure_ascii=False), encoding="utf-8")
        print("haystack=%d" % len(haystack), flush=True)

        # ── 3) 写入（真实路径；针与干草堆同批并发）──
        written_pairs: list[tuple[str, str]] = []
        if not args.skip_write:
            db.session.remove()

            def write(sentence: str):
                with app.app_context():
                    try:
                        svc = a._get_service(MemoryWriteService)
                        event = MemoryEvent(
                            user_id=acc_id,
                            session_id="niah",
                            content=sentence,
                            source=EventSource.USER_MESSAGE,
                            metadata={"source": "niah", "query": sentence},
                        )
                        res = svc._write_full(
                            event,
                            None,
                            owner_key=owner_key,
                            salience_score=0.6,
                            salience_source="niah",
                        )
                        mid = (res or {}).get("projection_id") or (res or {}).get("memory_id")
                        # 返回 (原文, mid)：`_write_full` 落库的是**提炼后的要点**，
                        # 与写入时的原文不同，不能回头用原文去 DB 里捞行（会 0 命中）。
                        return (sentence, str(mid or ""))
                    except Exception as exc:
                        return (sentence, "error:%s" % str(exc)[:80])

            payload = [n[2] for n in needles] + haystack
            import time as _time

            t0 = _time.perf_counter()
            ok = 0
            errs = []
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(write, s) for s in payload]):
                    sentence, mid = fut.result()
                    written_pairs.append((sentence, mid))
                    if mid and not mid.startswith("error"):
                        ok += 1
                    else:
                        errs.append(mid)
            wall = _time.perf_counter() - t0
            print(
                "written=%d errors=%d wall=%.0fs throughput=%.1f/min"
                % (ok, len(errs), wall, (ok / wall * 60) if wall else 0),
                flush=True,
            )
            if errs:
                print("  sample_err=%s" % str(errs[0])[:90], flush=True)
            map_path = OUT_DIR / f"{args.domain}_needle_map.json"
            map_path.write_text(
                json.dumps(written_pairs, ensure_ascii=False), encoding="utf-8"
            )
            print("needle_map=%s" % map_path, flush=True)

        # ── 4) 用「针」的问法评测：命中率就是架构的精确召回能力 ──
        map_path = OUT_DIR / f"{args.domain}_needle_map.json"
        if not written_pairs and map_path.exists():
            written_pairs = [tuple(x) for x in json.loads(map_path.read_text(encoding="utf-8"))]
            print("reused_map=%d" % len(written_pairs), flush=True)
        rows = db.session.execute(
            text(
                """SELECT id::text, content FROM user_memory
                   WHERE owner_account_id=:o AND status='active'"""
            ),
            {"o": acc_id},
        ).fetchall()
        content_by_id = {r[0]: str(r[1] or "") for r in rows}
        # 针的 id 用**写入时记录的映射**（DB content 是摘要，无法用原文反查）
        needle_texts = {n[2] for n in needles}
        raw_mids = [mid for sentence, mid in written_pairs if sentence in needle_texts and mid]
        # `_write_full` 的 projection_id 是 PG 行 id、memory_id 是图节点 id，
        # 统一解析成 PG 行 id（与问法表的 FK 同一口径）。
        # 命中判定必须同时认 **PG 行 id 与图节点 id**：retrieve 返回的 memory_id
        # 已被归一为 node_id，而 DB 侧是 PG id（两者不同空间）。
        needle_pairs: list[tuple[str, str]] = []
        for mid in raw_mids:
            row = db.session.execute(
                text(
                    """SELECT id::text, coalesce(embedding_node_id, '') FROM user_memory
                       WHERE owner_account_id=:o
                         AND (id::text = :m OR embedding_node_id = :m) LIMIT 1"""
                ),
                {"o": acc_id, "m": str(mid)},
            ).fetchone()
            if row and row[0] in content_by_id:
                needle_pairs.append((row[0], str(row[1] or "")))
        needle_ids = [p[0] for p in needle_pairs]
        node_by_id = dict(needle_pairs)
        print("needle_rows=%d total_rows=%d" % (len(needle_ids), len(content_by_id)), flush=True)

        qpath = OUT_DIR / f"{args.domain}_needle_queries.json"
        reused_items = None
        if args.reuse_queries and qpath.exists():
            reused_items = json.loads(qpath.read_text(encoding="utf-8"))
            print("reused_queries=%d" % len(reused_items), flush=True)

        def gen_q(mid: str):
            content = content_by_id[mid]
            data = _json(_llm_text(QUERY_PROMPT.format(content=content[:180]), 90), "{") or {}
            out = []
            base = {
                "owner": acc_id,
                "memory_id": mid,
                "node_id": node_by_id.get(mid, ""),
                "type": "episode",
            }
            for kind in ("direct", "colloquial"):
                q = str(data.get(kind) or "").strip()[:40]
                if q:
                    out.append({**base, "kind": kind, "query": q, "history": []})
            q = str(data.get("followup") or "").strip()[:40]
            prev = str(data.get("prev") or "").strip()[:30]
            if q and prev:
                out.append({**base, "kind": "followup", "query": q, "history": [prev]})
            return out

        if reused_items is not None:
            items = reused_items
        else:
            items = []
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(gen_q, mid) for mid in needle_ids]):
                    items.extend(fut.result())
        from collections import Counter

        print(
            "needle_queries=%d %s" % (len(items), dict(Counter(x["kind"] for x in items))),
            flush=True,
        )
        if reused_items is None:
            qpath.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

        # ── 5) 召回（串行，避免改写池/rerank 限流污染度量）──
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever

        dm = a._get_service(DigestManager)
        r = MemoryRetriever(digest_manager=dm)

        # 逐条记录 target 在两个关键节点的位置（定量归因用）：
        #   pool_rank = 进入 rerank 前在候选池的排名（None = 没进候选池）
        #   rr         = rerank 后 target 的分数（None = 没参与 rerank）
        probe: dict = {"targets": set(), "pool_rank": None, "rr": None, "after_rank": None}
        _orig_rerank = r._maybe_rerank

        def _wrapped_rerank(q, results, owner_key=""):
            tgt = probe["targets"]
            pos = [i for i, x in enumerate(results) if str(x.memory_id) in tgt]
            if pos and probe["pool_rank"] is None:
                probe["pool_rank"] = pos[0]
            out = _orig_rerank(q, results, owner_key)
            pos2 = [i for i, x in enumerate(out) if str(x.memory_id) in tgt]
            if pos2:
                probe["after_rank"] = pos2[0]
                if probe["rr"] is None:
                    for x in out:
                        if str(x.memory_id) in tgt:
                            probe["rr"] = round(
                                float((getattr(x, "metadata", None) or {}).get("rerank_score") or 0), 4
                            )
                            break
            return out

        r._maybe_rerank = _wrapped_rerank
        by_kind: dict[str, list[float]] = {}
        hits_12 = hits_5 = 0
        latencies = []
        for it in items:
            import time as _t
            probe.update(
                targets={str(it["memory_id"])}
                | ({str(it["node_id"])} if it.get("node_id") else set()),
                pool_rank=None,
                rr=None,
                after_rank=None,
            )

            p = MemoryRecallPolicy.build(it["query"], it["owner"])
            opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(p.views))
            t0 = _t.perf_counter()
            res = r.retrieve(
                it["query"],
                it["owner"],
                opts,
                plan=p,
                extra_queries=r._coref_queries(it["query"], it["history"]),
            )
            latencies.append((_t.perf_counter() - t0) * 1000)
            ids = [str(x.memory_id) for x in res]
            targets = {str(it["memory_id"])}
            if it.get("node_id"):
                targets.add(str(it["node_id"]))
            positions = [i for i, x in enumerate(ids) if x in targets]
            hit = bool(positions)
            by_kind.setdefault(it["kind"], []).append(1.0 if hit else 0.0)
            if hit:
                hits_12 += 1
                if min(positions) < 5:
                    hits_5 += 1
            print(
                "  %-10s %-8s pool=%-5s rr=%-7s %s"
                % (
                    it["kind"],
                    "HIT" if hit else "MISS",
                    probe["pool_rank"] if probe["pool_rank"] is not None else "-",
                    probe["rr"] if probe["rr"] is not None else "-",
                    it["query"][:22],
                ),
                flush=True,
            )

        print("", flush=True)
        for k, vals in by_kind.items():
            print(
                "%-11s n=%d hit_rate=%.1f%%"
                % (k, len(vals), sum(vals) / len(vals) * 100),
                flush=True,
            )
        total = len(items) or 1
        print(
            "OVERALL needle_hit@12=%.1f%%  hit@5=%.1f%%  latency p50=%.0fms"
            % (hits_12 / total * 100, hits_5 / total * 100, statistics.median(latencies or [0])),
            flush=True,
        )
        print(
            "haystack=%d needles=%d（判读：≥95%% 该规模可靠；显著下滑则候选池/rerank 需按规模调参）"
            % (len(haystack), len(needle_ids)),
            flush=True,
        )
        print("queries_file=%s" % qpath, flush=True)


if __name__ == "__main__":
    main()
