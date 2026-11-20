"""知识库 L2 深度解析任务（按需触发）。

**L1 / L2 的分工**（设计稿 §3.3）：
- L1（上传即跑）：让素材「能被找到」——关键帧 + ASR 即可检索；
- L2（按需/后台）：让素材「能被精细修改」——由 L1 命中帧定位时间窗口，
  只在窗口内按 0.5 秒/帧密抽并逐帧详述（**不重扫全片**）。

L2 由检索命中、用户显式要求等场景触发，**不做定时轮询**（长视频视觉详述最贵）。
窗口内新帧**新建 Segment**（`metadata.tier2_window=True`），与 L1 全片粗抽帧区分；
重复触发会先清理上一轮窗口片段与其帧（避免累积重复与配额泄漏）。
"""
import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    name="internal.task.knowledge_l2_tasks.build_document_l2_task",
    bind=True,
    max_retries=2,
    default_retry_delay=60,
    # 2026-11-20 实测故障：worker 在任务被接收后重启（DEV_RELOAD/整体重启）时，
    # 默认 acks_late=False 会在执行前 ack —— 预取缓冲中的任务被静默丢弃：
    # 日志只有 `received`，`parse_profile.tier2` 永久停在 running。
    # L2 本身幂等（`_clear_previous_l2_windows` 先清旧窗口），可安全用 acks_late
    # 让执行完成/失败前不 ack，worker 异常退出时消息重回队列。
    acks_late=True,
    reject_on_worker_lost=True,
    # 兜底：窗口化密抽正常远小于上限；超时收口，避免任务永久占用 worker。
    soft_time_limit=3300,
    time_limit=3600,
    track_started=True,
)
def build_document_l2_task(
    self, document_id: str, start_sec: float | None = None, end_sec: float | None = None
):
    """对指定文档执行 L2 深度解析。

    窗口化密抽：由 L1 命中帧的 time_offset 推导窗口；`start_sec` / `end_sec`
    均给出时按其显式区间。重复执行会先清理上一轮窗口片段与帧，不产生重复片段。
    """
    from app.http.module import injector
    from internal.service.knowledge_indexing_service import KnowledgeIndexingService

    logger.info(
        "L2 任务开始 document_id=%s start=%s end=%s retries=%s",
        document_id, start_sec, end_sec, self.request.retries,
    )
    indexing_service = injector.get(KnowledgeIndexingService)
    try:
        result = indexing_service.build_document_l2(
            document_id, start_sec=start_sec, end_sec=end_sec
        )
        logger.info("L2 任务完成 document_id=%s result=%s", document_id, str(result)[:200])
        return result
    except Exception as exc:
        logger.exception("L2 深度解析失败 document_id=%s", document_id)
        raise self.retry(exc=exc)


@shared_task(
    name="internal.task.knowledge_l2_tasks.reap_stale_l2_runs",
    bind=True,
    max_retries=1,
    default_retry_delay=120,
)
def reap_stale_l2_runs(self, stale_minutes: int = 15) -> dict:
    """把长期停在 running 的 L2 状态收敛为 error（消息丢失/worker 崩溃兜底）。

    背景（2026-11-20 实测）：单并发 worker 被长任务占用时，L2 消息可能长时间停在
    prefetch 缓冲；DEV_RELOAD 下任何 `.py` 变更会重启 worker，缓冲中的消息可能丢失，
    `parse_profile.tier2` 永久停在 running。`ensure_l2_triggerable` 只在用户**再次点击**
    时自愈，没人点击就会一直挂着。

    本任务（beat 每 10 分钟）把超时 running 标记为 error，让状态机回到可重试终态；
    不自动重新派发（避免坏文档无限重跑消耗视觉配额），由用户或调用方重新触发。
    """
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import func

    from app.http.module import injector
    from internal.model import KnowledgeDocument
    from internal.service.knowledge_indexing_service import _parse_l2_started_at
    from pkg.sqlalchemy import SQLAlchemy

    db = injector.get(SQLAlchemy)
    now = datetime.now(timezone.utc)
    reaped: list[dict] = []
    try:
        docs = (
            db.session.query(KnowledgeDocument)
            .filter(
                func.jsonb_extract_path_text(KnowledgeDocument.parse_profile, "tier2", "status")
                == "running"
            )
            .all()
        )
        for doc in docs:
            profile = dict(getattr(doc, "parse_profile", None) or {})
            tier2 = dict(profile.get("tier2") or {})
            started_at = _parse_l2_started_at(tier2.get("started_at"))
            if started_at is not None and (now - started_at) < timedelta(minutes=stale_minutes):
                continue
            tier2.update(
                {
                    "status": "error",
                    "error": "L2 深度解析执行超时或任务丢失，已由巡检收敛，可重新触发",
                    "finished_at": now.isoformat(),
                }
            )
            profile["tier2"] = tier2
            doc.parse_profile = profile
            reaped.append({"document_id": str(doc.id), "started_at": tier2.get("started_at")})
        if reaped:
            db.session.commit()
            logger.warning("L2 僵尸状态巡检收敛 %s 条: %s", len(reaped), reaped[:5])
        return {"reaped": len(reaped), "items": reaped[:20]}
    except Exception:
        logger.exception("L2 僵尸状态巡检失败")
        raise self.retry()
