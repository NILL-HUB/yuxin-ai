"""百炼视频生成的 Celery 任务：**异步提交 + 轮询回调**（2026-10-13 改造）。

旧实现：`bl video generate --download` 同步轮询，一个 worker 被百炼的排队/生成时间
绑住最长 55 分钟（实测峰值排队约 25 分钟）——第三方调用的长等待把 worker 线程占死。

现实现（两段式，长等待彻底消除）：
1. `bailian_video_generate_task`（秒级）：`--async` 提交 → 落一行 `ai_video_job` → 立即返回；
2. `poll_ai_video_jobs`（beat 每分钟）：只对**未完成**作业做一次秒级状态查询；
   - `succeeded` → 下载 → 入成品库 → 回填对话消息 → 置终态；
   - `failed` → 记录原因 + 通知用户 → 置终态；
   - 超期未完成 → 置 `expired` 并通知（不再无限等待）。

队列：走默认 `celery` 队列（每次调用都是短任务，无需专属队列/容器）。
重试语义：**不重试**（重试会重复提交、重复计费）。
"""
from __future__ import annotations

import logging
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from celery import shared_task

from internal.service.video_job_channel import is_http_channel

logger = logging.getLogger(__name__)

__all__ = [
    "VIDEO_JOB_CHANNELS",
    "bailian_video_generate_task",
    "submit_video_job_task",
    "poll_ai_video_jobs",
]

#: 作业通道全集（`ai_video_job.provider` 的合法取值，单一权威）
#: - `bailian`：百炼 `bl` CLI（既有）
#: - `ark` / `siliconflow`：HTTP 异步接口（2026-12-02 通用视频工具接入）
VIDEO_JOB_CHANNELS = ("bailian", "ark", "siliconflow")

# 单个作业的最长存活时间：超过即判 expired 并通知（避免「永远等一个不来的结果」）
_JOB_MAX_AGE_SECONDS = 3 * 60 * 60
# 轮询租约：updated_at 在此时长内的作业本轮跳过，避免 beat 重叠执行时重复查询/重复下载
_POLL_LEASE_SECONDS = 20
# 下载阶段最大尝试次数：百炼已出片，失败多为网络抖动；超过即判失败并通知
_DOWNLOAD_MAX_ATTEMPTS = 3


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _load_service():
    """延迟导入重依赖（避免 Celery 启动期加载应用依赖）。"""
    from app.http.module import injector
    from internal.service.bailian_video_service import BailianVideoService

    return injector.get(BailianVideoService)


def _load_account(account_id: str):
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService

    return injector.get(AccountService).get_account(UUID(str(account_id)))


def _load_db():
    """取全局 SQLAlchemy 扩展（与其它任务模块同一口径：BaseService 未绑定 db 属性）。"""
    from internal.extension.database_extension import db

    return db


def _notify_failed(*, account_id: str, name: str, error_message: str) -> None:
    """失败通知（与剪辑链路共用同一通道；通知失败不抛，不影响作业状态推进）。"""
    try:
        from internal.task.video_edit_tasks import notify_video_edit_failed

        notify_video_edit_failed(
            account_id=account_id, name=name, error_message=error_message,
            tool="bailian_video_generate",
        )
    except Exception:  # noqa: BLE001
        logger.warning("百炼视频失败通知发送失败 account_id=%s", account_id, exc_info=True)


def _find_active_job_for_message(db, account_id: str, message_id: str):
    """同一消息已有未终态作业时返回它（acks_late 重投幂等键）。

    返回 None 表示没有可复用的作业，允许继续提交。
    """
    if not str(message_id or "").strip():
        return None
    from internal.model import AiVideoJob

    try:
        return (
            db.session.query(AiVideoJob)
            .filter(
                AiVideoJob.account_id == account_id,
                AiVideoJob.message_id == str(message_id),
                # 幂等键按**通道**隔离：同一消息可能先后用不同供应商重试，
                # 若只按 bailian 过滤会把方舟作业误认为不存在（反之亦然）。
                AiVideoJob.provider.in_(list(VIDEO_JOB_CHANNELS)),
                AiVideoJob.status.notin_(AiVideoJob.TERMINAL_STATUSES),
            )
            .order_by(AiVideoJob.created_at.desc())
            .first()
        )
    except Exception:  # noqa: BLE001 - 查询失败按无既有作业处理，不阻止正常提交
        logger.warning("AI 视频幂等查询失败 message_id=%s", message_id, exc_info=True)
        return None


