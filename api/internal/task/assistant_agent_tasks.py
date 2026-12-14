"""用户对话的后台执行任务（detached chat）。

核心语义
--------
- 用户提交后，Agent 在 Celery worker 中独立执行，不再与 HTTP SSE 连接同生命周期；
- 每一帧写入 ``ChatRunService`` 的事件日志，HTTP SSE 只是订阅者；
- 客户端断开只取消订阅，任务继续；显式 stop 才取消；
- 终态（answer / thoughts / billing / memory）由 ``AssistantAgentService.chat``
  自身的收尾逻辑完成——本任务只负责「把它消费到终态」并维护 run 状态。
"""

from __future__ import annotations

import copy
import json
import logging
import threading
import time
from typing import Any
from uuid import UUID

from celery import shared_task

logger = logging.getLogger(__name__)

_PREVIEW_FLUSH_SECONDS = 1.0

_EVENT_STOP = "stop"
_EVENT_ERROR = "error"
_EVENT_BILLING_CANCELLED = "billing_cancelled"
_EVENT_AGENT_START = "agent_start"
_EVENT_AGENT_MESSAGE = "agent_message"


def _stall_transition(
    *,
    idle_seconds: float,
    stalled: bool,
    has_pending_confirmation: bool,
    threshold: float,
) -> bool | None:
    """stall 状态迁移：True=标记 stalled，False=清除，None=保持不变。

    等待用户审批不算无进展（ZCode waitingForPermission 同语义）；只有真实
    无帧且非审批等待才标记。纯函数便于测试（无需等 15 分钟真机）。
    """
    if has_pending_confirmation:
        return False if stalled else None
    if idle_seconds >= threshold:
        return True if not stalled else None
    return False if stalled else None


def _has_pending_confirmation(message_id: str) -> bool:
    """该消息是否有等待用户处理的审批（等待审批不算“无进展”）。"""
    if not message_id:
        return False
    try:
        from internal.extension.database_extension import db as _db
        from internal.model import ToolConfirmation

        row = (
            _db.session.query(ToolConfirmation.id)
            .filter(
                ToolConfirmation.message_id == UUID(str(message_id)),
                ToolConfirmation.status == "pending",
            )
            .first()
        )
        return row is not None
    except Exception:
        return False


def _resolve_parent_run_for_child(conversation_id: str):
    """子会话（sub_agent）→ 父 run 的镜像目标；非子会话返回 None。

    返回 ``(parent_run_id, task_id, agent_name)`` 或 None。
    为什么需要：子代理跑在**独立子会话**里，进度事件只写子会话的 run；用户在
    主会话（完整面板/组件）只看得到最终汇总，看不到任何工作步骤。
    """
    cid = str(conversation_id or "").strip()
    if not cid:
        return None
    try:
        from uuid import UUID

        from app.http.module import injector
        from pkg.sqlalchemy import SQLAlchemy
        from sqlalchemy import text as _text

        from internal.service.chat_run_service import ChatRunService

        db = injector.get(SQLAlchemy)
        row = db.session.execute(
            _text(
                "select parent_message_id::text, root_conversation_id::text, task_id,"
                " coalesce(agent_name,'') from task_session"
                " where child_conversation_id = :c order by created_at desc limit 1"
            ),
            {"c": UUID(cid)},
        ).first()
        if not row:
            return None
        parent_message_id, root_conversation_id, task_id, agent_name = row
        run_service = injector.get(ChatRunService)
        parent = run_service.get_active_for_conversation(str(root_conversation_id))
        if not parent or not parent.get("run_id"):
            return None
        return (str(parent["run_id"]), str(task_id or ""), str(agent_name or ""))
    except Exception:
        logger.debug("解析子会话父 run 失败（跳过镜像）: conv=%s", conversation_id, exc_info=True)
        return None


def _mirror_progress_frame(frame: str, *, agent_id: str, agent_name: str) -> str | None:
    """给子会话的进度帧打上 agent 归属，返回可写入父 run 的帧（非进度帧返回 None）。"""
    event, data = _parse_frame(frame)
    if str(event) != "agent_progress" or not data:
        return None
    try:
        payload = copy.deepcopy(data)
        progress = dict(payload.get("progress") or {})
        progress["agent_id"] = str(agent_id)
        if agent_name:
            progress["agent_name"] = str(agent_name)
        payload["progress"] = progress
        return (
            "event: "
            + str(event)
            + "\ndata:"
            + json.dumps(payload, ensure_ascii=False)
            + "\n\n"
        )
    except Exception:
        logger.debug("构造父 run 镜像帧失败", exc_info=True)
        return None


