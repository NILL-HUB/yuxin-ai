"""视频轻量剪辑的 Celery 任务（trim / concat / subtitle / reassemble）。

薄委托范式（与 knowledge_l2_tasks 一致）：任务体只做「取 service + 委托 + 重试」，
业务全在 VideoEditService。

**执行位置**（2026-10-13 按「重任务只在用户设备执行」重新划线）：
- `subtitle`：烧录要**重编码整条视频** → 本机执行（Celery 只做编排：构造负载 →
  桌面 bridge → 取回产物 → 落库 → 回填消息）。保持异步，用户不必等。
- `trim` / `concat` / `reassemble`：**流拷贝**（`-c copy`，秒级 IO，不重编码）→ 留服务端，
  避免把同一份素材先送到设备再传回来（带宽更贵），且不占 API 线程。

重试语义分层：
- `VideoEditError` 是业务失败（参数非法 / 素材不存在 / 字幕为空），**不重试**，
  重试只会重复失败并放大噪音；
- 其他异常（IO / 存储抖动）重试。

队列：走默认 `celery` 队列（不新建队列/容器）。理由见计划 §0：
剪辑是秒级 IO 操作，主 worker 镜像已内含 imageio_ffmpeg，无需专属消费者。
"""
from __future__ import annotations

import logging

from celery import shared_task

from internal.core.agent.execution_target_context import run_with_device_context

logger = logging.getLogger(__name__)

__all__ = [
    "video_concat_task",
    "video_subtitle_task",
    "video_trim_task",
    "video_reassemble_task",
    "render_video_draft_task",
]


def _load_service():
    """延迟导入重依赖（避免 Celery 启动期加载应用依赖）。"""
    from app.http.module import injector
    from internal.service.video_edit_service import VideoEditService

    return injector.get(VideoEditService)


def _load_account(account_id: str):
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService

    return injector.get(AccountService).get_account(UUID(str(account_id)))


def _load_draft_service():
    """延迟导入重依赖（与本模块其他任务同范式；测试替身经此注入）。"""
    from app.http.module import injector
    from internal.service.video_draft_service import VideoDraftService

    return injector.get(VideoDraftService)


def _delegate(self, action: str, fn, *, notify=None):
    """统一的重试/异常分层。业务失败不重试，其余交给 Celery 重试。

    ``notify`` 为失败回告回调（签名 ``notify(error_message: str) -> None``）：
    异步任务的失败此前**只进日志**——工具已回「已提交后台处理」，用户等到的却是
    永远没有结果（实测：字幕任务因素材无音轨失败，用户在对话里一无所知）。
    这里复用渲染链路的同一条通知通道把可读原因回告用户。
    """
    from internal.service.video_edit_service import VideoEditError

    try:
        return fn()
    except VideoEditError as exc:
        logger.warning("视频编辑业务失败 action=%s", action, exc_info=True)
        _safe_notify_failure(notify, str(exc))
        raise
    except Exception as exc:
        logger.exception("视频编辑失败 action=%s，将重试", action)
        # 事务卫生：SQL 失败会让事务进入 aborted 状态，不回滚则**重试与后续查询**
        # 全部撞 `current transaction is aborted`（实测：一次 uuid 解析失败把整条字幕
        # 任务带崩，报错信息只剩 InFailedSqlTransaction，掩盖了真正原因）。
        _rollback_session()
        raise self.retry(exc=exc)


def _rollback_session() -> None:
    """尽力回滚当前会话事务（失败忽略：回滚本身不应再抛错）。"""
    try:
        from internal.extension.database_extension import db

        rollback = getattr(db.session, "rollback", None)
        if callable(rollback):
            rollback()
    except Exception:
        logger.debug("回滚会话失败（忽略）", exc_info=True)


def _safe_notify_failure(notify, message: str) -> None:
    """调用失败回告回调；回调缺失或抛错都不影响任务本身的结果（尽力而为）。"""
    if notify is None:
        return
    try:
        notify(str(message or "视频处理失败"))
    except Exception:
        logger.warning("视频编辑失败回告失败（忽略）", exc_info=True)