@shared_task(
    name="internal.task.bailian_video_tasks.bailian_video_generate_task",
    bind=True,
    max_retries=0,
    acks_late=True,
    reject_on_worker_lost=True,
)
def bailian_video_generate_task(
    self,
    prompt: str,
    name: str,
    model: str,
    duration: int,
    resolution: str,
    ratio: str,
    image_url: str,
    account_id: str,
    message_id: str = "",
    conversation_id: str = "",
):
    """提交百炼视频生成任务并**立即返回**（不等待出片）。

    返回 ``{job_id, task_id, status: "submitted"}``；真正的出片由 `poll_ai_video_jobs`
    轮询完成后入库并回填对话消息。

    **可靠性（2026-11-20）**：任务带外部提交（供应商计费）+ 用户可见产物。
    默认 acks_late=False 时 worker 重启会在执行前 ack → 消息静默丢失 →
    用户永远等不到视频且无任何记录可排查。改为：
    - `acks_late=True`：执行完成/失败前不 ack，worker 异常退出时消息重投；
    - 幂等：同一 `message_id` 已有未终态作业时直接复用（重投不重复提交供应商）；
    - outbox：**先落库占位（task_id 为空）再外调**，外调失败标记 failed，
      保证任何时刻都能查到「提交过什么、卡在哪一步」。
    """
    from internal.model import AiVideoJob

    service = _load_service()
    db = _load_db()

    existing = _find_active_job_for_message(db, account_id, message_id)
    if existing is not None:
        logger.info(
            "百炼视频作业已存在（同消息），复用 job_id=%s status=%s",
            existing.id, existing.status,
        )
        return {
            "job_id": str(existing.id),
            "task_id": existing.task_id,
            "status": str(existing.status),
            "skipped": "duplicate",
        }

    # outbox：先落库占位（task_id 空串不受部分唯一索引约束），再调用供应商；
    # 失败也会留下 failed 记录，便于用户/运维看到失败原因。
    job = AiVideoJob(
        account_id=account_id,
        provider="bailian",
        task_id="",
        model=str(model or ""),
        prompt=str(prompt or ""),
        name=str(name or "").strip() or "百炼生成视频",
        status=AiVideoJob.STATUS_SUBMITTED,
        message_id=str(message_id or ""),
        conversation_id=str(conversation_id or ""),
    )
    db.session.add(job)
    db.session.commit()

    try:
        submitted = service.submit_task(
            prompt=prompt, model=model, duration=int(duration or 0),
            resolution=resolution, ratio=ratio, image_url=image_url,
        )
    except Exception as exc:  # noqa: BLE001 - 外调失败：留痕并通知，避免无记录
        job.status = AiVideoJob.STATUS_FAILED
        job.error = str(exc)[:500]
        try:
            db.session.commit()
        except Exception:  # noqa: BLE001
            db.session.rollback()
        logger.warning("百炼视频提交失败 job_id=%s", job.id, exc_info=True)
        _notify_failed(
            account_id=str(account_id),
            name=str(name or "百炼生成视频"),
            error_message=f"提交视频生成失败：{str(exc)[:200]}",
        )
        raise

    job.task_id = str(submitted.get("task_id") or "")
    job.model = str(submitted.get("model") or model or "")
    try:
        db.session.commit()
    except Exception:  # noqa: BLE001 - 同一 task_id 重复提交：回滚并复用既有作业
        db.session.rollback()
        existing = (
            db.session.query(AiVideoJob)
            .filter(
                AiVideoJob.provider == "bailian",
                AiVideoJob.task_id == str(submitted.get("task_id") or ""),
            )
            .one_or_none()
        )
        if existing is None:
            raise
        job = existing
        logger.info("百炼视频作业已存在，复用 job_id=%s", job.id)

    return {
        "job_id": str(job.id),
        "task_id": job.task_id,
        "status": str(job.status),
    }


