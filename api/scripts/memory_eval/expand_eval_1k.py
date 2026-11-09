"""评估集扩到 1000+：全库 175 条 eligible 记忆 × 6 个不同问法 = 1050 条。

问法覆盖不同角度（直接问事实、问细节、口语化、结果反推、场景化、追问），
用于测「同一记忆在多种提问方式下的召回率」。

注意：同一记忆的多个问法高度相关，不是独立用户样本；本集用于看
「问法多样性下的召回稳定性」，不做独立统计推断。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.http.app import app

OUT = Path("/app/api/tmp/memory_eval/eval_set_1k.json")
VARIANTS = 8

PROMPT = """根据下面这条用户记忆，生成 {n} 个用户以后可能会问的**不同问题**。
要求：
1. 覆盖不同角度：直接问事实、问细节、口语化、从结果反推、场景化、追问；
2. 每个 15 字以内；
3. 互相不重复，也不要直接复述记忆原文；
4. 只输出 JSON 数组，如 ["问题1","问题2"]。

记忆内容：
{content}"""

EXCLUDE = (
    re.compile(r"手机号|联系方式|电话|住址|身份证|密码|口令|密钥|验证码"),
    re.compile(r"schedule_result|定时任务.{0,12}(已完成|完成)"),
    re.compile(r"用户要求(删除|调用|搜索|按)"),
)


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def _keywords(content: str) -> list[str]:
    parts = re.split(r"[，。；、,.;:：！!？?\s（）()\[\]【】\"'“”‘’]+", content)
    return [p.strip()[:12] for p in parts if len(p.strip()) >= 4][:4]


def main() -> None:
    with app.app_context():
        from internal.extension.database_extension import db
        from internal.service.language_model_service import LanguageModelService
        from sqlalchemy import text

        rows = db.session.execute(
            text(
                """
                SELECT um.owner_account_id::text, um.id::text, um.memory_type, um.content
                FROM user_memory um
                JOIN account a ON a.id = um.owner_account_id
                WHERE um.owner_type='user' AND um.status='active'
                  AND a.email NOT LIKE '%@local.invalid'
                  AND um.memory_type IN ('episode','preference','identity','habit','goal')
                  AND um.content IS NOT NULL AND char_length(um.content) BETWEEN 15 AND 200
                ORDER BY um.owner_account_id, um.id
                """
            )
        ).fetchall()

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        items = []
        skipped = 0
        for idx, (owner, mem_id, mtype, content) in enumerate(rows, 1):
            content = str(content)
            if any(p.search(content) for p in EXCLUDE):
                skipped += 1
                continue
            try:
                raw = _text_of(llm.invoke(PROMPT.format(n=VARIANTS, content=content[:200])))
                start, end = raw.find("["), raw.rfind("]")
                qs = json.loads(raw[start : end + 1]) if start >= 0 and end > start else []
            except Exception:
                qs = []
            kws = _keywords(content)
            for q in qs[:VARIANTS]:
                q = str(q).strip().strip("「」\"'“”‘’？?。. ")[:40]
                if not q:
                    continue
                items.append(
                    {
                        "owner": owner,
                        "memory_id": mem_id,
                        "type": str(mtype),
                        "query": q,
                        "keywords": kws,
                        "content_preview": content[:60],
                    }
                )
            if idx % 10 == 0:
                print(f"[{idx}/{len(rows)}] items={len(items)} skipped={skipped}", flush=True)

    OUT.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\ntotal items={len(items)} from {len(rows)-skipped} memories -> {OUT}")


if __name__ == "__main__":
    main()