def notify_video_edit_failed(
    *, account_id: str, name: str, error_message: str, tool: str,
) -> None:
    """把视频编辑的业务失败回告给用户（复用渲染链路的 document_index_notification 通道）。

    为什么必须做：工具层是「已提交后台处理」的异步语义，失败只进日志的话用户永远等不到
    结果、也不知道为什么——本函数让失败以可读文案出现在用户侧。
    """
    try:
        from uuid import UUID

        from app.http.module import injector
        from internal.lib.websocket_manager import ws_manager
        from internal.schema.document_index_notification_schema import (
            DocumentIndexNotificationSchema,
        )
        from internal.service.notification_service import NotificationService

        notification = injector.get(NotificationService).create_notification(
            user_id=UUID(str(account_id)),
            dataset_id=UUID(int=0),
            document_id=UUID(int=0),
            document_name=name or "视频处理",
            segment_count=0,
            index_duration=0.0,
            status="error",
            error_message=str(error_message or "视频处理失败")[:500],
        )
        payload = DocumentIndexNotificationSchema().dump(notification)
        ws_manager.emit_notification_to_user(
            str(account_id), payload, event="document_index_notification"
        )
        logger.info("视频编辑失败已回告 account_id=%s tool=%s", account_id, tool)
    except Exception:
        logger.warning("视频编辑失败回告推送失败 account_id=%s", account_id, exc_info=True)


def _notify_artifact(
    *, account_id: str, message_id: str, conversation_id: str,
    result: dict | None, tool: str,
) -> None:
    """把已就绪的成品回填到原对话消息（对话内成片预览）。

    失败不抛：任务本身已成功落库，回填只是「让用户不必去成品库翻」的增强，
    不应因推送失败把成功的任务标记成失败。
    """
    if not result:
        return
    artifact = result.get("artifact")
    if not artifact:
        logger.info("成品未生成可播放地址，跳过回填 tool=%s", tool)
        return

    from internal.service.artifact_notification_service import notify_artifact_ready

    notify_artifact_ready(
        account_id=account_id,
        message_id=message_id,
        conversation_id=conversation_id,
        artifact=artifact,
        tool=tool,
    )