@shared_task(
    name="internal.task.bailian_video_tasks.submit_video_job_task",
    bind=True,
    max_retries=0,
    acks_late=True,
    reject_on_worker_lost=True,
)
def submit_video_job_task(
    self,
    channel: str,
    model: str,
    prompt: str,
    image_urls: list | None = None,
    duration: int = 0,
    resolution: str = "",
    ratio: str = "",
    extra: dict | None = None,
    account_id: str = "",
    name: str = "",
    message_id: str = "",
    conversation_id: str = "",
):
    """**通用**视频作业提交（多通道；`video_generate` 工具的唯一派发目标）。

    与 `bailian_video_generate_task` 的区别：后者只走百炼 CLI；本任务按 `channel`
    分派——`bailian` 复用既有 CLI 提交，`ark`/`siliconflow` 走 `video_job_channel`
    的 HTTP 提交。落库仍是同一张 `ai_video_job`、轮询仍是 `poll_ai_video_jobs`。

    可靠性沿用百炼任务同一口径：`acks_late` + 同消息幂等 + outbox 先落库再外调。
    """
    from internal.model import AiVideoJob
    from internal.service.video_job_channel import is_http_channel

    channel_value = str(channel or "").strip().lower()
    if channel_value not in VIDEO_JOB_CHANNELS:
        raise ValueError(
            f"未知视频通道 {channel_value!r}（可选：{list(VIDEO_JOB_CHANNELS)}）"
        )

    service = _load_service()
    db = _load_db()

    existing = _find_active_job_for_message(db, account_id, message_id)
    if existing is not None:
        logger.info(
            "视频作业已存在（同消息），复用 job_id=%s channel=%s status=%s",
            existing.id, existing.provider, existing.status,
        )
        return {
            "job_id": str(existing.id),
            "task_id": existing.task_id,
            "status": str(existing.status),
            "skipped": "duplicate",
        }

    job = AiVideoJob(
        account_id=account_id,
        provider=channel_value,
        task_id="",
        model=str(model or ""),
        prompt=str(prompt or ""),
        name=str(name or "").strip() or "AI 生成视频",
        status=AiVideoJob.STATUS_SUBMITTED,
        message_id=str(message_id or ""),
        conversation_id=str(conversation_id or ""),
    )
    db.session.add(job)
    db.session.commit()

    try:
        if is_http_channel(channel_value):
            from internal.service.video_job_channel import submit_http_video_task

            submitted = submit_http_video_task(
                provider=channel_value,
                model=str(model or ""),
                prompt=str(prompt or ""),
                image_urls=list(image_urls or []),
                duration=int(duration or 0),
                resolution=str(resolution or ""),
                ratio=str(ratio or ""),
                extra=dict(extra or {}),
            )
        else:
            submitted = service.submit_task(
                prompt=prompt,
                model=model,
                duration=int(duration or 0),
                resolution=resolution,
                ratio=ratio,
                image_url=next(iter(image_urls or []), ""),
            )
    except Exception as exc:  # noqa: BLE001 - 外调失败：留痕并通知，避免无记录
        job.status = AiVideoJob.STATUS_FAILED
        job.error = str(exc)[:500]
        try:
            db.session.commit()
        except Exception:  # noqa: BLE001
            db.session.rollback()
        logger.warning("视频作业提交失败 job_id=%s channel=%s", job.id, channel_value, exc_info=True)
        _notify_failed(
            account_id=str(account_id),
            name=str(name or "AI 生成视频"),
            error_message=f"提交视频生成失败：{str(exc)[:200]}",
        )
        raise

    job.task_id = str(submitted.get("task_id") or "")
    job.model = str(submitted.get("model") or model or "")
    try:
        db.session.commit()
    except Exception:  # noqa: BLE001 - 同一通道 task_id 重复提交：回滚并复用既有作业
        db.session.rollback()
        existing = (
            db.session.query(AiVideoJob)
            .filter(
                AiVideoJob.provider == channel_value,
                AiVideoJob.task_id == str(submitted.get("task_id") or ""),
            )
            .one_or_none()
        )
        if existing is None:
            raise
        job = existing
        logger.info("视频作业已存在，复用 job_id=%s", job.id)

    return {
        "job_id": str(job.id),
        "task_id": job.task_id,
        "status": str(job.status),
    }


@shared_task(
    name="internal.task.bailian_video_tasks.poll_ai_video_jobs",
    bind=True,
    max_retries=0,
)
def poll_ai_video_jobs(self, limit: int = 20):
    """轮询未完成的 AI 视频作业：查状态 →（成功）下载入库回填 /（失败）通知。

    **每次只做秒级查询**，不再有任何长等待——这是「第三方调用不绑线程」的关键。
    """
    from internal.model import AiVideoJob

    service = _load_service()
    db = _load_db()
    now = _utcnow_naive()
    lease_before = now - timedelta(seconds=_POLL_LEASE_SECONDS)

    jobs = (
        db.session.query(AiVideoJob)
        .filter(AiVideoJob.status.in_([AiVideoJob.STATUS_SUBMITTED, AiVideoJob.STATUS_RUNNING]))
        .filter(AiVideoJob.updated_at <= lease_before)
        .order_by(AiVideoJob.created_at.asc())
        .limit(max(1, int(limit)))
        .all()
    )
    if not jobs:
        return {"polled": 0}

    progressed = 0
    for job in jobs:
        job_id = job.id
        try:
            progressed += _advance_job(job_id=job_id, service=service, db=db, now=now)
        except Exception:  # noqa: BLE001 - 单个作业异常不阻断其它作业
            logger.warning("AI 视频作业轮询失败 job_id=%s", job_id, exc_info=True)
            db.session.rollback()
    return {"polled": len(jobs), "progressed": progressed}


