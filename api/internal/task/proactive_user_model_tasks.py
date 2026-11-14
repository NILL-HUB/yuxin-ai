"""用户模型预测 → **影子动态**（积累样本，不投递）。

## 为什么先只写影子

`UserModelPredictor` 的输出是「下一步可能要什么」（提醒/建议排程/建议购买/
建议看看/状态检查）。这类预测**错了比不预测更糟**（打扰用户），所以：

1. 先以 `status='shadow'` + `delivery_level=0` 落进动态流——用户看不到，
   但保留完整证据链（`evidence` 记忆 id），可在 admin「小钰动态」里审计；
2. 用 `eval_user_model_predict.py` 的严谨回放（记忆时间切片）验证准确率；
3. 准确率达标 + 在线负反馈可接受后，再把它接进 `ProactiveEventService.ingest()`
   走预算/静默/风险决策链（那条链路已存在，无需新写）。

**当前状态：只到第 1 步。不投递。** 这是有意的保守选择，不是遗漏。

## 幂等

同一账号 + 同一天 + 同一 action_type 只写一条（`source_id` 唯一），
避免每日任务重复堆积。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from celery import shared_task

logger = logging.getLogger(__name__)

TASK_NAME = "internal.task.proactive_user_model_tasks.generate_user_model_suggestions"


def _active_accounts(limit: int) -> list[str]:
    """近 7 天有消息的账号（避免全库扫）。"""
    from internal.extension.database_extension import db
    from sqlalchemy import text

    rows = db.session.execute(
        text(
            """SELECT DISTINCT c.created_by::text
               FROM message m JOIN conversation c ON c.id = m.conversation_id
               WHERE m.created_at >= now() - interval '7 days'
                 AND c.created_by IS NOT NULL
               LIMIT :n"""
        ),
        {"n": max(int(limit), 1)},
    ).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def generate_suggestions_for_account(account_id: str) -> int:
    """对单个账号跑预测并写影子动态；返回写入条数（失败返回 0，不抛）。"""
    try:
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.service.memory.user_model_predictor import UserModelPredictor
        from internal.service.proactive_feed_service import ProactiveFeedService
        from internal.extension.database_extension import db

        owner_key = MemoryOwnerKey.for_user(account_id).to_key()
        preds = UserModelPredictor().predict(owner_key, limit=3)
        if not preds:
            return 0

        today = datetime.now(UTC).strftime("%Y%m%d")
        feed = ProactiveFeedService(db=db)
        written = 0
        for p in preds:
            item = feed.publish(
                account_id=account_id,
                kind="user_model_suggestion",
                title=p.label,
                summary="",
                reason=f"模型预测（置信度 {p.confidence:.2f}）：{p.label}",
                payload={
                    "action_type": p.action_type,
                    "confidence": p.confidence,
                    "evidence": list(p.evidence),
                    "shadow_only": True,
                },
                source_type="user_model",
                source_id=f"{account_id}:{today}:{p.action_type}",
                priority="low",
                # 影子：用户看不到，仅供评估与审计
                status="shadow",
                delivery_level=0,
                aggregate=False,
            )
            if item is not None:
                written += 1
        return written
    except Exception:
        logger.warning("用户模型预测写入影子失败 account=%s", str(account_id)[:12], exc_info=True)
        return 0


@shared_task(name=TASK_NAME, bind=True, max_retries=1, default_retry_delay=60)
def generate_user_model_suggestions(self, limit_accounts: int = 50) -> dict:
    """每日任务：对活跃账号生成影子预测（**不投递**，见模块注释）。"""
    try:
        accounts = _active_accounts(limit_accounts)
        total = 0
        for acc_id in accounts:
            total += generate_suggestions_for_account(acc_id)
        logger.info(
            "用户模型影子预测完成：accounts=%d written=%d", len(accounts), total
        )
        return {"accounts": len(accounts), "written": total}
    except Exception as exc:
        logger.warning("用户模型影子预测任务失败", exc_info=True)
        raise self.retry(exc=exc)