def _parse_frame(frame: str) -> tuple[str, dict[str, Any]]:
    """把一帧 SSE 解析成 (event, data)；解析失败返回 ('', {})。"""
    event = ""
    data_text = ""
    for raw_line in str(frame or "").splitlines():
        line = raw_line.strip()
        if line.startswith("event:"):
            event = line[len("event:"):].strip()
        elif line.startswith("data:"):
            payload = line[len("data:"):].strip()
            data_text = f"{data_text}\n{payload}" if data_text else payload
    if not event or not data_text:
        return event, {}
    try:
        data = json.loads(data_text)
    except Exception:
        return event, {}
    return event, data if isinstance(data, dict) else {}


def _start_work_item(work_item_id: str) -> None:
    if not work_item_id:
        return
    try:
        from internal.extension.database_extension import db
        from internal.extension.redis_extension import redis_client
        from internal.service.work_item_service import STATE_RUNNING, WorkItemService

        WorkItemService(db=db, redis_client=redis_client).transition(
            work_item_id, STATE_RUNNING, "对话任务开始执行", actor_type="system"
        )
    except Exception:
        logger.warning("同步对话工作项开始状态失败 work_item=%s", work_item_id, exc_info=True)


def _send_email_reply_if_needed(
    email_outbox_id: str,
    *,
    message_id: str,
    conversation_id: str,
    status_code: str,
    error: str = "",
    reply_to: str = "",
) -> None:
    """邮件触发的 run 完成后，把结果回信到同一邮件线程。

    用户回复邮件 → 小钰执行 → 小钰回信 → 用户可继续回复，形成多轮闭环。
    失败只记录，不影响 run 本身。
    """
    outbox_id = str(email_outbox_id or "").strip()
    if not outbox_id:
        return
    answer = ""
    if message_id:
        try:
            from uuid import UUID

            from internal.extension.database_extension import db
            from internal.model import Message

            msg = (
                db.session.query(Message)
                .filter(Message.id == UUID(str(message_id)))
                .one_or_none()
            )
            if msg is not None:
                answer = str(msg.answer or "")
        except Exception:
            logger.warning(
                "读取邮件任务回答失败 message_id=%s", message_id, exc_info=True
            )
    try:
        from internal.service.proactive_email_service import ProactiveEmailService

        ProactiveEmailService().send_agent_reply(
            outbox_id=outbox_id,
            answer=answer,
            error=error if status_code != "completed" else "",
            conversation_id=str(conversation_id or ""),
            reply_to=str(reply_to or ""),
        )
    except Exception:
        logger.warning("邮件任务回信失败 outbox=%s", outbox_id, exc_info=True)


def _finish_work_item(work_item_id: str, status: str, error: str = "") -> None:
    """把 chat run 终态同步到工作项；失败只记录，不影响 run 本身。"""
    if not work_item_id:
        return
    try:
        from internal.extension.database_extension import db
        from internal.extension.redis_extension import redis_client
        from internal.service.work_item_labels import describe_chat_run_transition
        from internal.service.work_item_service import (
            STATE_CANCELLED,
            STATE_DONE,
            STATE_FAILED,
            WorkItemService,
        )

        target = {"completed": STATE_DONE, "failed": STATE_FAILED, "cancelled": STATE_CANCELLED}.get(
            str(status or "")
        )
        if target is None:
            return
        WorkItemService(db=db, redis_client=redis_client).transition(
            work_item_id,
            target,
            error or describe_chat_run_transition(status),
            summary=(error or "")[:4000] or None,
            actor_type="system",
        )
    except Exception:
        logger.warning("同步对话工作项失败 work_item=%s status=%s", work_item_id, status, exc_info=True)