def _query_job(*, service, job) -> dict:
    """按作业通道查询状态（**通道分派唯一入口**）。

    - 百炼：走 `BailianVideoService.query_task`（CLI 封装，秒级）
    - HTTP 通道（ark / siliconflow）：走 `video_job_channel.query_http_video_job`

    为什么需要分派而不是统一成一个 HTTP 客户端：百炼的 `bl` CLI 已封装鉴权与
    下载语义，重写成 HTTP 属于「为统一而统一」；新增的方舟/SiliconFlow 是标准
    HTTP 异步接口。两者在**作业表与轮询器**层面统一，通道内部各用原生形态。
    """
    provider = str(getattr(job, "provider", "") or "").strip().lower()
    if is_http_channel(provider):
        from internal.service.video_job_channel import query_http_video_job

        return query_http_video_job(
            provider=provider,
            model=str(getattr(job, "model", "") or ""),
            task_id=str(getattr(job, "task_id", "") or ""),
        )
    return service.query_task(job.task_id)


def _download_job(*, service, job, result: dict, dest) -> None:
    """按作业通道取回成品（**下载分派唯一入口**，仅在已确认 succeeded 后调用）。"""
    provider = str(getattr(job, "provider", "") or "").strip().lower()
    if is_http_channel(provider):
        from internal.service.video_job_channel import download_video_url

        video_url = str((result or {}).get("video_url") or "").strip()
        if not video_url:
            raise RuntimeError("供应商已成功但未返回视频地址，无法取回成品")
        download_video_url(video_url, dest)
        return
    service.download_task(job.task_id, dest)


def _reattach(db, job_id):
    """重新查询作业，保证对象**附着在当前 scoped session** 上。

    为什么必须这么做（2026-10-13 实测缺陷）：`store_render_output` 等 BaseService 方法内部
    走 `auto_commit()`，提交后会把 scoped session **remove** 掉；此时先前查询得到的 job 实例
    变成 detached，后续 `job.status = ...` + `commit()` 会**静默写不进库**——表现为作业状态
    永远停在 running、每分钟重复下载同一产物并重复入库（实测产生 3 份重复成品）。
    修法：每次改动前重新查询一次（与 BaseService.update 里「先重新 attach」同一教训）。
    """
    from internal.model import AiVideoJob

    return db.session.query(AiVideoJob).filter(AiVideoJob.id == job_id).one_or_none()


def _charge_video_job(*, job_id, db) -> None:
    """出片成功后按**实际时长**计费（模型池按秒计价）。

    - 量：`duration_seconds`（供应商返回的实际时长；拿不到回退请求 duration，
      再兜底 5 秒——与各家默认时长一致）；
    - 幂等：`billing_charged` 标记，轮询重试/多 worker 不会重复扣；
    - 失败不阻断：作业已成功入库，扣费异常只记 warning。
    """
    from internal.model import AiVideoJob

    job = _reattach(db, job_id)
    if job is None or bool(job.billing_charged):
        return
    seconds = int(getattr(job, "duration_seconds", 0) or 0) or 5
    try:
        from internal.extension.database_extension import db as runtime_db
        from internal.model.resource_pool_entity import ResourcePoolConfig
        from internal.service.resource_billing_service import charge_resource

        resource = (
            runtime_db.session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.model_name == str(job.model or ""),
                ResourcePoolConfig.model_type == "video_generation",
            )
            .order_by(ResourcePoolConfig.priority.desc())
            .first()
        )
        if resource is None:
            logger.info("视频作业跳过计费：模型池无匹配资源 model=%s", job.model)
        else:
            charge_resource(
                str(job.account_id),
                resource_id=str(resource.id),
                quantity=seconds,
                unit="second",
                source_type="video_generation",
                feature_key="video_generation",
                resource_kind="video_generation",
                task_id=str(job.message_id or job.id),
                description=f"视频生成：{seconds} 秒",
                tool_name="video_generate",
                provider=str(resource.provider or ""),
            )
        job.billing_charged = True
        db.session.commit()
    except Exception:  # noqa: BLE001 - 计费失败不影响已出片
        logger.warning("视频作业计费失败 job_id=%s", job_id, exc_info=True)


