"""评估集扩增：对每条记忆生成第二个不同问法（测试同义泛化）。

注意：扩增样本与原样本共享同一条目标记忆，**不是独立样本**——它测的是
「同一记忆的不同问法是否都能召回」（泛化性），不能当作独立用户样本做统计推断。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.http.app import app

SRC = Path("/app/api/tmp/memory_eval/eval_set.json")
OUT = Path("/app/api/tmp/memory_eval/eval_set_expanded.json")

PROMPT = """根据下面这条用户记忆，生成**另一个**用户可能会问的问题。
要求：
1. 换一种说法或角度（同义改写、口语化、从结果反推等），不要与已有问题重复；
2. 15 字以内；
3. 不要直接复述记忆原文；
4. 只输出问题本身。

记忆内容：
{content}

已有问题：
{existing}"""


def _text_of(resp) -> str:
    return str(getattr(resp, "content", resp) or "")


def main() -> None:
    items = json.loads(SRC.read_text(encoding="utf-8"))
    with app.app_context():
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService.get_feature_model("memory_entity_extraction")
        out = []
        for i, item in enumerate(items, 1):
            try:
                q2 = _text_of(
                    llm.invoke(
                        PROMPT.format(
                            content=item.get("content_preview", ""),
                            existing=item["query"],
                        )
                    )
                ).strip().splitlines()[0].strip("「」\"'“”‘’？?。. ")[:40]
            except Exception:
                q2 = ""
            if q2 and q2 != item["query"]:
                out.append({**item, "query": q2, "variant": "paraphrase"})
            print(f"[{i}/{len(items)}] {item['query'][:14]!r} -> {q2[:16]!r}", flush=True)

    merged = items + out
    OUT.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\noriginal={len(items)} expanded={len(out)} total={len(merged)} -> {OUT}")


if __name__ == "__main__":
    main()