def _ensure_message_for_failed_run(*, req, account, conversation_id: str = "", error: str = "") -> str:
    """message 尚未落库就失败的兜底：补建一条只含 query 的 message 并返回 id。

    为什么需要（2026-12-14 AB 实测 P0）：设备校验（`_resolve_conversation_device`）
    等前置步骤跑在 message 创建之前，失败时 `run.message_id` 为空，
    `finalize_interrupted_message` 对空 id 直接跳过 → 前端拿到 failed run 却**没有
    任何 message 可渲染**（界面空白）。补建后统一由 `finalize_interrupted_message`
    写失败文案与终态，不另造一套话术。

    失败安全：本函数任何异常都吞掉并返回空串（不能让兜底本身把 run 再搞挂）。
    """
    try:
        from uuid import UUID

        from internal.entity.conversation_entity import InvokeFrom, MessageStatus
        from internal.extension.database_extension import db
        from internal.model import Conversation, Message

        # 优先用调用方算好的权威会话 id；req 在 new_conversation 场景下为空
        #（会话由后端新建，id 只在 run 状态里），只作次选。
        conversation_id = (
            str(conversation_id or "").strip()
            or str(getattr(getattr(req, "conversation_id", None), "data", "") or "").strip()
        )
        if not conversation_id:
            return ""
        conv = (
            db.session.query(Conversation)
            .filter(Conversation.id == UUID(conversation_id))
            .one_or_none()
        )
        if conv is None:
            return ""
        query = str(getattr(getattr(req, "query", None), "data", "") or "")
        image_urls = getattr(getattr(req, "image_urls", None), "data", None) or []
        message = Message(
            app_id=conv.app_id,
            conversation_id=conv.id,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            created_by=account.id,
            query=query,
            image_urls=image_urls,
            status=MessageStatus.NORMAL.value,
        )
        db.session.add(message)
        db.session.commit()
        logger.info(
            "失败补建 message conversation=%s message=%s error=%s",
            conversation_id,
            getattr(message, "id", ""),
            str(error or "")[:120],
        )
        return str(getattr(message, "id", "") or "")
    except Exception:  # noqa: BLE001 - 兜底失败不影响 run 终态
        try:
            from internal.extension.database_extension import db as _db

            _db.session.rollback()
        except Exception:
            pass
        logger.warning("失败补建 message 出错（忽略）", exc_info=True)
        return ""


