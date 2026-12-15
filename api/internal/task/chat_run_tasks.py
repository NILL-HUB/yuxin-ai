"""外部对话入口的 run 化执行器（我的应用 / Web App / 管理端调试 / 管理端 Agent）。

背景
----
这几个入口此前是「HTTP 请求内直接跑同步 SSE 生成器」：请求断开执行即消失，
没有 run 状态/帧日志，服务端无法为它们自动派发队列下一条。本任务把它们统一到
run 执行底座：

- 提交路由创建 run 并返回 `iter_frames`（与 `/assistant-agent/chat` 同一套订阅/停止/重连）；
- 本任务按 `entry_kind` 调用既有 service 生成器（**业务逻辑零重写**），
  把帧写入 run 事件日志；
- 收口后与会话队列联动（自动派发下一条）。

与 `assistant_agent_tasks._execute_chat_run` 的差异：这里不含邮箱回复、工作项、
断点续跑与后台唤醒，只做「流 → 帧 → 终态」的最小闭环。
"""

from __future__ import annotations

import logging
import time
from types import SimpleNamespace
from typing import Any, Generator
from uuid import UUID

from celery import shared_task

from .assistant_agent_tasks import _dispatch_next_queue_item, _parse_frame

logger = logging.getLogger(__name__)

# 取消检查间隔（秒）；测试可覆盖为 0 让每帧都检查
_CANCEL_CHECK_INTERVAL_SECONDS = 1.0


class _Field:
    """兼容 service 期望的 schema field（`.data`）形态。"""

    def __init__(self, data: Any):
        self.data = data


