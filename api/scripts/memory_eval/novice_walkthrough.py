"""非技术用户真实走查：用全新账号，按日常说话的口气写 20 条，再换说法提问。

为什么单独做（2026-11-10）：评估语料是 LLM 造的结构化句子，问法也是按记忆生成的，
天然偏「对得上」。这里换成真人日常口气 + 换说法提问，看写入和召回在「人话」上
还成不成立；并且用独立域名（novice.local）完全避开旧语料干扰。

判定两种口径：
- id 级：目标记忆是否出现在召回结果里（严格）；
- 关键词级：召回内容是否包含预期事实（非技术用户真正关心的「它有没有答到」）。

用法（容器内，分两阶段跑以免超时）::

    PYTHONPATH=/app/api python scripts/memory_eval/novice_walkthrough.py --phase write
    PYTHONPATH=/app/api python scripts/memory_eval/novice_walkthrough.py --phase ask
"""

from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

from app.http.app import app

DOMAIN = "novice.local"
EMAIL = "xiaobai@" + DOMAIN
OUT_DIR = Path("/app/api/tmp/memory_eval")
STATE = OUT_DIR / "novice_walkthrough.json"

# 20 条日常对话：都是随口说的话，没有「我住在杭州」「我偏好 X」这种结构化句式
CASES = [
    {"say": "我早上一般七点半起来，先给娃冲奶再自己洗漱", "reply": "七点半起，先冲奶再洗漱，记住了",
     "ask": "早上起来我先干啥来着", "kw": ["冲奶", "洗漱"], "topic": "晨间流程"},
    {"say": "昨天在菜市场买了排骨，晚上炖了玉米排骨汤，娃喝了两碗", "reply": "玉米排骨汤，娃很捧场",
     "ask": "昨天那个汤咋炖的", "kw": ["排骨", "玉米"], "topic": "晚饭"},
    {"say": "我想减脂，晚上不吃主食了，但总饿", "reply": "晚上不吃主食容易饿，可以加点蛋白质",
     "ask": "我晚上现在吃不吃米饭", "kw": ["主食"], "topic": "减脂"},
    {"say": "老板让我周五前交季度总结，我还没动笔", "reply": "周五前要交季度总结，可以先列提纲",
     "ask": "总结啥时候要交", "kw": ["周五", "季度"], "topic": "工作"},
    {"say": "家里的猫又把沙发抓坏了", "reply": "猫抓沙发，可以买个猫抓板试试",
     "ask": "猫又拆家了咋办", "kw": ["沙发", "猫"], "topic": "宠物"},
    {"say": "我妈下周要来住几天，得把次卧收拾出来", "reply": "下周妈妈来，次卧要收拾",
     "ask": "我妈来住哪间", "kw": ["次卧"], "topic": "家庭"},
    {"say": "我最近在追《漫长的季节》，一天看两集", "reply": "一天两集，节奏不错",
     "ask": "我最近在追啥剧", "kw": ["漫长"], "topic": "娱乐"},
    {"say": "公司楼下新开了家兰州拉面，牛肉给得挺足", "reply": "楼下兰州拉面牛肉给得足",
     "ask": "楼下那家面给的多吗", "kw": ["拉面", "牛肉"], "topic": "吃饭"},
    {"say": "我电动车后胎老漏气，周末得去修", "reply": "后胎漏气，周末去修一下",
     "ask": "我那个车胎啥毛病", "kw": ["漏气"], "topic": "出行"},
    {"say": "娃幼儿园要交春游费120块", "reply": "春游费 120 块，记得交",
     "ask": "幼儿园让我交多少钱", "kw": ["120"], "topic": "孩子"},
    {"say": "我每天早上要送娃去幼儿园，八点半前必须到", "reply": "八点半前要到幼儿园",
     "ask": "娃几点前必须到园", "kw": ["八点半"], "topic": "接送"},
    {"say": "最近老是失眠，躺下两小时睡不着", "reply": "躺下两小时睡不着，先别刷手机",
     "ask": "我最近睡得好吗", "kw": ["失眠", "睡不着"], "topic": "健康"},
    {"say": "我老婆让我周末陪她去看家具", "reply": "周末陪老婆看家具",
     "ask": "周末要陪媳妇干啥", "kw": ["家具"], "topic": "家庭"},
    {"say": "我把工资卡密码忘了，得去银行重置", "reply": "密码忘了要去银行重置",
     "ask": "银行卡那事办了没", "kw": ["密码", "银行"], "topic": "财务"},
    {"say": "我周末一般带娃去公园放风筝", "reply": "周末公园放风筝",
     "ask": "周末带娃去哪玩", "kw": ["风筝", "公园"], "topic": "亲子"},
    {"say": "我电脑风扇声音特别大，可能该清灰了", "reply": "风扇响，清灰试试",
     "ask": "电脑咋那么吵", "kw": ["风扇"], "topic": "数码"},
    {"say": "我最近在学用Excel做数据透视表，挺有用", "reply": "Excel 透视表挺实用",
     "ask": "我在学什么办公软件", "kw": ["Excel", "透视表"], "topic": "学习"},
    {"say": "楼下快递柜老是满，取件得跑两趟", "reply": "快递柜满，取件要跑两趟",
     "ask": "拿快递为啥老费劲", "kw": ["快递柜"], "topic": "生活"},
    {"say": "我养的多肉被晒死了两盆", "reply": "多肉晒死两盆，注意遮阴",
     "ask": "我养的花咋样了", "kw": ["多肉"], "topic": "养花"},
    {"say": "下个月要交房租，房东说要涨200", "reply": "房租下个月涨 200",
     "ask": "房租要涨多少", "kw": ["200", "涨"], "topic": "房租"},
]


