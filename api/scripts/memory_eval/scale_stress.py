"""规模压测：单个用户 300 条记忆时，召回率还站得住吗。

为什么需要（2026-11-08）：现有评估集的「最难」用户只有 14 条可召回记忆，而真实账号
里有 154 条的；候选池是 ``top_k × 8 = 40``、rerank 40 条——记忆量上去以后
recall@40 会不会掉，此前完全没测过。本脚本造一个 300 条记忆的账号，用同一套
生成/落库/问法流程测一遍，作为「基准能不能代表真实用户」的答案。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/scale_stress.py --memories 300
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
EMAIL = "synth_scale@synth.local"

GEN_PROMPT = """生成 {n} 条**互不重复**的虚拟用户记忆（第一人称、自包含、15–60 字），
类型混合：偏好 4 成、身份 2 成、习惯 2 成、目标 1 成、事件 1 成。
主题要分散（工作/饮食/健康/出行/家庭/宠物/理财/数码/阅读/运动/社交/旅行/家居/育儿），
不要出现真实姓名/电话/住址。只输出 JSON 数组，每项 {{"type":"preference","text":"..."}}。
序号范围 {start}–{end}，不要与已有内容重复。"""

QUERY_PROMPT = """为下面每条记忆生成 1 个该用户以后可能问的问题（15 字以内、口语化、
**不要直接复述原文关键词**）。只输出 JSON 数组，与输入一一对应，每项是一个字符串。

{items}"""

EXCLUDE = re.compile(r"手机号|联系方式|电话|住址|身份证|密码|口令|密钥|验证码")
_TYPES = ("preference", "identity", "habit", "goal", "episode")


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _parse(raw: str, opener: str):
    raw = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    s, e = raw.find(opener), raw.rfind("]" if opener == "[" else "}")
    if s < 0 or e <= s:
        return []
    try:
        return json.loads(raw[s : e + 1])
    except Exception:
        return []


def _keywords(content: str) -> list[str]:
    parts = re.split(r"[，。；、,.;:：！!？?\s（）()\[\]【】\"'“”‘’]+", content)
    return [p.strip()[:12] for p in parts if len(p.strip()) >= 4][:4]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--memories", type=int, default=300)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR / "scale_stress.json"))
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.ledger_writer import LedgerWriter
        from internal.service.memory.retriever import MemoryRetriever
        from sqlalchemy import text

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        # 1) 账号
        row = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": EMAIL}
        ).fetchone()
        if row is None:
            acc = Account(
                id=uuid.uuid4(),
                name="synth_scale",
                username="synth_scale",
                email=EMAIL,
                status="active",
            )
            db.session.add(acc)
            db.session.commit()
            owner_id = str(acc.id)
        else:
            owner_id = row[0]
        owner_key = MemoryOwnerKey.for_user(owner_id)
        print(f"owner={owner_id}", flush=True)

        # 2) 生成记忆（分批并发）
        batch = 30
        chunks = [(i, min(i + batch, args.memories)) for i in range(0, args.memories, batch)]
        mems: list[dict] = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [
                pool.submit(
                    lambda s, e: _parse(
                        _text_of(
                            llm.invoke(GEN_PROMPT.format(n=e - s, start=s, end=e))
                        ),
                        "[",
                    ),
                    s,
                    e,
                )
                for s, e in chunks
            ]
            for f in as_completed(futs):
                for item in f.result() or []:
                    if not isinstance(item, dict):
                        continue
                    t = str(item.get("type") or "")
                    c = str(item.get("text") or "").strip()
                    if t in _TYPES and 15 <= len(c) <= 80 and not EXCLUDE.search(c):
                        mems.append({"type": t, "text": c})
        print(f"generated={len(mems)}", flush=True)

        # 3) 落库（真实写入路径）
        lw = a._get_service(LedgerWriter)

        def write_one(mem: dict) -> bool:
            try:
                return bool(
                    lw.write_agent_curated(
                        owner_key=owner_key, content=mem["text"], memory_type=mem["type"]
                    )
                )
            except Exception:
                return False

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            ok = sum(1 for f in as_completed([pool.submit(write_one, m) for m in mems]) if f.result())
        print(f"written={ok}", flush=True)

        # 4) 读回落库结果
        rows = db.session.execute(
            text(
                """SELECT id::text, memory_type, content FROM user_memory
                   WHERE owner_type='user' AND owner_account_id::text=:o AND status='active'
                     AND memory_type = ANY(:t) AND char_length(content) BETWEEN 10 AND 200"""
            ),
            {"o": owner_id, "t": list(_TYPES)},
        ).fetchall()
        landed = [{"memory_id": r[0], "type": str(r[1]), "content": str(r[2])} for r in rows]
        print(f"landed={len(landed)}", flush=True)

        # 5) 生成问法（每 4 条一次调用）
        def gen_queries(chunk: list[dict]) -> list[dict]:
            listing = "\n".join(f"{i + 1}. {m['content'][:100]}" for i, m in enumerate(chunk))
            try:
                qs = _parse(_text_of(llm.invoke(QUERY_PROMPT.format(items=listing))), "[")
            except Exception:
                qs = []
            out = []
            for i, m in enumerate(chunk):
                q = str(qs[i]).strip() if i < len(qs) else ""
                q = q.strip("「」\"'“”‘’？?。. ")[:40]
                if q:
                    out.append({**m, "query": q, "keywords": _keywords(m["content"])})
            return out

        items: list[dict] = []
        chunks2 = [landed[i : i + 4] for i in range(0, len(landed), 4)]
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for f in as_completed([pool.submit(gen_queries, c) for c in chunks2]):
                items.extend(f.result())
        print(f"queries={len(items)}", flush=True)

        # 6) 评估
        dm = a._get_service(DigestManager)

        def eval_one(it: dict) -> dict:
            r = MemoryRetriever(digest_manager=dm)
            try:
                txt = r.retrieve_for_chat(it["query"], owner_id, top_k=5, max_chars=6000)
            except Exception:
                txt = ""
            return {
                "type": it["type"],
                "hit": any(k in txt for k in it["keywords"]),
                "empty": not txt.strip(),
            }

        results = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            for f in as_completed([pool.submit(eval_one, it) for it in items]):
                results.append(f.result())

        n = max(len(results), 1)
        by_type: dict[str, dict] = {}
        for r in results:
            b = by_type.setdefault(r["type"], {"n": 0, "hit": 0})
            b["n"] += 1
            b["hit"] += int(r["hit"])
        for b in by_type.values():
            b["rate"] = round(b["hit"] / max(b["n"], 1) * 100, 1)
        summary = {
            "owner_memories": len(landed),
            "n": len(results),
            "rate": round(sum(1 for r in results if r["hit"]) / n * 100, 1),
            "empty": sum(1 for r in results if r["empty"]),
            "by_type": by_type,
        }
        Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