def _build_req(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(
        query=_Field(str(payload.get("query") or "")),
        conversation_id=_Field(str(payload.get("conversation_id") or "")),
        image_urls=_Field(list(payload.get("image_urls") or [])),
        audio_urls=_Field(list(payload.get("audio_urls") or [])),
        video_urls=_Field(list(payload.get("video_urls") or [])),
        # 文档附件（2026-12-05 审计补）：外部入口（app_debug / web_app）的
        # schema 都声明了 file_urls、前端也在发，但这里不装配的话
        # `prepare_attachment_context` 读到的永远是空列表 → 文档读不到内容。
        file_urls=_Field(list(payload.get("file_urls") or [])),
        reasoning_effort=_Field(str(payload.get("reasoning_effort") or "")),
    )


def _get_admin_agent_chat_service():
    """测试接缝：管理端 Agent 对话服务（injector 解析）。"""
    from app.http.module import injector
    from internal.service.admin_agent_chat_service import AdminAgentChatService

    return injector.get(AdminAgentChatService)


def _resolve_admin_permissions(admin_user_id):
    """按管理员 id 实时校验账号仍启用并重算权限点（worker 侧）。

    不能在派发时缓存 `admin_permissions` 一直用到执行：管理员在排队/重连期间被
    禁用或降权，旧权限会越权。校验与重算复用 `AdminUserService` 同一套角色→
    权限点解析。
    """
    from internal.extension.database_extension import db
    from internal.model.admin import AdminUser
    from internal.service.admin_user_service import AdminUserService

    admin_user = (
        db.session.query(AdminUser)
        .filter(AdminUser.id == admin_user_id)
        .one_or_none()
    )
    if admin_user is None or not admin_user.is_active:
        raise PermissionError("管理员账号不存在或已禁用")
    return AdminUserService(session=db.session).get_permission_codes_for(admin_user_id)


def _build_stream(payload: dict, account, *, cancel_check=None) -> Generator:
    """按入口类型构造既有的 SSE 生成器。"""
    from app.http.module import injector

    entry_kind = str(payload.get("entry_kind") or "")
    entry_payload = dict(payload.get("entry_payload") or {})
    req = _build_req(payload)

    if entry_kind == "admin_agent":
        agent_id = UUID(str(entry_payload.get("agent_id") or ""))
        admin_user_id = UUID(str(entry_payload.get("admin_user_id") or ""))
        permissions = _resolve_admin_permissions(admin_user_id)
        raw_conversation = str(
            entry_payload.get("conversation_id") or payload.get("conversation_id") or ""
        ).strip()
        conversation_id = UUID(raw_conversation) if raw_conversation else None
        return _get_admin_agent_chat_service().chat(
            agent_id=agent_id,
            admin_user_id=admin_user_id,
            admin_permissions=permissions,
            query=str(payload.get("query") or ""),
            conversation_id=conversation_id,
            cancel_check=cancel_check,
        )
    if entry_kind == "app_debug":
        from internal.service.app_debug_service import AppDebugService

        app_id = UUID(str(entry_payload.get("app_id") or ""))
        return injector.get(AppDebugService).debug_chat(
            app_id,
            req,
            account,
            skip_owner_check=bool(entry_payload.get("skip_owner_check")),
        )
    if entry_kind == "admin_debug":
        from internal.service.app_debug_service import AppDebugService

        app_id = UUID(str(entry_payload.get("app_id") or ""))
        # 平台级 App 无归属账号：由端点写入 `debug_account_id`，这里解析成 Account
        # 作为执行账号（否则空配置的 admin App 永远无法自测）。
        exec_account = None
        raw_debug_account = str(entry_payload.get("debug_account_id") or "").strip()
        if raw_debug_account:
            from internal.extension.database_extension import db
            from internal.model.account import Account

            try:
                exec_account = (
                    db.session.query(Account)
                    .filter(Account.id == UUID(raw_debug_account))
                    .one_or_none()
                )
            except Exception:
                exec_account = None
        return injector.get(AppDebugService).debug_chat_for_admin(
            app_id, req, exec_account=exec_account
        )
    if entry_kind == "web_app":
        from internal.service import WebAppService

        token = str(entry_payload.get("token") or "")
        return injector.get(WebAppService).web_app_chat(token, req, account)
    raise ValueError(f"不支持的入口类型: {entry_kind}")


def _consume_stream(run_service, run_id: str, chat_stream, entry_kind: str) -> dict:
    """消费生成器并写入 run 事件日志（最小闭环：帧/停止/终态）。"""
    from internal.service.conversation_running import (
        mark_conversation_running,
        unmark_conversation_running,
    )

    conversation_id = ""
    message_id = ""
    answer_preview = ""
    last_cancel_check = 0.0
    last_progress_at = 0.0
    saw_stop = False
    last_error = ""
    try:
        for frame in chat_stream:
            event, data = _parse_frame(frame)
            run_service.append_frame(run_id, frame)

            # 外部入口不一定发 agent_start（debug/web_app 首帧是 orchestrator_routing；
            # 管理端 Agent 首帧只带 conversation_id），因此会话/消息 id 从任意帧
            # 首次出现时分别捕获（两者都到齐时更新一次即可）。
            candidate_conv = str(data.get("conversation_id") or "").strip()
            candidate_msg = str(
                data.get("message_id") or data.get("task_id") or ""
            ).strip()
            identity_changed = False
            if candidate_conv and candidate_conv != conversation_id:
                conversation_id = candidate_conv
                identity_changed = True
            if candidate_msg and candidate_msg != message_id:
                message_id = candidate_msg
                identity_changed = True
            if identity_changed and conversation_id:
                run_service.mark_running(
                    run_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                )
                mark_conversation_running(conversation_id)

            if event in ("agent_message", "answer"):
                chunk = str(data.get("answer") or data.get("thought") or "")
                if chunk:
                    answer_preview = f"{answer_preview}{chunk}"

            if event in ("stop", "billing_cancelled"):
                saw_stop = True
            elif event == "error":
                last_error = str(
                    data.get("observation") or data.get("error") or ""
                )[:1000]

            now = time.monotonic()
            if answer_preview and now - last_progress_at >= 1.0:
                last_progress_at = now
                run_service.update_progress(
                    run_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    answer_preview=answer_preview,
                )
            if now - last_cancel_check >= _CANCEL_CHECK_INTERVAL_SECONDS:
                last_cancel_check = now
                if run_service.is_cancel_requested(run_id):
                    saw_stop = True
                    close_stream = getattr(chat_stream, "close", None)
                    if callable(close_stream):
                        try:
                            close_stream()
                        except Exception:
                            logger.warning(
                                "关闭对话生成器失败 run_id=%s", run_id, exc_info=True
                            )
                    break
    except Exception as exc:
        logger.exception("外部入口 run 执行失败 run_id=%s", run_id)
        run_service.append_frame(run_id, run_service.error_frame(f"任务执行失败：{exc}"))
        status_code = "failed"
        last_error = str(exc)
    else:
        if run_service.is_cancel_requested(run_id) or saw_stop:
            status_code = "cancelled"
        elif last_error:
            status_code = "failed"
        else:
            status_code = "completed"
    finally:
        unmark_conversation_running(conversation_id)

    run_service.finish(
        run_id,
        status_code,
        error=last_error,
        conversation_id=conversation_id,
        message_id=message_id,
    )
    # 外部入口（我的应用 / Web App / 管理端调试）不写 message 终态时，用户回到会话
    # 看到的是永远「正在思考中」。与主入口一致：非 completed 一律收口。
    if status_code != "completed" and message_id:
        try:
            from internal.service.message_finalize_service import (
                finalize_interrupted_message,
            )

            finalize_interrupted_message(
                message_id=message_id, status_code=status_code, error=last_error
            )
        except Exception:  # noqa: BLE001 - 收尾失败不影响 run 终态
            logger.warning("外部入口 run 收口 message 失败 run_id=%s", run_id, exc_info=True)
    elif status_code == "completed" and message_id:
        # completed 时主链路**通常**已写好 message，但实测偶发写库缺失
        # （message.answer 为空、run.answer_preview 有内容）：用户流式里看到了答案，
        # 刷新就变空白气泡。这里用 run 侧聚合的答案兜底回填；正文已存在时不覆盖。
        try:
            from internal.service.message_finalize_service import (
                backfill_answer_if_empty,
            )

            backfill_answer_if_empty(
                message_id=message_id, fallback_answer=answer_preview
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "外部入口 run 回填空洞答案失败 run_id=%s", run_id, exc_info=True
            )
    return {
        "executed": True,
        "status": status_code,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "entry_kind": entry_kind,
    }


@shared_task(
    name="internal.task.chat_run_tasks.run_external_chat",
    bind=True,
    max_retries=0,
    acks_late=False,
)
def run_external_chat(self, run_id: str, account_id: str, payload: dict) -> dict:
    """执行一次外部入口 run（我的应用 / Web App / 管理端调试 / 管理端 Agent）。"""
    from app.http.module import injector
    from internal.extension.database_extension import db
    from internal.model import Account
    from internal.service.chat_run_service import ChatRunService

    run_service = injector.get(ChatRunService)
    if not run_service.claim(run_id):
        logger.info("外部入口 run 已被消费或已终态，跳过: %s", run_id)
        return {"executed": False, "reason": "claimed_or_terminal"}

    entry_kind = str((payload or {}).get("entry_kind") or "")
    if run_service.is_cancel_requested(run_id):
        run_service.finish(run_id, "cancelled", error="任务在开始前被取消")
        return {"executed": False, "reason": "cancelled_before_start"}

    account = None
    if entry_kind != "admin_agent":
        # 管理端 Agent run 的 account_id 是 `admin:<id>` 标识（管理域无 Account），
        # 不查用户账号；权限在 worker 侧按管理员实时重算（见 _resolve_admin_permissions）。
        try:
            account_uuid = UUID(str(account_id))
        except Exception:
            run_service.finish(run_id, "failed", error="账号 id 非法")
            return {"executed": False, "reason": "invalid_account"}

        account = db.session.query(Account).filter(Account.id == account_uuid).one_or_none()
        if account is None:
            run_service.finish(run_id, "failed", error="账号不存在")
            return {"executed": False, "reason": "account_not_found"}

    try:
        chat_stream = _build_stream(
            payload or {},
            account,
            cancel_check=lambda: run_service.is_cancel_requested(run_id),
        )
    except Exception as exc:
        run_service.append_frame(
            run_id, run_service.error_frame(f"执行器不可用：{exc}")
        )
        run_service.finish(run_id, "failed", error=f"执行器不可用：{exc}")
        _dispatch_next_queue_item(
            {"conversation_id": str((payload or {}).get("conversation_id") or "")}
        )
        return {"executed": False, "reason": "stream_unavailable", "error": str(exc)}

    result = _consume_stream(run_service, run_id, chat_stream, entry_kind)
    _dispatch_next_queue_item(result)
    return result
