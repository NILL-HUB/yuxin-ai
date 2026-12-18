"""独立 judge 复评已有查询理解评测结果（不重新调用候选模型）。

背景：候选 `memory_query_rewrite` 改绑 DeepSeek 后，`memory_entity_extraction` 也绑
同一模型，评测脚本默认 judge 会变成同模型自评；本脚本用**另一个独立模型**（默认示例
为 GLM-5.3）对已有 rows 重算语义 judge，并同时复评 GLM/DeepSeek 两份结果，保证同口径
可比（不改 raw 输出、可用率或下游检索字段）。

用法（容器内 /app/api、PYTHONPATH=/app/api；本地同理替换路径）：
    python scripts/memory_eval/rejudge_query_understanding.py \
        tmp/memory_eval/deepseek_query_understanding_eval.json \
        tmp/memory_eval/deepseek_query_understanding_eval_glm53_judge.json \
        commandcode z-ai/glm-5.3-flash 6
"""
from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.http.app import app
import scripts.memory_eval.eval_glm_query_understanding as mod

_LOCAL = threading.local()
JUDGE_PROVIDER = "commandcode"
JUDGE_MODEL = "z-ai/glm-5.3-flash"


def _llm():
    llm = getattr(_LOCAL, "llm", None)
    if llm is None:
        from types import SimpleNamespace
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService._instantiate_model_from_pool_config(
            SimpleNamespace(provider=JUDGE_PROVIDER, model_name=JUDGE_MODEL)
        )
        _LOCAL.llm = llm
    return llm


def _judge(prompt: str) -> tuple[bool, str]:
    try:
        with app.app_context():
            msg = _llm().invoke(prompt)
        return mod._json_ok(str(getattr(msg, "content", msg) or ""))
    except Exception as exc:
        return False, f"judge_error:{type(exc).__name__}"


def _judge_rows(task: str, rows: list[dict], label: str, workers: int) -> None:
    def one(row: dict) -> None:
        if not row.get("valid"):
            row["judge_ok"] = False
            row["judge_reason"] = "invalid_output"
            return
        if task == "crosslingual":
            prompt = mod.TRANS_JUDGE.format(orig=row["query"], out=row["out"])
        elif task == "coref":
            prompt = mod.COREF_JUDGE.format(
                hist=row.get("history", ""), q=row["query"], out=row["out"]
            )
        else:
            prompt = mod.REWRITE_JUDGE.format(orig=row["query"], out=row["out"])
        ok, reason = _judge(prompt)
        row["judge_ok"], row["judge_reason"] = ok, reason

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(one, r) for r in rows]
        for fut in as_completed(futs):
            fut.result()
    print(f"judge_{label}_done", flush=True)


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit("usage: rejudge_query_understanding.py SRC DST [provider model workers]")
    src = Path(sys.argv[1])
    dst = Path(sys.argv[2])
    global JUDGE_PROVIDER, JUDGE_MODEL
    if len(sys.argv) > 4:
        JUDGE_PROVIDER, JUDGE_MODEL = sys.argv[3], sys.argv[4]
    workers = int(sys.argv[5]) if len(sys.argv) > 5 else 6
    data = json.loads(src.read_text(encoding="utf-8"))
    mod.TIMEOUT_SECONDS = float(data.get("config", {}).get("timeout_seconds") or 2.5)
    rows_all = data["rows"]
    with app.app_context():
        for task, key in (
            ("crosslingual", "crosslingual_translate"),
            ("coref", "coreference_resolve"),
            ("rewrite", "query_rewrite"),
        ):
            rows = rows_all[task]
            for r in rows:
                r["judge_ok"] = None
                r["judge_reason"] = ""
            _judge_rows(task, rows, task, workers)
            data[key] = mod._summarize(rows)
    data.setdefault("config", {})["judge_model"] = f"{JUDGE_PROVIDER}:{JUDGE_MODEL}"
    data["config"]["rejudged_from"] = src.name
    dst.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    public = {k: v for k, v in data.items() if k != "rows"}
    print(json.dumps(public, ensure_ascii=False, indent=2), flush=True)
    print("saved:", dst, flush=True)


if __name__ == "__main__":
    main()
