"""用户模型预测的**严谨离线回放**（记忆时间切片，不泄漏未来信息）。

## 为什么必须切片

计划里的验收标准是「历史对话预测下一轮意图，top-1 ≥40% / top-3 ≥65%」。
若用**最终**记忆去预测历史某轮，记忆里已包含那轮之后才发生的事 → 指标虚高、
无法证伪。`user_memory.created_at` 支持按时间过滤，因此可以真正模拟「当时的记忆」。

## 口径

1. 取该账号的历史用户提问（`message.query`，按 `created_at` 升序）；
2. 对第 K 轮：`predict(as_of=第 K-1 轮的时刻)` —— 只用那一刻之前写入的记忆；
3. 与第 K 轮**实际**用户提问比较（LLM judge：预测的 label 与该提问是否同一需求）；
4. 统计 top-1 / top-3 命中率（任一候选命中即 top-3 命中）。

## 边界（如实标注）

- 预测器输出是「**下一步可能要什么**」（提醒/建议排程/建议购买/建议看看/状态检查），
  而真实下一轮可能只是个普通提问，两者语义并不总是可比 → judge 判「是否同一需求」，
  不是「是否字面相似」；
- 单账号样本有限（nill 约 400 轮），指标只能作为**方向性**参考。

用法（容器内，生产模式跑）::

    PYTHONPATH=/app/api python scripts/memory_eval/eval_user_model_predict.py \
        --email nill.accept@example.com --rounds 20
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import Counter

from app.http.app import app

JUDGE_PROMPT = """判断下面两者是否指向**同一需求或同一主题**。
预测（系统猜用户下一步可能需要）：{label}（类型 {action_type}）
用户实际下一句：{actual}

规则：
- 「是」= 两者在说同一件事/同一需求（哪怕表述与粒度不同）；
- 「否」= 无关，或只是泛泛相关（如预测「提醒体检」vs 实际「今天天气怎么样」）。
只输出 JSON：{{"related": true 或 false}}
"""

# 定时任务注入的执行 query 不是用户需求，不能作为「下一轮意图」的回放样本。
# 2026-11-28 实测：xiaobai 账号最近 20 条 message 几乎全是 cron 执行提示，
# 预测器输出「买猫粮/房租到期」等用户需求，judge 全判 false → top1=0% 是
# 口径问题，不是预测能力问题。
SCHEDULE_PREFIXES = ("现在是定时任务的执行时刻", "现在是定时任务")


def is_schedule_injected(query: str, invoke_from: str | None) -> bool:
    if str(invoke_from or "") == "schedule":
        return True
    text = str(query or "").lstrip()
    return any(text.startswith(prefix) for prefix in SCHEDULE_PREFIXES)


def _json(raw: str):
    text = str(raw or "").strip()
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        return json.loads(text[s : e + 1])
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    # 默认留空：真实账号邮箱属凭据卫生范围，禁止硬编码进脚本
    ap.add_argument("--email", required=True, help="回放账号 email（必填）")
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    with app.app_context():
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.llm_activity_probe import LLMActivityProbe
        from internal.service.memory.user_model_predictor import UserModelPredictor
        from sqlalchemy import text

        acc_id = db.session.execute(
            text("SELECT id::text FROM account WHERE email=:e"), {"e": args.email}
        ).scalar()
        if not acc_id:
            raise SystemExit("账号不存在: %s" % args.email)

        rows = db.session.execute(
            text(
                """SELECT m.query, m.created_at, m.invoke_from
                   FROM message m
                   WHERE m.created_by = :a AND coalesce(m.query,'') <> ''
                   ORDER BY m.created_at ASC"""
            ),
            {"a": acc_id},
        ).fetchall()
        turns = [
            (str(r[0]).strip(), r[1])
            for r in rows
            if str(r[0]).strip()
            and not is_schedule_injected(str(r[0]), r[2])
        ]
        if len(turns) < 3:
            raise SystemExit("历史轮次不足（%d）" % len(turns))

        # 取最后 N 轮（每轮用「上一轮时刻」的记忆切片做预测）
        picked = turns[-(args.rounds + 1) :]
        print(
            "turns_total=%d replay_rounds=%d" % (len(turns), len(picked) - 1), flush=True
        )

        owner_key = MemoryOwnerKey.for_user(acc_id).to_key()
        predictor = UserModelPredictor()
        llm = LanguageModelService.get_feature_model("memory_consolidation")

        def judge(label: str, action_type: str, actual: str) -> bool:
            try:
                prompt = JUDGE_PROMPT.format(
                    label=label, action_type=action_type, actual=actual[:120]
                )
                msg = LLMActivityProbe.invoke_with_probe(
                    llm, prompt, feature_key="memory_consolidation", probe_interval=60
                )
                data = _json(getattr(msg, "content", msg)) or {}
                return bool(data.get("related"))
            except Exception:
                return False

        top1 = top3 = 0
        total = 0
        by_action: Counter = Counter()
        samples = []
        for i in range(len(picked) - 1):
            prev_q, prev_at = picked[i]
            actual_q, actual_at = picked[i + 1]
            preds = predictor.predict(owner_key, as_of=prev_at, limit=3)
            total += 1
            if not preds:
                samples.append(("(无预测)", actual_q, False))
                continue
            hits = [judge(p.label, p.action_type, actual_q) for p in preds]
            if hits[0]:
                top1 += 1
            if any(hits):
                top3 += 1
            for p in preds:
                by_action[p.action_type] += 1
            samples.append((preds[0].label, actual_q, any(hits)))

        print("", flush=True)
        print("=== 逐轮样本（前 10）===", flush=True)
        for label, actual, hit in samples[:10]:
            print("  %-3s pred=%-28s actual=%s" % ("HIT" if hit else "MISS", label[:28], actual[:26]), flush=True)

        print("", flush=True)
        print(
            "top1=%.1f%% top3=%.1f%% n=%d  (目标 top1 ≥40%% / top3 ≥65%%)"
            % (top1 / total * 100, top3 / total * 100, total),
            flush=True,
        )
        print("action_dist=%s" % dict(by_action), flush=True)
        print(
            "口径：as_of=上一轮时刻（只读当时已写入的记忆），judge 判「同一需求」。",
            flush=True,
        )


if __name__ == "__main__":
    main()