def _account_id() -> str:
    from internal.extension.database_extension import db
    from internal.model.account import Account
    from sqlalchemy import text

    row = db.session.execute(
        text("SELECT id::text FROM account WHERE email=:e"), {"e": EMAIL}
    ).scalar()
    if row:
        return str(row)
    acc = Account(
        id=uuid.uuid4(),
        name="非技术用户",
        username="xiaobai",
        email=EMAIL,
        status="active",
    )
    db.session.add(acc)
    db.session.commit()
    return str(acc.id)


def phase_write() -> None:
    with app.app_context():
        from app.http import asgi_app as a
        from internal.extension.database_extension import db
        from internal.model.account import Account
        from internal.service.memory.memory_write_service import MemoryWriteService
        from sqlalchemy import text

        account = db.session.get(Account, _account_id())
        writer = a._get_service(MemoryWriteService)
        out = []
        for i, case in enumerate(CASES, 1):
            result = writer.write_from_conversation(
                account=account,
                query=case["say"],
                ai_response=case["reply"],
                conversation_id=f"novice-{i}",
            )
            mid = ""
            if isinstance(result, dict):
                mid = str(result.get("projection_id") or result.get("memory_id") or "")
            row = db.session.execute(
                text(
                    """SELECT um.id::text, um.embedding_node_id::text, um.memory_type,
                              coalesce(um.metadata->>'digest_kind','raw'),
                              um.metadata,
                              (SELECT count(*) FROM user_memory_question_embedding_1536 q
                                WHERE q.memory_id = um.id)
                       FROM user_memory um
                       WHERE um.owner_account_id=:o AND um.status='active'
                         AND (um.id::text=:m OR um.embedding_node_id = :m)
                       LIMIT 1"""
                ),
                {"o": account.id, "m": mid},
            ).fetchone()
            meta = row[4] if row and isinstance(row[4], dict) else {}
            item = {
                "idx": i,
                "topic": case["topic"],
                "say": case["say"],
                "ask": case["ask"],
                "expect_kw": case["kw"],
                "write_status": (result or {}).get("status") if isinstance(result, dict) else None,
                "memory_id": row[0] if row else "",
                "node_id": row[1] if row else "",
                "memory_type": row[2] if row else "",
                "digest_kind": row[3] if row else "",
                "aliases": (meta.get("aliases") or [])[:6],
                "questions": (meta.get("questions") or [])[:4],
                "qvec": int(row[5]) if row else 0,
            }
            out.append(item)
            print(
                "[%02d] %s type=%s kind=%s qvec=%s aliases=%s"
                % (i, case["topic"], item["memory_type"], item["digest_kind"],
                   item["qvec"], item["aliases"][:3]),
                flush=True,
            )
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        STATE.write_text(
            json.dumps({"account_id": str(account.id), "items": out}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        kinds = {}
        for x in out:
            key = f"{x['memory_type']}/{x['digest_kind']}"
            kinds[key] = kinds.get(key, 0) + 1
        with_anchor = sum(1 for x in out if x["aliases"] and x["questions"])
        with_qvec = sum(1 for x in out if x["qvec"] > 0)
        print(
            "\nWROTE %d | types=%s | with_anchors=%d | with_qvec=%d"
            % (len(out), kinds, with_anchor, with_qvec),
            flush=True,
        )


def phase_ask() -> None:
    with app.app_context():
        from app.http import asgi_app as a
        from internal.model.memory_models import RetrievalOptions
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever

        state = json.loads(STATE.read_text(encoding="utf-8"))
        owner = state["account_id"]
        items = state["items"]
        retriever = MemoryRetriever(digest_manager=a._get_service(DigestManager))

        hits_id = hits_kw = 0
        for it in items:
            plan = MemoryRecallPolicy.build(it["ask"], owner)
            opts = RetrievalOptions(top_k=12, prefer_deep=True, view_names=list(plan.views))
            res = retriever.retrieve(it["ask"], owner, opts, plan=plan)
            ids = {str(x.memory_id) for x in res}
            blob = " ".join(str(getattr(x, "content", "") or "") for x in res)
            hit_id = bool({it["memory_id"], it["node_id"]} & ids - {""})
            hit_kw = all(k.lower() in blob.lower() for k in it["expect_kw"])
            hits_id += 1 if hit_id else 0
            hits_kw += 1 if hit_kw else 0
            it["ask_hit_id"] = hit_id
            it["ask_hit_kw"] = hit_kw
            it["n_injected"] = len(res)
            it["top3"] = [str(getattr(x, "content", "") or "")[:40] for x in res[:3]]
            print(
                "%s %-22s id=%s kw=%s n=%d | %s"
                % (
                    "OK  " if (hit_id or hit_kw) else "MISS",
                    it["ask"],
                    "Y" if hit_id else "n",
                    "Y" if hit_kw else "n",
                    len(res),
                    (it["top3"][0] if it["top3"] else ""),
                ),
                flush=True,
            )
        TOTAL = len(items)
        print(
            "\nRECALL id_level=%d/%d (%.1f%%) keyword_level=%d/%d (%.1f%%)"
            % (hits_id, TOTAL, hits_id / TOTAL * 100,
               hits_kw, TOTAL, hits_kw / TOTAL * 100),
            flush=True,
        )
        STATE.write_text(
            json.dumps({"account_id": owner, "items": items}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("write", "ask"), required=True)
    args = ap.parse_args()
    phase_write() if args.phase == "write" else phase_ask()


if __name__ == "__main__":
    main()
