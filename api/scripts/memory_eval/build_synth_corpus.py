"""合成评测语料：多样化虚拟用户 × 多条记忆，**全部走真实写入链路**。

为什么需要它
------------
真实账号里可用于评估的长期记忆只有 ~70 条（大量是早期手工测试账号的噪声），
单靠真实数据无法把样本推到数千，也无法覆盖「不同领域/不同表述风格」的记忆。
本脚本生成多样化虚拟用户，把记忆通过**生产写入入口**落库：

- 五类记忆（preference/identity/habit/goal/episode）→ ``LedgerWriter.write_agent_curated``
  （Agent ``memory_add`` 工具的真实落库路径，内容原文写入 + 生成向量）

对话自动写入路径（摘要 + 实体抽取 + 编码策略）的质量由**真实数据评估集**覆盖：
普通事件陈述在该路径下被判为 DIARY（日记不参与长期召回）是设计行为，不适合作为
「应召回」样本的构造方式。

写入完成后**从数据库读回落库结果**（而不是用生成时的原文）作为评估目标，
因此测的是「真实管线产出的记忆」能否被召回，而不是「我构造的字符串」能否被召回。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/build_synth_corpus.py \
        --personas 36 --per-persona 20 --workers 6

    # 只重建查询、不重新写记忆
    PYTHONPATH=/app/api python scripts/memory_eval/build_synth_corpus.py --only-queries

    # 定向清理合成账号的记忆后重来（只删 @synth.local 账号的数据，不动其他数据）
    PYTHONPATH=/app/api python scripts/memory_eval/build_synth_corpus.py --reset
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
CORPUS = OUT_DIR / "synth_corpus.json"
EVAL_SET = OUT_DIR / "eval_set_synth.json"
EMAIL_DOMAIN = "@synth.local"

PROFILE_TYPES = ("preference", "identity", "habit", "goal")

PERSONA_PROMPT = """你是记忆系统评测语料生成器。请生成 {n} 个**互不相同的虚拟用户**，
以及他们会主动告诉助手的信息。

要求：
1. 用户画像要多样：年龄 18–70、不同城市层级、不同职业（不要集中在互联网/程序员）、
   不同家庭结构（单身/已婚/有娃/与父母同住）、不同兴趣；
2. 每个用户恰好 {per} 条记忆，类型分布：preference 6 条、identity 5 条、habit 5 条、
   goal 2 条、episode 2 条；
3. 每条记忆是一句**自然、第一人称、自包含**的中文陈述，15–60 字；
   - preference：喜好/厌恶，含具体对象与程度（例：「我特别受不了香菜的味道，闻到就没胃口」）
   - identity：身份/属性（例：「我在杭州做小学语文老师，带三年级」）
   - habit：稳定习惯，含频率/时间（例：「我每天早上六点半起床先去跑三公里」）
   - goal：目标/计划，含时间或数量（例：「我打算明年三月前把体重减到 65 公斤」）
   - episode：具体发生过的事，含时间/对象/结果（例：「上周五我带女儿去看了牙医，补了两颗牙」）
4. **禁止**出现真实姓名、手机号、身份证、详细住址、公司全称；用「我先生」「我同事小李」这类泛指；
5. 不同用户的记忆主题要错开，不要都写咖啡/健身；
6. 只输出 JSON，格式：
{{"personas":[{{"name":"A","age":32,"city":"成都","job":"护士","family":"已婚有一子","memories":[{{"type":"preference","text":"..."}}]}}]}}"""

QUERY_PROMPT = """下面是某个用户曾经告诉助手的一些信息。请为每条信息生成 {n} 个
该用户以后**可能用来回忆它的问题**。

要求：
1. 覆盖不同角度：直接问事实、问细节、口语化、从结果反推、场景化、追问；
2. 每个问题 15 字以内，口语化；
3. **不要直接复述原文的关键词**，用不同措辞/场景来问；
4. 只输出 JSON 数组，与输入条目一一对应，每项是长度 {n} 的字符串数组。

