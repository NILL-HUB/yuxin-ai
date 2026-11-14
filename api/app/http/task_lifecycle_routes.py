"""子任务生命周期路由：继续执行 / 追加消息（对齐 ZCode /tasks resume|message）。

为什么独立文件：`conversation_routes.py` 是多分支并行开发的高冲突文件；
本组路由只服务「子代理任务胶囊」，独立注册避免与他人改动互相覆盖。
"""
from quart import Response, request

from app.http.support import _err, _ok, _resolve_account, _to_thread

_registered = False


def _get_service(cls):
    from app.http import support as _support

    return _support._get_service(cls)


def _conversation_service():
    from app.http import support as _support

    return _support._get_conversation_service()


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.post(
        "/conversations/<uuid:conversation_id>/tasks/<uuid:task_session_id>/resume"
    )
    async def async_resume_task(conversation_id, task_session_id) -> Response:
        """在子会话里继续一个已结束的子任务。"""
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        instruction = str(payload.get("instruction") or "")

        def _resume():
            from internal.service.background_task_wake_service import (
                BackgroundTaskWakeService,
            )
            from internal.service.task_session_service import TaskSessionService

            service = _conversation_service()
            service.get_conversation(conversation_id, account)
            if (
                TaskSessionService(db=service.db).get_task(
                    conversation_id, task_session_id
                )
                is None
            ):
                raise ValueError("task not found")
            return _get_service(BackgroundTaskWakeService).resume_task(
                task_session_id=str(task_session_id),
                account=account,
                instruction=instruction,
            )

        try:
            data = await _to_thread(_resume)
        except ValueError:
            return _err("task_not_found", "任务不存在", 404)
        return _ok(data)

    @quart_app.post(
        "/conversations/<uuid:conversation_id>/tasks/<uuid:task_session_id>/messages"
    )
    async def async_queue_task_message(conversation_id, task_session_id) -> Response:
        """给子任务追加消息：运行中排队，任务结束后由「继续」消费。"""
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await request.get_json(force=True, silent=True) or {}
        text = str(payload.get("message") or "")

        def _queue():
            from internal.service.background_task_wake_service import (
                BackgroundTaskWakeService,
            )
            service = _conversation_service()
            service.get_conversation(conversation_id, account)
            return _get_service(BackgroundTaskWakeService).queue_message(
                task_session_id=str(task_session_id), message=text
            )

        data = await _to_thread(_queue)
        return _ok(data)
