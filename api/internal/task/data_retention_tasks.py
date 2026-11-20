"""请求级数据保留清理：思考全文瘦身 + 过期删除。

背景（2026-10-29 会话上下文治理）：``message_agent_thought.message`` 存的是每次
模型请求的**完整 prompt 快照**，体积与轮次/工具次数同阶。ZCode 的实测显示这类
请求快照是长会话内存/存储的主要增长源（214 轮约 150MB）。本任务分两阶段：

1. 超过 ``agent_thought_prompt_days``（默认 7 天）：把 ``message`` 置空，
   保留 thought / observation / tool 等可回看字段；
2. 超过 ``agent_thought_days``（默认 90 天）：删除整行。

两个阈值都走 admin ``context_budget`` 板块，禁止散落 env。
"""
import logging
from datetime import UTC, datetime, timedelta

from celery import shared_task
from sqlalchemy import func

logger = logging.getLogger(__name__)

_BATCH_SIZE = 1000
_MAX_BATCHES = 50


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@shared_task(
    name="internal.task.data_retention_tasks.cleanup_expired_agent_thoughts",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def cleanup_expired_agent_thoughts(self):
    """按 admin 配置瘦身/删除过期思考记录，返回执行摘要。"""
    try:
        from internal.extension.database_extension import db
        from internal.model import MessageAgentThought
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        cfg = GlobalControlConfigService().get_context_budget()
        prompt_days = max(1, int(cfg.get("agent_thought_prompt_days") or 7))
        delete_days = max(prompt_days + 1, int(cfg.get("agent_thought_days") or 90))
        now = _utcnow_naive()
        prompt_cutoff = now - timedelta(days=prompt_days)
        delete_cutoff = now - timedelta(days=delete_days)

        slimmed = 0
        for _ in range(_MAX_BATCHES):
            # message 列是 jsonb，历史上既有数组（转发消息）也有对象（`{}` 占位）；
            # jsonb_array_length 对 object 会直接报 "cannot get array length of a non-array"
            # （线上实测：整批清理因此失败并整任务重试，思考表膨胀到 409MB）。
            # 用 CASE 短路：非数组一律视为长度 0，保证任务幂等可重入。
            from sqlalchemy import case, literal

            message_length = case(
                (
                    func.jsonb_typeof(MessageAgentThought.message) == "array",
                    func.jsonb_array_length(MessageAgentThought.message),
                ),
                else_=literal(0),
            )
            ids = [
                row[0]
                for row in db.session.query(MessageAgentThought.id)
                .filter(
                    MessageAgentThought.created_at < prompt_cutoff,
                    message_length > 0,
                )
                .limit(_BATCH_SIZE)
                .all()
            ]
            if not ids:
                break
            db.session.query(MessageAgentThought).filter(
                MessageAgentThought.id.in_(ids)
            ).update({MessageAgentThought.message: []}, synchronize_session=False)
            db.session.commit()
            slimmed += len(ids)
            if len(ids) < _BATCH_SIZE:
                break

        deleted = 0
        for _ in range(_MAX_BATCHES):
            ids = [
                row[0]
                for row in db.session.query(MessageAgentThought.id)
                .filter(MessageAgentThought.created_at < delete_cutoff)
                .limit(_BATCH_SIZE)
                .all()
            ]
            if not ids:
                break
            db.session.query(MessageAgentThought).filter(
                MessageAgentThought.id.in_(ids)
            ).delete(synchronize_session=False)
            db.session.commit()
            deleted += len(ids)
            if len(ids) < _BATCH_SIZE:
                break

        # 上下文 artifact（超长工具结果全文）同样按保留期清理，避免 DB 无限膨胀。
        artifacts_deleted = 0
        try:
            from internal.model import ContextArtifact

            for _ in range(_MAX_BATCHES):
                ids = [
                    row[0]
                    for row in db.session.query(ContextArtifact.id)
                    .filter(ContextArtifact.created_at < delete_cutoff)
                    .limit(_BATCH_SIZE)
                    .all()
                ]
                if not ids:
                    break
                db.session.query(ContextArtifact).filter(
                    ContextArtifact.id.in_(ids)
                ).delete(synchronize_session=False)
                db.session.commit()
                artifacts_deleted += len(ids)
                if len(ids) < _BATCH_SIZE:
                    break
        except Exception:
            logger.warning("清理过期 context_artifact 失败", exc_info=True)

        result = {
            "slimmed": slimmed,
            "deleted": deleted,
            "artifacts_deleted": artifacts_deleted,
            "prompt_days": prompt_days,
            "delete_days": delete_days,
        }
        logger.info("思考记录保留清理完成: %s", result)
        return result
    except Exception:
        logger.exception("思考记录保留清理失败")
        raise self.retry()