def _execute_chat_run(
    *,
    run_service,
    service,
    account,
    req,
    run_id: str,
    resume: bool = False,
    work_item_id: str = "",
    email_outbox_id: str = "",
    email_reply_to: str = "",
) -> dict:
    """把一次 chat 生成器消费到终态（可单测的纯执行段）。"""
    from internal.entity.conversation_entity import InvokeFrom

    conversation_id = ""
    message_id = ""
    answer_preview = ""
    saw_stop = False
    last_error = ""
    last_error_code = ""
    last_failure_kind = ""
    last_retryable = None
    last_resume_token = None
    last_preview_flush = time.monotonic()
    last_touch = time.monotonic()
    last_cancel_check = 0.0
    # 生命周期（对齐 ZCode）：
    # - 默认没有墙钟硬顶（长任务可以合法跑很久）；
    # - 无进展只标 stalled 提醒，不终止；
    # - admin 显式配置 agent_hard_runtime_seconds>0 时才启用绝对硬截止。
    from internal.core.agent.entities.agent_entity import (
        resolve_agent_hard_runtime_seconds,
        resolve_agent_stall_warning_seconds,
    )

    hard_runtime_seconds = resolve_agent_hard_runtime_seconds()
    stall_warning_seconds = resolve_agent_stall_warning_seconds()
    timeout_error = (
        f"任务超过绝对硬上限（{hard_runtime_seconds} 秒），已强制停止。"
        "该上限由管理员显式配置；默认不设硬顶。"
    )
    timeout_event = threading.Event()
    timed_out = {"value": False}
    # 真实进展 = 收到执行帧；watchdog 自己写 status 不算进展。
    progress_state = {"last_frame_at": time.monotonic(), "stalled": False}

    def _publish_preview(force: bool = False) -> None:
        nonlocal last_preview_flush
        now = time.monotonic()
        if not force and now - last_preview_flush < _PREVIEW_FLUSH_SECONDS:
            return
        last_preview_flush = now
        if answer_preview:
            run_service.update_progress(
                run_id,
                conversation_id=conversation_id,
                message_id=message_id,
                answer_preview=answer_preview,
            )

    try:
        run_service.mark_running(run_id)
        # 把 run_id 挂到请求对象上：service 建好会话后要立即回写 run，
        # 让状态栏/任务卡片/会话列表在规划阶段（agent_start 之前）就有目标。
        try:
            setattr(req, "_run_id", run_id)
        except Exception:
            logger.debug("req 不支持附加 run_id（忽略）", exc_info=True)
        chat_stream = service.chat(
            req,
            account,
            invoke_from=InvokeFrom.ASSISTANT_AGENT.value,
            # 断点续跑的权威线程标识（2026-12-05 审计补）：由 resume 路由从
            # `resume_token["thread_id"]` 透传过来，在 `run_assistant_agent_chat`
            # 装配 req 时挂在 `req.checkpoint_thread_id` 上。
            # 不传的话 service 只能靠 `_is_checkpoint_by_conversation_enabled()`
            # 重新推导，checkpoint 开关关闭时续跑会退化成新会话重跑（步骤全部重做）。
            # ⚠️ 本函数作用域没有 `payload`（它只接收已装配好的 req），
            # 所以只能从 req 读——此前误写成 `payload.get(...)` 会直接 NameError。
            checkpoint_thread_id=str(
                getattr(req, "checkpoint_thread_id", "") or ""
            ),
            resume=resume,
        )

        def _watch_timeout() -> None:
            """绝对硬上限（仅 admin 显式配置 >0 时启用）。"""
            if timeout_event.wait(hard_runtime_seconds):
                return
            try:
                current = run_service.get(run_id) or {}
                if str(current.get("status") or "") in {
                    "completed",
                    "failed",
                    "cancelled",
                }:
                    return
                timed_out["value"] = True
                logger.warning(
                    "对话 run 超过绝对硬上限，强制收口 run_id=%s limit=%ss",
                    run_id,
                    hard_runtime_seconds,
                )
                run_service.request_cancel(run_id)
                run_service.append_frame(
                    run_id, run_service.error_frame(timeout_error)
                )
                run_service.force_finish(
                    run_id,
                    "failed",
                    error=timeout_error,
                    failure_kind="timeout",
                    retryable=True,
                )
            except Exception:
                logger.warning("运行超时看门狗执行失败 run_id=%s", run_id, exc_info=True)

        if hard_runtime_seconds > 0:
            threading.Thread(
                target=_watch_timeout,
                name=f"chat-run-timeout-{run_id[:8]}",
                daemon=True,
            ).start()

        def _watch_stall() -> None:
            """无进展提醒：只标 stalled，不终止（ZCode background-stall 同语义）。"""
            interval = max(30.0, min(stall_warning_seconds / 3.0, 300.0))
            while not timeout_event.wait(interval):
                try:
                    current = run_service.get(run_id) or {}
                    if str(current.get("status") or "") in {
                        "completed",
                        "failed",
                        "cancelled",
                    }:
                        return
                    idle = time.monotonic() - progress_state["last_frame_at"]
                    pending = _has_pending_confirmation(message_id)
                    decision = _stall_transition(
                        idle_seconds=idle,
                        stalled=bool(progress_state["stalled"]),
                        has_pending_confirmation=pending,
                        threshold=stall_warning_seconds,
                    )
                    if decision is True:
                        progress_state["stalled"] = True
                        run_service.update_progress(run_id, stalled=True)
                        logger.warning(
                            "对话 run 无进展 %ss，标记 stalled（不终止） run_id=%s",
                            int(idle),
                            run_id,
                        )
                    elif decision is False:
                        progress_state["stalled"] = False
                        run_service.update_progress(run_id, stalled=False)
                except Exception:
                    logger.debug("stall 监测失败 run_id=%s", run_id, exc_info=True)

        threading.Thread(
            target=_watch_stall,
            name=f"chat-run-stall-{run_id[:8]}",
            daemon=True,
        ).start()

        # 子会话 run：解析一次镜像目标（父 run），后续进度帧同步到父会话
        mirror_target = _resolve_parent_run_for_child(conversation_id)

        for frame in chat_stream:
            # 真实进展：收到执行帧即刷新 stall 计时（watchdog 自己写状态不算）。
            progress_state["last_frame_at"] = time.monotonic()
            event, data = _parse_frame(frame)
            run_service.append_frame(run_id, frame)
            if mirror_target is not None:
                mirrored = _mirror_progress_frame(
                    frame,
                    agent_id=mirror_target[1],
                    agent_name=mirror_target[2],
                )
                if mirrored:
                    try:
                        run_service.append_frame(mirror_target[0], mirrored)
                    except Exception:
                        logger.debug("镜像子会话进度到父 run 失败", exc_info=True)
            now = time.monotonic()
            if now - last_touch >= 30:
                last_touch = now
                run_service.touch(run_id)
                if conversation_id:
                    try:
                        service.mark_conversation_running(conversation_id)
                    except Exception:
                        logger.debug(
                            "刷新会话运行标记失败 conversation=%s",
                            conversation_id,
                            exc_info=True,
                        )

            if event == _EVENT_AGENT_START and not message_id:
                conversation_id = str(data.get("conversation_id") or "")
                message_id = str(data.get("message_id") or data.get("task_id") or "")
                run_service.mark_running(
                    run_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                )
                if conversation_id:
                    try:
                        service.mark_conversation_running(conversation_id)
                    except Exception:
                        logger.warning(
                            "标记会话运行中失败 conversation=%s", conversation_id, exc_info=True
                        )

            if event == _EVENT_AGENT_MESSAGE:
                chunk = str(data.get("answer") or data.get("thought") or "")
                if chunk:
                    answer_preview = f"{answer_preview}{chunk}"
                    _publish_preview()

            if event in (_EVENT_STOP, _EVENT_BILLING_CANCELLED):
                saw_stop = True
            elif event == _EVENT_ERROR:
                last_error = str(data.get("observation") or data.get("error") or "")[:1000]
                last_error_code = str(data.get("error_code") or "")
                last_failure_kind = str(data.get("failure_kind") or "")
                retryable_value = data.get("retryable")
                last_retryable = (
                    retryable_value if isinstance(retryable_value, bool) else None
                )
                resume_value = data.get("resume_token")
                last_resume_token = (
                    resume_value if isinstance(resume_value, dict) else None
                )

            if now - last_cancel_check >= 1.0:
                last_cancel_check = now
                if run_service.is_cancel_requested(run_id):
                    saw_stop = True
                    close_stream = getattr(chat_stream, "close", None)
                    if callable(close_stream):
                        try:
                            close_stream()
                        except Exception:
                            logger.warning("关闭对话生成器失败 run_id=%s", run_id, exc_info=True)
                    break

        _publish_preview(force=True)
        if timed_out["value"]:
            status_code = "failed"
            error = timeout_error
            last_failure_kind = "timeout"
            last_retryable = True
        elif run_service.is_cancel_requested(run_id) or saw_stop:
            status_code = "cancelled"
            error = ""
        elif last_error:
            status_code = "failed"
            error = last_error
        else:
            status_code = "completed"
            error = ""
        finish_kwargs = {
            "error": error,
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
        if last_failure_kind:
            finish_kwargs["failure_kind"] = last_failure_kind
        if last_retryable is not None:
            finish_kwargs["retryable"] = last_retryable
        if last_resume_token:
            finish_kwargs["resume_token"] = last_resume_token
        run_service.finish(run_id, status_code, **finish_kwargs)
        _finish_work_item(work_item_id, status_code, error=error)
        if status_code != "completed":
            from internal.service.message_finalize_service import (
                finalize_interrupted_message,
            )

            # 超时是独立的用户可见终态：run 仍记 failed + failure_kind=timeout，
            # 但 message 用 TIMEOUT，前端/历史列表才能区分“超时”与“报错”。
            from internal.service.message_finalize_service import (
                message_status_for_failure,
            )

            message_status_code = message_status_for_failure(
                status_code, last_failure_kind
            )
            finalize_interrupted_message(
                message_id=message_id, status_code=message_status_code, error=error
            )
        elif message_id:
            # completed 但主链路偶发写库缺失：实测 message.answer 长度 0、
            # end_reason=empty_answer，而同一 run 的帧里答案是完整的——用户流式里
            # 看到了回复，一刷新就变空白气泡。此前这个兜底只接在**外部入口**
            # （chat_run_tasks.run_external_chat），主入口没接，主链路空洞无人补。
            # 2026-12-04 AB 实测：pii-boundary 场景完整拒答「不能存银行卡号」
            #（帧里 200+ 字），落库 answer 为空、outcome=failed。
            # 只在正文为空时回填，绝不覆盖已有内容。
            try:
                from internal.service.message_finalize_service import (
                    backfill_answer_if_empty,
                )

                _run_state = run_service.get(run_id) or {}
                backfill_answer_if_empty(
                    message_id=message_id,
                    fallback_answer=str(_run_state.get("answer_preview") or ""),
                )
            except Exception:  # noqa: BLE001 - 回填失败不影响 run 终态
                logger.warning(
                    "主入口 run 回填空洞答案失败 run_id=%s", run_id, exc_info=True
                )
        _send_email_reply_if_needed(
            email_outbox_id=email_outbox_id,
            message_id=message_id,
            conversation_id=conversation_id,
            status_code=status_code,
            error=error,
            reply_to=email_reply_to,
        )
        return {
            "executed": True,
            "status": status_code,
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
    except Exception as exc:
        logger.exception("对话 run 执行失败 run_id=%s", run_id)
        run_service.append_frame(run_id, run_service.error_frame(f"任务执行失败：{exc}"))
        # P0（2026-12-14 AB 实测）：设备校验等**前置步骤在 message 落库之前**执行，
        # 失败时 run.message_id 为空 → finalize_interrupted_message 直接 return False
        # → 用户界面整条消息缺失（空白），而 run.error 里其实有可读原因
        #（「指定的设备不存在或已解绑…」）。这里先按会话补建一条 message，
        # 再走统一终态写入，保证**任何失败都有用户可见的答复**。
        # 注意：局部 conversation_id 要到生成器第一帧才赋值（517 行）；设备校验这类
        # **早于首帧**的失败它仍是空串 → 必须用 req 上装配的会话 id 兜底（req 由
        # payload 直接填充，不依赖生成器）。否则补建条件不成立，P0 依旧空白。
        # new_conversation 场景下 payload/req 都没有 conversation_id（后端新建），
        # 会话 id 早已由路由层写入 run 状态（_create_chat_run）——从 run 取才是权威。
        _run_state_for_conv = run_service.get(run_id) or {}
        effective_conversation_id = (
            conversation_id
            or str(getattr(getattr(req, "conversation_id", None), "data", "") or "")
            or str(_run_state_for_conv.get("conversation_id") or "")
        )
        if not message_id and effective_conversation_id:
            message_id = _ensure_message_for_failed_run(
                req=req,
                account=account,
                conversation_id=effective_conversation_id,
                error=str(exc),
            )
        run_service.finish(
            run_id,
            "failed",
            error=str(exc),
            conversation_id=effective_conversation_id,
            message_id=message_id,
            failure_kind="runtime",
            retryable=False,
        )
        _finish_work_item(work_item_id, "failed", error=str(exc))
        from internal.service.message_finalize_service import (
            finalize_interrupted_message,
        )

        finalize_interrupted_message(
            message_id=message_id, status_code="failed", error=str(exc)
        )
        _send_email_reply_if_needed(
            email_outbox_id=email_outbox_id,
            message_id=message_id,
            conversation_id=conversation_id,
            status_code="failed",
            error=str(exc),
            reply_to=email_reply_to,
        )
        return {
            "executed": False,
            "reason": "exception",
            "error": str(exc),
            "conversation_id": conversation_id,
            "message_id": message_id,
        }
    finally:
        timeout_event.set()
        # run 终态兜底：若子任务已结束但父 run 先结束（异常/超时/提前返回），
        # 在这里补一次唤醒；与协调器线程自己的 maybe_wake 幂等（Redis 锁）。
        if conversation_id and message_id:
            try:
                from app.http.module import injector

                from internal.service.background_task_wake_service import (
                    BackgroundTaskWakeService,
                )

                injector.get(BackgroundTaskWakeService).maybe_wake(
                    conversation_id=conversation_id,
                    parent_message_id=message_id,
                )
            except Exception:
                logger.debug("run 收尾唤醒后台任务失败（忽略）", exc_info=True)
        if conversation_id and service is not None:
            try:
                service.unmark_conversation_running(conversation_id)
            except Exception:
                logger.warning(
                    "清除会话运行标记失败 conversation=%s", conversation_id, exc_info=True
                )


@shared_task(
    name="internal.task.assistant_agent_tasks.run_assistant_agent_chat",
    bind=True,
    max_retries=0,
    acks_late=False,
)
def run_assistant_agent_chat(self, run_id: str, account_id: str, payload: dict) -> dict:
    """执行一次用户对话 run（消费 chat 生成器到终态）。"""
    from app.http.module import injector
    from internal.extension.database_extension import db
    from internal.model import Account
    from internal.schema.assistant_agent_schema import AssistantAgentChat
    from internal.service.assistant_agent_service import AssistantAgentService
    from internal.service.chat_run_service import ChatRunService

    run_service = injector.get(ChatRunService)
    if not run_service.claim(run_id):
        logger.info("对话 run 已被消费或已终态，跳过: %s", run_id)
        return {"executed": False, "reason": "claimed_or_terminal"}

    if run_service.is_cancel_requested(run_id):
        run_service.finish(run_id, "cancelled", error="任务在开始前被取消")
        _finish_work_item(str(payload.get("work_item_id") or ""), "cancelled", error="任务在开始前被取消")
        return {"executed": False, "reason": "cancelled_before_start"}

    try:
        account_uuid = UUID(str(account_id))
    except Exception:
        run_service.finish(run_id, "failed", error="账号 id 非法")
        _finish_work_item(str(payload.get("work_item_id") or ""), "failed", error="账号 id 非法")
        return {"executed": False, "reason": "invalid_account"}

    account = db.session.query(Account).filter(Account.id == account_uuid).one_or_none()
    if account is None:
        run_service.finish(run_id, "failed", error="账号不存在")
        _finish_work_item(str(payload.get("work_item_id") or ""), "failed", error="账号不存在")
        return {"executed": False, "reason": "account_not_found"}

    _start_work_item(str(payload.get("work_item_id") or ""))

    req = AssistantAgentChat()
    req.query.data = str(payload.get("query") or "")
    req.conversation_id.data = str(payload.get("conversation_id") or "")
    req.image_urls.data = list(payload.get("image_urls") or [])
    req.audio_urls.data = list(payload.get("audio_urls") or [])
    req.video_urls.data = list(payload.get("video_urls") or [])
    # 文档附件（PDF/PPT/Word/Excel）：`AssistantAgentService.chat` 的
    # `_attachment_urls["file"]` 从 `req.file_urls.data` 读。不装配这里，
    # 即便主入口透传了 file_urls，worker 侧也读不到文档内容——而且因为
    # `_attachment_urls` 三键全空，`digest_attachments` 分支根本不进，
    # 用户连「附件解析失败」的提示都看不到（2026-12-05 审计）。
    req.file_urls.data = list(payload.get("file_urls") or [])
    req.device_id.data = payload.get("device_id")
    req.reasoning_effort.data = str(payload.get("reasoning_effort") or "")
    # 断点续跑的权威线程标识（2026-12-05 审计补）：由 resume 路由从
    # `resume_token["thread_id"]` 透传过来，经 `_create_chat_run` 白名单进 payload。
    # 挂到 req 上供 `_execute_chat_run` 读（那里没有 payload 变量）。
    # 不传的话 service 只能靠 `_is_checkpoint_by_conversation_enabled()` 重新推导，
    # checkpoint 开关关闭时续跑会退化成新会话重跑（步骤全部重做）。
    req.checkpoint_thread_id = str(payload.get("checkpoint_thread_id") or "")
    # 断点续跑必须沿用原会话，不能再次强制新建。
    req.new_conversation.data = bool(payload.get("new_conversation")) and not bool(payload.get("resume"))

    try:
        service = injector.get(AssistantAgentService)
    except Exception as exc:
        logger.exception("获取 AssistantAgentService 失败 run_id=%s", run_id)
        run_service.finish(run_id, "failed", error=f"执行器不可用：{exc}")
        _finish_work_item(str(payload.get("work_item_id") or ""), "failed", error=f"执行器不可用：{exc}")
        return {"executed": False, "reason": "service_unavailable"}

    result = _execute_chat_run(
        run_service=run_service,
        service=service,
        account=account,
        req=req,
        run_id=run_id,
        resume=bool(payload.get("resume")),
        work_item_id=str(payload.get("work_item_id") or ""),
        email_outbox_id=str(payload.get("email_outbox_id") or ""),
        email_reply_to=str(payload.get("email_reply_to") or ""),
    )
    # 本轮已终态且 finally 已收口（会话运行标记已清）：自动派发队列下一条。
    # 用户停止/暂停时队列已冻结，dispatch_next_from_queue 会直接返回。
    _dispatch_next_queue_item(result)
    return result


def _dispatch_next_queue_item(result: dict) -> None:
    """run 收口后自动派发会话队列（服务端唯一派发者）。"""
    conversation_id = str((result or {}).get("conversation_id") or "").strip()
    if not conversation_id:
        return
    try:
        from app.http.module import injector

        from internal.service.chat_run_dispatch_service import (
            ChatRunDispatchService,
        )

        injector.get(ChatRunDispatchService).dispatch_next_from_queue(
            conversation_id
        )
    except Exception:
        logger.warning(
            "队列自动派发失败 conversation=%s",
            conversation_id,
            exc_info=True,
        )



@shared_task(name="internal.task.assistant_agent_tasks.cleanup_stale_chat_runs")
def cleanup_stale_chat_runs() -> dict:
    """周期清理僵尸 run 与未收尾子任务（worker 崩溃/消息丢失导致的残留）。"""
    from app.http.module import injector
    from internal.extension.database_extension import db as _db
    from internal.service.chat_run_service import ChatRunService
    from internal.service.task_session_service import TaskSessionService

    run_service = injector.get(ChatRunService)
    try:
        active_before = len(run_service.redis_client.zrange("assistant:chat:runs:active", 0, -1) or [])
    except Exception:
        active_before = -1
    cleaned = run_service.cleanup_stale_runs()
    # 无条件记录扫描结果：历史上清理任务只打 received、不打结果，导致
    # 「8 小时前卡死的 run 一直没被清」无法判断是没扫到还是清理失败
    # （2026-11-22 实测）。现在每次都能看到 活跃数 → 清理数。
    logger.info(
        "对话 run 僵尸清理：活跃=%s 清理=%s", active_before, cleaned
    )
    if cleaned:
        logger.warning("已清理 %d 个僵尸对话 run", cleaned)
    # 孤儿收敛：只按「主 run 是否还有活跃执行」判定，不按子任务运行时长——
    # 长程任务可以合法跑很久；ZCode 对 background subagent 同样没有硬超时，
    # 只有无进展提醒（stall），停不停由主代理/用户决定。
    active_message_ids = injector.get(ChatRunService).list_active_message_ids()
    task_service = TaskSessionService(db=_db)
    # 自动恢复（可配置，默认关闭）：进程重启后对最近的无主任务从子会话继续；
    # 关闭时只收敛为 lost，任务坞可手动「继续」（避免自动重跑重复副作用）。
    from internal.service.global_control_config_service import GlobalControlConfigService

    auto_resume = bool(
        GlobalControlConfigService()
        .get_config("runtime_limits")
        .get("auto_resume_lost_subtasks")
    )
    orphan_ids = task_service.list_orphan_task_ids(active_message_ids) if auto_resume else []
    swept = task_service.sweep_orphans(active_message_ids)
    if swept:
        logger.warning("已收敛 %d 条无主子任务（lost）", swept)
    resumed = 0
    if auto_resume and orphan_ids:
        from internal.service.background_task_wake_service import (
            BackgroundTaskWakeService,
        )

        wake_service = injector.get(BackgroundTaskWakeService)
        for task_id in orphan_ids:
            result = wake_service.resume_task(task_session_id=task_id)
            if result.get("ok"):
                resumed += 1
        if resumed:
            logger.warning("自动恢复 %d 条无主子任务（从子会话继续）", resumed)
    return {"cleaned": cleaned, "swept": swept, "resumed": resumed}