@shared_task(
    name="internal.task.video_edit_tasks.video_trim_task",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def video_trim_task(
    self, knowledge_base_id: str, document_id: str,
    start_sec: float, end_sec, name: str, account_id: str, reencode: bool = False,
    message_id: str = "", conversation_id: str = "",
    segment_index: int = 0,
):
    """裁剪库内视频并存入成品库，完成后回填到原对话消息。

    `segment_index`（1-based）可选：>0 时按该素材第几段 L1 时间线段落裁剪
    （忽略 start/end 秒数）；<=0 则视为未选段，走手填秒数路径。
    """
    service = _load_service()
    account = _load_account(account_id)

    def _run():
        return service.trim_document(
            account=account, knowledge_base_id=knowledge_base_id,
            document_id=document_id, start_sec=start_sec, end_sec=end_sec,
            name=name, reencode=reencode,
            segment_index=int(segment_index or 0) if int(segment_index or 0) > 0 else None,
        )

    result = _delegate(
        self, "trim", _run,
        notify=lambda message: notify_video_edit_failed(
            account_id=account_id, name=name, error_message=message, tool="video_trim",
        ),
    )
    _notify_artifact(
        account_id=account_id, message_id=message_id, conversation_id=conversation_id,
        result=result, tool="video_trim",
    )
    return result


@shared_task(
    name="internal.task.video_edit_tasks.video_concat_task",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def video_concat_task(
    self, knowledge_base_id: str, document_ids: list, name: str, account_id: str,
    message_id: str = "", conversation_id: str = "",
):
    """按给定顺序拼接库内视频并存入成品库，完成后回填到原对话消息。"""
    service = _load_service()
    account = _load_account(account_id)

    def _run():
        return service.concat_documents(
            account=account, knowledge_base_id=knowledge_base_id,
            document_ids=list(document_ids or []), name=name,
        )

    result = _delegate(
        self, "concat", _run,
        notify=lambda message: notify_video_edit_failed(
            account_id=account_id, name=name, error_message=message, tool="video_concat",
        ),
    )
    _notify_artifact(
        account_id=account_id, message_id=message_id, conversation_id=conversation_id,
        result=result, tool="video_concat",
    )
    return result


@shared_task(
    name="internal.task.video_edit_tasks.video_subtitle_task",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def video_subtitle_task(
    self, knowledge_base_id: str, document_id: str, cues,
    name: str, account_id: str,
    message_id: str = "", conversation_id: str = "", device_id: str = "",
):
    """给库内视频烧录字幕并存入成品库，完成后回填到原对话消息（**烧录在用户电脑上执行**）。

    `cues` 为 None / 空列表时由 service 自动生成时间轴（复用已留存 ASR 时间轴，
    缺失则重跑 ASR）——这是「用户只说『给这个视频加字幕』」的正常路径。

    为什么烧录下放本机：字幕必须重编码才能烧进画面（无法 copy），属重任务；
    且设备自带中文字体，服务端不再依赖镜像里的 fonts-noto-cjk。
    Celery 仍保留异步语义（工具立刻返回「已提交」，完成后回填消息），只是把**算力**挪到设备。
    """
    service = _load_service()
    account = _load_account(account_id)

    def _run():
        from internal.core.tools.builtin_tools.providers.video_render_tools.local_render_runner import (
            burn_subtitles_on_local_device,
            fetch_local_artifact,
        )
        from internal.service.video_edit_service import VideoEditError

        payload = service.build_subtitle_payload(
            account=account, knowledge_base_id=knowledge_base_id,
            document_id=document_id, cues=list(cues or []) or None, name=name,
        )
        local = burn_subtitles_on_local_device(
            subtitle_payload=payload, account_id=account_id, name=payload["name"]
        )
        if not local.get("ok"):
            if local.get("unavailable"):
                raise VideoEditError(
                    f"{local.get('error')}。字幕烧录要重编码整条视频，只在你自己的电脑上执行；"
                    "请打开桌面客户端后重试。"
                )
            raise VideoEditError(local.get("error") or "本机字幕烧录失败")
        fetched = fetch_local_artifact(
            account_id=account_id, artifact_path=str(local.get("path") or "")
        )
        if not fetched.get("ok"):
            raise VideoEditError(f"取回本机字幕视频失败：{fetched.get('error')}")
        return service.store_local_artifact(
            account=account, content=fetched["content"], name=payload["name"]
        )

    result = _delegate(
        self, "subtitle",
        lambda: run_with_device_context(device_id, _run),
        notify=lambda message: notify_video_edit_failed(
            account_id=account_id, name=name, error_message=message, tool="video_subtitle",
        ),
    )
    _notify_artifact(
        account_id=account_id, message_id=message_id, conversation_id=conversation_id,
        result=result, tool="video_subtitle",
    )
    return result


@shared_task(
    name="internal.task.video_edit_tasks.video_reassemble_task",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def video_reassemble_task(
    self, knowledge_base_id: str, document_id: str, clips,
    name: str, account_id: str,
    message_id: str = "", conversation_id: str = "",
):
    """按时间线编排重建库内视频并存入成品库，完成后回填到原对话消息。

    `clips` 为有序编排片段（每项含 document_id / segment_index），
    由工具或前端编辑器提交；业务校验全在
    `VideoEditService.reassemble_document`（素材归属/序号越界/参数非法）。
    """
    service = _load_service()
    account = _load_account(account_id)

    def _run():
        return service.reassemble_document(
            account=account, knowledge_base_id=knowledge_base_id,
            document_id=document_id, clips=list(clips or []), name=name,
        )

    result = _delegate(
        self, "reassemble", _run,
        notify=lambda message: notify_video_edit_failed(
            account_id=account_id, name=name, error_message=message, tool="video_reassemble",
        ),
    )
    _notify_artifact(
        account_id=account_id, message_id=message_id, conversation_id=conversation_id,
        result=result, tool="video_reassemble",
    )
    return result


@shared_task(
    name="internal.task.video_edit_tasks.render_video_draft_task",
    bind=True,
    max_retries=0,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=1800,  # 30 分钟：覆盖长片；渲染在用户桌面端执行，服务端只编排+等待
)
def render_video_draft_task(
    self, draft_id: str, account_id: str, device_id: str = ""
):
    """草稿渲染（**算力在用户桌面端**，服务端经 bridge 编排并落库）。

    与 video_subtitle 同为「Celery 编排 → 桌面 bridge → 落库」范式；差异在
    **不重试**（max_retries=0）：渲染失败多为确定性原因（计划/素材/设备离线），
    重试只是重复失败；用户在工作台可见 ``draft.last_error``，重按渲染即可。
    失败同时经 ``notify_video_edit_failed`` 回告（用户可能在对话里而非工作台）。

    重入安全：本任务不校验 draft.status（由 ``start_render`` 在提交时把关），
    ``acks_late`` 重投时重复执行会覆盖成片——幂等。
    """
    service = _load_draft_service()
    account = _load_account(account_id)

    result = run_with_device_context(
        device_id,
        lambda: service.execute_render(account=account, draft_id=draft_id),
    )
    render = result.get("render") or {}
    if not render.get("ok"):
        draft = result.get("draft") or {}
        notify_video_edit_failed(
            account_id=account_id,
            name=str(draft.get("title") or "出片草稿"),
            error_message=str(render.get("error") or "渲染失败"),
            tool="video_render_draft",
        )
    return result