def _advance_job(*, job_id, service, db, now) -> int:
    """推进单个作业；返回 1 表示状态有变化（含进入终态）。"""
    from internal.model import AiVideoJob

    job = _reattach(db, job_id)
    if job is None:
        return 0

    # 超期：不再无限等待（百炼侧长时间排队/卡住时也要给用户明确结果）
    age = (now - job.created_at).total_seconds() if job.created_at else 0
    if age > _JOB_MAX_AGE_SECONDS:
        job.status = AiVideoJob.STATUS_EXPIRED
        job.error = "任务超期未完成（可能长时间排队），请稍后重试"
        job.finished_at = now
        job.updated_at = now
        db.session.commit()
        _notify_failed(account_id=str(job.account_id), name=job.name, error_message=job.error)
        return 1

    # outbox 占位（task_id 为空）= 供应商提交尚未完成/进程在回填前退出：
    # 此时不能拿空 task_id 去查供应商（会报错并误标 failed）。续租等待；
    # 若提交阶段本身卡死，上面的超期分支会把它收敛为 expired。
    if not str(job.task_id or "").strip():
        job.updated_at = now
        db.session.commit()
        return 0

    result = _query_job(service=service, job=job)
    status = str(result.get("status") or "unknown")

    if status in {"pending", "running"}:
        if status == "running" and job.status != AiVideoJob.STATUS_RUNNING:
            job.status = AiVideoJob.STATUS_RUNNING
        job.updated_at = now  # 租约：本轮已查过，下轮再查
        db.session.commit()
        return 0

    if status != "succeeded":
        job.status = AiVideoJob.STATUS_FAILED
        job.error = str(result.get("message") or "供应商侧任务失败")
        job.finished_at = now
        job.updated_at = now
        db.session.commit()
        _notify_failed(account_id=str(job.account_id), name=job.name, error_message=job.error)
        return 1

    # 成功：下载 → 入库 → 回填（下载是分钟级，但只在**已确认成功**后发生）
    # 下载失败按**次数预算**收敛：网络抖动可自愈，参数/权限类硬错误不会无限重试
    # （实测教训：下载参数写错时旧实现每 60s 重试一次、用户要等 3 小时超期才收到失败）
    task_id, job_name, account_id = job.task_id, job.name, str(job.account_id)
    # 供应商返回的实际时长（按秒计费的判据）；拿不到时保留 0 → 计费回退默认 5 秒
    reported_seconds = int(result.get("duration") or result.get("duration_seconds") or 0)
    try:
        with tempfile.TemporaryDirectory(prefix="ai-video-download-") as work:
            output = Path(work) / "output.mp4"
            _download_job(service=service, job=job, result=result, dest=output)
            account = _load_account(account_id)
            stored = service.store_video(account=account, video_path=output, name=job_name)
    except Exception as exc:  # noqa: BLE001 - 下载/入库失败都要可读回告
        job = _reattach(db, job_id)  # 入库路径可能已 remove session：改状态前重新附着
        if job is None:
            return 0
        job.attempts = int(job.attempts or 0) + 1
        job.error = f"取回视频失败（第 {job.attempts} 次）：{exc}"
        job.updated_at = now
        if job.attempts >= _DOWNLOAD_MAX_ATTEMPTS:
            job.status = AiVideoJob.STATUS_FAILED
            job.finished_at = now
            db.session.commit()
            _notify_failed(
                account_id=str(job.account_id), name=job.name, error_message=job.error
            )
            return 1
        db.session.commit()
        logger.warning(
            "AI 视频下载失败将重试 job_id=%s attempts=%s err=%s",
            job.id, job.attempts, exc,
        )
        return 0

    job = _reattach(db, job_id)  # 同上：store_video 会 remove session，必须先重新附着
    if job is None:
        return 0
    job.status = AiVideoJob.STATUS_SUCCEEDED
    job.document_id = stored.get("document_id")
    job.error = ""
    job.duration_seconds = reported_seconds or int(getattr(job, "duration_seconds", 0) or 0)
    job.finished_at = now
    job.updated_at = now
    db.session.commit()

    # **出片成功才计费**（2026-12-03 补）：视频模型在模型池里按秒计价
    # （Seedance 3.02 元/秒），但此前整条异步链路没有任何计费调用——
    # 提交时不扣是对的（失败不能收费），成功时必须按实际秒数落账。
    _charge_video_job(job_id=job_id, db=db)

    from internal.task.video_edit_tasks import _notify_artifact

    _notify_artifact(
        account_id=str(job.account_id),
        message_id=job.message_id,
        conversation_id=job.conversation_id,
        result=stored,
        tool="bailian_video_generate",
    )
    logger.info("百炼视频作业完成 job_id=%s document_id=%s", job.id, job.document_id)
    return 1