信息列表：
{items}"""

EXCLUDE = (
    re.compile(r"手机号|联系方式|电话|住址|身份证|密码|口令|密钥|验证码"),
    re.compile(r"schedule_result|定时任务.{0,12}(已完成|完成)"),
    re.compile(r"用户要求(删除|调用|搜索|按)"),
)


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _parse_json(raw: str, want: str):
    """从模型输出里抠出 JSON（容忍 ```json 围栏与前后废话）。"""
    raw = raw.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        raw = m.group(1).strip()
    for opener, closer in (("[", "]"), ("{", "}")):
        if want == opener:
            s, e = raw.find(opener), raw.rfind(closer)
            if s >= 0 and e > s:
                return json.loads(raw[s : e + 1])
    s, e = raw.find("{"), raw.rfind("}")
    if s >= 0 and e > s:
        return json.loads(raw[s : e + 1])
    raise ValueError("no json found")


def _keywords(content: str) -> list[str]:
    parts = re.split(r"[，。；、,.;:：！!？?\s（）()\[\]【】\"'“”‘’]+", content)
    return [p.strip()[:12] for p in parts if len(p.strip()) >= 4][:4]


# ---------------------------------------------------------------- 账号


def _ensure_accounts(emails: list[str]) -> dict[str, str]:
    """按邮箱建号（已存在则复用），返回 email → account_id。"""
    from internal.extension.database_extension import db
    from internal.model.account import Account
    from sqlalchemy import text

    out: dict[str, str] = {}
    for email in emails:
        row = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
        ).fetchone()
        if row:
            out[email] = row[0]
            continue
        acc = Account(
            id=uuid.uuid4(),
            name=email.split("@")[0],
            username=email.split("@")[0],
            email=email,
            status="active",
        )
        db.session.add(acc)
        db.session.commit()
        out[email] = str(acc.id)
    return out


def _reset_synth() -> None:
    """定向清理：只删合成账号的记忆与图节点（不动其他任何数据）。"""
    from internal.extension.database_extension import db
    from internal.extension.neo4j_extension import neo4j_driver
    from sqlalchemy import text

    ids = [
        r[0]
        for r in db.session.execute(
            text("SELECT id::text FROM account WHERE email LIKE :p"), {"p": f"%{EMAIL_DOMAIN}"}
        ).fetchall()
    ]
    if not ids:
        print("no synth accounts")
        return
    deleted_pg = db.session.execute(
        text("DELETE FROM user_memory WHERE owner_account_id::text = ANY(:ids)"),
        {"ids": ids},
    ).rowcount
    db.session.commit()
    deleted_graph = 0
    if neo4j_driver is not None:
        with neo4j_driver.session() as s:
            rec = s.run(
                "MATCH (n:Episode) WHERE n.user_id IN $ids DETACH DELETE n RETURN count(*) AS c",
                ids=ids,
            ).single()
            deleted_graph = int(rec["c"]) if rec else 0
    print(f"reset: accounts={len(ids)} pg_rows={deleted_pg} graph_nodes={deleted_graph}")


# ---------------------------------------------------------------- 生成


def _gen_personas(llm, n: int, per: int) -> list[dict]:
    raw = _text_of(llm.invoke(PERSONA_PROMPT.format(n=n, per=per)))
    data = _parse_json(raw, "{")
    personas = data.get("personas") or []
    cleaned = []
    for p in personas:
        mems = []
        for m in p.get("memories") or []:
            text_ = str(m.get("text") or "").strip()
            type_ = str(m.get("type") or "").strip()
            if type_ not in (*PROFILE_TYPES, "episode"):
                continue
            if not (15 <= len(text_) <= 80):
                continue
            if any(pat.search(text_) for pat in EXCLUDE):
                continue
            mems.append({"type": type_, "text": text_})
        if mems:
            cleaned.append({**{k: v for k, v in p.items() if k != "memories"}, "memories": mems})
    return cleaned


def _write_profile(lw, owner_key, mem: dict) -> str | None:
    return lw.write_agent_curated(
        owner_key=owner_key, content=mem["text"], memory_type=mem["type"]
    )


def _landed_memories(owner_id: str) -> list[dict]:
    """从库中读回该主体**真实落库**的长期记忆（评估目标只认落库结果）。"""
    from internal.extension.database_extension import db
    from sqlalchemy import text

    rows = db.session.execute(
        text(
            """
            SELECT id::text, memory_type, content
            FROM user_memory
            WHERE owner_type='user' AND owner_account_id::text=:o AND status='active'
              AND memory_type IN ('episode','preference','identity','habit','goal')
              AND content IS NOT NULL AND char_length(content) BETWEEN 10 AND 200
            ORDER BY created_at
            """
        ),
        {"o": owner_id},
    ).fetchall()
    return [{"memory_id": r[0], "type": str(r[1]), "content": str(r[2])} for r in rows]


def _gen_queries(llm, memories: list[dict], n: int, batch: int = 4) -> list[dict]:
    items = []
    for i in range(0, len(memories), batch):
        chunk = memories[i : i + batch]
        listing = "\n".join(f"{j + 1}. {m['content'][:120]}" for j, m in enumerate(chunk))
        try:
            raw = _text_of(llm.invoke(QUERY_PROMPT.format(n=n, items=listing)))
            qs = _parse_json(raw, "[")
        except Exception:
            qs = []
        for j, m in enumerate(chunk):
            group = qs[j] if j < len(qs) and isinstance(qs[j], list) else []
            for q in group[:n]:
                q = str(q).strip().strip("「」\"'“”‘’？?。. ")[:40]
                if not q:
                    continue
                items.append({**m, "query": q, "keywords": _keywords(m["content"])})
    return items


# ---------------------------------------------------------------- main


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--personas", type=int, default=36)
    ap.add_argument("--per-persona", type=int, default=20)
    ap.add_argument("--variants", type=int, default=3)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--only-queries", action="store_true")
    args = ap.parse_args()

    with app.app_context():
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.ledger_writer import LedgerWriter

        if args.reset:
            _reset_synth()

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")

        if args.only_queries:
            corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
            personas = corpus["personas"]
        else:
            print(f"generating {args.personas} personas x {args.per_persona} memories...", flush=True)
            batches = max(1, args.personas // 6)
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = [
                    pool.submit(_gen_personas, llm, batches, args.per_persona)
                    for _ in range(6)
                ]
                personas = []
                for f in as_completed(futs):
                    try:
                        personas.extend(f.result())
                    except Exception as exc:
                        print("persona gen failed:", exc)
            print(f"personas={len(personas)}", flush=True)

            emails = [f"synth_p{i:03d}{EMAIL_DOMAIN}" for i in range(len(personas))]
            acc_ids = _ensure_accounts(emails)

            lw = a._get_service(LedgerWriter)

            def write_one(task):
                idx, persona, email = task
                owner_id = acc_ids[email]
                owner_key = MemoryOwnerKey.for_user(owner_id)
                ok = 0
                for mem in persona["memories"]:
                    try:
                        # 五类记忆统一走 Agent 策展路径（``memory_add`` 工具的真实落库
                        # 入口）：内容原文写入 + 生成向量。
                        #
                        # 为什么 episode 也走这里：对话自动写入路径下，普通事件陈述
                        # （「上周五带女儿看牙」）不命中显式陈述模式 → 编码策略判为
                        # DIARY（日记不参与长期召回），这是**设计如此**。Agent 判断
                        # 「这件事值得记住」时调 ``memory_add`` 才是事件的真实落库路径。
                        # 摘要/实体抽取链路的质量由真实数据评估集单独覆盖。
                        if _write_profile(lw, owner_key, mem):
                            ok += 1
                    except Exception as exc:
                        print("write failed:", mem["type"], exc)
                return idx, ok

            tasks = [(i, p, emails[i]) for i, p in enumerate(personas)]
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for fut in as_completed([pool.submit(write_one, t) for t in tasks]):
                    idx, ok = fut.result()
                    print(f"[write {idx}] landed={ok}", flush=True)

            # 读回落库结果
            for i, p in enumerate(personas):
                p["account_id"] = acc_ids[emails[i]]
                p["email"] = emails[i]
                p["landed"] = _landed_memories(acc_ids[emails[i]])
                print(f"[landed {i}] {len(p['landed'])}", flush=True)

            CORPUS.write_text(
                json.dumps({"personas": personas}, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        # 生成问法（并发）
        def gen_for(persona):
            landed = persona.get("landed") or []
            if not landed:
                return []
            items = _gen_queries(llm, landed, args.variants)
            # owner 必须随条目一起落盘：跑分侧按 owner 取主体键，缺了就全跑到空主体上
            for it in items:
                it["owner"] = persona["account_id"]
            return items

        items: list[dict] = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for fut in as_completed([pool.submit(gen_for, p) for p in personas]):
                try:
                    items.extend(fut.result())
                except Exception as exc:
                    print("query gen failed:", exc)

        EVAL_SET.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        owners = len({it["memory_id"] for it in items})
        print(f"\ntotal queries={len(items)} targets={owners} -> {EVAL_SET}")


if __name__ == "__main__":
    main()
