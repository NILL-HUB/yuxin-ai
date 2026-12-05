"""定时任务与助手路由模块（从 asgi_app.py 拆分）：/schedule-tasks*、/assistant-agent*、/openapi/*。"""
import logging
from dataclasses import asdict
from types import SimpleNamespace
from uuid import UUID

from quart import Response, request

from app.http import support as _support
from app.http.support import (
    _field,
    _int_arg,
    _is_sync_iterator,
    _json_resp,
    _ok,
    _ok_msg,
    _resolve_account,
    _sse_response,
    _to_thread,
)

logger = logging.getLogger(__name__)


async def _create_chat_run(account, payload: dict):
    """创建 run 并投递 Celery；返回 (run, run_service, error_response)。"""
    from internal.service.chat_run_service import ChatRunService

    run_service = _get_service(ChatRunService)
    try:
        run = await _to_thread(run_service.create, account.id)
    except Exception as exc:
        logger.exception("创建对话 run 失败")
        return None, run_service, _json_resp(
            code="fail",
            message=f"创建对话任务失败：{exc}",
            data={},
            status=503,
        )

    task_payload = {
        "query": str(payload.get("query") or ""),
        "conversation_id": str(payload.get("conversation_id") or ""),
        "image_urls": list(payload.get("image_urls") or []),
        "audio_urls": list(payload.get("audio_urls") or []),
        "video_urls": list(payload.get("video_urls") or []),
        # 文档附件（PDF/PPT/Word/Excel）：schema 有校验（≤5 条）、前端确实在发
        # （`shared/services/assistant-agent.ts`）、下游 `digest_attachments`
        # 也消费它——唯独这份白名单漏了，导致用户上传的文档 Agent 读不到。
        # 2026-12-05 审计补；同类断点见 `assistant_agent_tasks` 的 req 装配
        # 与 `chat_run_tasks._build_req`（外部入口）。
        "file_urls": list(payload.get("file_urls") or []),
        "device_id": payload.get("device_id"),
        "reasoning_effort": str(payload.get("reasoning_effort") or ""),
        "resume": bool(payload.get("resume")),
        # 断点续跑的权威线程标识：resume 路由从 `resume_token["thread_id"]`
        # 取出来放进 payload，**必须在这里再过一遍**——本函数是第二层白名单，
        # 漏掉就等于又断一次（2026-12-05 审计：这层白名单已经丢过 file_urls）。
        "checkpoint_thread_id": str(payload.get("checkpoint_thread_id") or ""),
        # 用户显式新建会话：后端据此强制建新会话，而不是复用账号当前会话。
        "new_conversation": bool(payload.get("new_conversation")),
    }

    # 账号级并发限流：防止一个账号刷爆全部 worker（如开 10 个标签页同时对话），
    # 并在超限时给出**可读的排队位次**——此前超载时用户只看到转圈，
    # 不知道要等多久（2026-11-30 实测：用户「中途都想关页面了」）。
    #
    # 只在本入口限流：外部入口（app_debug / web_app）走 run_external_chat，
    # 那是管理端/应用调试场景，量小且不属于终端用户的容量池。
    try:
        from internal.service.chat_concurrency_service import (
            acquire_slot,
            GLOBAL_WAITING_KEY,
        )

        acquired, waiting_ahead = await _to_thread(
            acquire_slot, str(account.id), str(run["run_id"])
        )
        if not acquired:
            # 名额满：立刻返回 429 + 位次，不阻塞 HTTP 连接（阻塞会拖垮服务端）。
            # run 已创建但未投递：标记取消，避免留下无人消费的僵尸 run。
            try:
                await _to_thread(
                    run_service.finish, run["run_id"], "cancelled",
                    error="排队中：当前并发已满",
                )
            except Exception:
                logger.warning("限流拒绝后收口 run 失败 run=%s", run["run_id"], exc_info=True)
            return None, run_service, _json_resp(
                code="too_many_running",
                message=(
                    f"当前同时进行的对话已达上限，前面还有 {max(waiting_ahead, 1)} 个请求在等。"
                    "请等当前对话结束后再发送，或稍后重试。"
                ),
                data={
                    "waiting_ahead": max(waiting_ahead, 1),
                    "retry_after_seconds": 30,
                },
                status=429,
            )
    except Exception:
        # 限流是附加能力：自身故障绝不能阻断正常对话
        logger.warning("并发限流检查异常，放行（fail-open）", exc_info=True)

    # 记录原始请求：断点续跑需要会话定位与原始目标（不依赖前端内存）。
    try:
        await _to_thread(
            run_service.set_request,
            run["run_id"],
            query=task_payload["query"],
            conversation_id=task_payload["conversation_id"],
        )
    except Exception:
        logger.warning(
            "记录 run 请求信息失败（不影响执行）: %s", run["run_id"], exc_info=True
        )

    def _create_work_item() -> str:
        from uuid import UUID

        from internal.extension.database_extension import db
        from internal.service.work_item_service import (
            KIND_CHAT_RUN,
            STATE_QUEUED,
            WorkItemService,
        )

        def _uuid_or_none(value):
            try:
                return UUID(str(value)) if value else None
            except (ValueError, TypeError):
                return None

        work_item = WorkItemService(db=db, redis_client=run_service.redis_client).create(
            owner_account_id=account.id,
            kind=KIND_CHAT_RUN,
            ref_id=str(run["run_id"]),
            title=(task_payload["query"] or "对话任务")[:255],
            state=STATE_QUEUED,
            summary=task_payload["query"][:2000],
            conversation_id=_uuid_or_none(task_payload["conversation_id"]),
            priority="normal",
            assignment={"executor_kind": KIND_CHAT_RUN, "run_id": run["run_id"]},
            resume={
                "kind": KIND_CHAT_RUN,
                "payload": {
                    "query": task_payload["query"],
                    "conversation_id": task_payload["conversation_id"],
                    "image_urls": task_payload["image_urls"],
                    "audio_urls": task_payload["audio_urls"],
                    "video_urls": task_payload["video_urls"],
                    # 文档附件（2026-12-05 审计补）：work item 续跑快照要与
                    # task_payload 同源，否则从工作项恢复时丢文档。
                    "file_urls": task_payload["file_urls"],
                    "device_id": task_payload["device_id"],
                    "reasoning_effort": task_payload["reasoning_effort"],
                    "new_conversation": task_payload["new_conversation"],
                },
            },
            actor_type="user",
            reason="用户发起对话",
        )
        return str(work_item.id)

    try:
        task_payload["work_item_id"] = await _to_thread(_create_work_item)
    except Exception:
        logger.warning("创建对话工作项失败 run=%s（不影响执行）", run["run_id"], exc_info=True)
        task_payload["work_item_id"] = ""

    try:
        # 用 `celery_app.send_task` 显式投递（2026-12-02 生产实测缺陷）。
        #
        # `run_assistant_agent_chat.delay()` 依赖 `@shared_task` 的 Proxy 绑定：
        # 未绑定到当前 Celery app 时 `.delay()` **静默不发送、也不抛异常**，
        # 下面的 `except` 因此不会触发（run 既没执行、也没被标记 failed，
        # 永远停在 queued）。
        #
        # 实测依据：并发 6~10 条对话时多条 run 卡在 queued；而直接调
        # `_write_memory_impl` 并发 6 条**全部成功（full）**——证明写入链路
        # 可靠，丢单只发生在派发环节。
        from app.http.celery_app import celery_app

        sent = await _to_thread(
            celery_app.send_task,
            "internal.task.assistant_agent_tasks.run_assistant_agent_chat",
            args=[run["run_id"], str(account.id), task_payload],
            queue="celery",
        )
        if sent is None or not getattr(sent, "id", None):
            raise RuntimeError("send_task 未返回 task_id（投递未确认）")
    except Exception as exc:
        logger.exception("投递对话 run 失败 run_id=%s", run["run_id"])
        try:
            await _to_thread(
                run_service.finish,
                run["run_id"],
                "failed",
                error="任务队列不可用",
            )
        except Exception:
            logger.warning("标记对话 run 失败失败", exc_info=True)
        return None, run_service, _json_resp(
            code="service_unavailable",
            message=f"任务队列不可用，请稍后重试：{exc}",
            data={},
            status=503,
        )
    return run, run_service, None


# 允许使用服务端排队队列的会话来源。公开应用预览（service_api）是匿名访客的
# 只读预览，会话 created_by 是应用所有者，不提供排队语义。
_QUEUE_ALLOWED_INVOKE_FROM = {"assistant_agent", "schedule", "debugger", "web_app"}


async def _resolve_queue_conversation(account, conversation_id):
    """队列接口的会话归属校验（创建者 + 允许的调用来源为统一口径）。"""
    from internal.exception import ForbiddenException
    from internal.service import ConversationService

    service = _get_service(ConversationService)

    def _load():
        conversation = service.get_conversation(conversation_id, account)
        if str(conversation.invoke_from or "") not in _QUEUE_ALLOWED_INVOKE_FROM:
            raise ForbiddenException("该会话不支持排队消息")
        return conversation

    return await _to_thread(_load)


async def _conversation_is_running(conversation_id: str) -> bool:
    """会话是否仍有 run 在执行（复用 agent:conv-running 标记，单一权威）。"""
    from redis import Redis

    from app.http.module import injector
    from internal.service.conversation_service import (
        CONVERSATION_RUNNING_KEY_PREFIX,
    )

    def _check():
        redis = injector.get(Redis)
        return bool(redis.exists(f"{CONVERSATION_RUNNING_KEY_PREFIX}{conversation_id}"))

    try:
        return await _to_thread(_check)
    except Exception:
        logger.warning("查询会话运行状态失败（按空闲处理）", exc_info=True)
        return False


async def _pause_chat_queue_for_conversation(conversation_id: str) -> None:
    """用户停止任务时冻结该会话的排队队列（失败不影响停止本身）。"""
    from internal.service.chat_queue_service import ChatQueueService

    try:
        await _to_thread(
            _get_service(ChatQueueService).set_paused, str(conversation_id), True
        )
    except Exception:
        logger.warning(
            "暂停会话排队失败（不影响停止）conversation=%s",
            conversation_id,
            exc_info=True,
        )


def _active_run_for_conversation(conversation_id: str):
    """该会话当前非终态 run（队列「执行中」与外部 run 接管的数据源）。"""
    from internal.service.chat_run_service import ChatRunService

    return _get_service(ChatRunService).get_active_for_conversation(conversation_id)


def _infer_queue_entry_kind(conversation) -> str:
    """按会话来源推断队列执行器（服务端派发时选择对应 run 化入口）。"""
    invoke_from = str(getattr(conversation, "invoke_from", "") or "")
    if invoke_from == "debugger":
        return "app_debug"
    if invoke_from == "web_app":
        return "web_app"
    return "assistant_agent"


_registered = False


def _get_service(cls):
    return _support._get_service(cls)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/schedule-tasks")
    async def async_schedule_task_list() -> Response:
        """async 获取定时任务列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskResp
        from internal.service.schedule_task_service import ScheduleTaskService

        tasks, total = await _to_thread(
            _get_service(ScheduleTaskService).list_tasks,
            account,
            _int_arg("page", 1),
            _int_arg("page_size", 20),
        )
        return _ok({"items": ScheduleTaskResp.dump_many(tasks), "total": total})

    @quart_app.post("/schedule-tasks")
    async def async_schedule_task_create() -> Response:
        """async 创建定时任务。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskResp
        from internal.service.schedule_task_service import ScheduleTaskService

        body = await request.get_json(force=True, silent=True) or {}
        name = str(body.get("name") or "").strip()
        prompt = str(body.get("prompt") or "").strip()
        trigger_type = str(body.get("trigger_type") or "cron").strip()
        cron_expression = str(body.get("cron_expression") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error",
                message="任务名称不能为空",
                data={"name": ["任务名称不能为空"]},
                status=400,
            )
        if not prompt:
            return _json_resp(
                code="validate_error",
                message="任务需求不能为空",
                data={"prompt": ["任务需求不能为空"]},
                status=400,
            )
        # 长度前置校验：DB 列是 varchar(255)，超长会抛 StringDataRightTruncation
        # 并把数据库原始错误暴露给用户（接口实测 5000 字名称命中）。
        if len(name) > 100:
            return _json_resp(
                code="validate_error",
                message="任务名称过长（最多 100 字）",
                data={"name": ["任务名称过长（最多 100 字）"]},
                status=400,
            )
        if len(prompt) > 4000:
            return _json_resp(
                code="validate_error",
                message="任务需求过长（最多 4000 字）",
                data={"prompt": ["任务需求过长（最多 4000 字）"]},
                status=400,
            )
        if trigger_type == "cron" and not cron_expression:
            return _json_resp(
                code="validate_error",
                message="定时表达式不能为空",
                data={"cron_expression": ["定时表达式不能为空"]},
                status=400,
            )
        try:
            task = await _to_thread(
                _get_service(ScheduleTaskService).create_task,
                account,
                name,
                prompt,
                cron_expression,
                description=str(body.get("description") or ""),
                cron_humanized=str(body.get("cron_humanized") or ""),
                trigger_type=trigger_type,
                interval_config=body.get("interval_config") or None,
                run_at=body.get("run_at"),
                app_id=body.get("app_id") or None,
                task_type=body.get("task_type") or None,
                input_params=body.get("input_params") or None,
                desktop_device_id=body.get("desktop_device_id"),
            )
        except Exception as exc:
            return _json_resp(
                code="validate_error",
                message=str(exc),
                data={"cron_expression": [str(exc)]},
                status=400,
            )
        return _ok(ScheduleTaskResp.pre_dump_process(task))

    @quart_app.post("/schedule-tasks/parse")
    async def async_schedule_task_parse() -> Response:
        """async 解析定时任务需求。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.schedule_intent_parser import ScheduleIntentParser

        body = await request.get_json(force=True, silent=True) or {}
        user_input = str(body.get("input") or "").strip()
        history = body.get("history") or []
        if not user_input:
            return _json_resp(
                code="validate_error",
                message="需求描述不能为空",
                data={"input": ["需求描述不能为空"]},
                status=400,
            )
        parser = _get_service(ScheduleIntentParser)
        try:
            result = await _to_thread(parser.parse, user_input, history)
            if result.get("trigger_type") != "once":
                await _to_thread(parser.validate_cron, result.get("cron_expression", ""))
        except Exception as exc:
            return _json_resp(
                code="validate_error",
                message=str(exc),
                data={"input": [str(exc)]},
                status=400,
            )
        return _ok(result)

    @quart_app.post("/schedule-tasks/confirm")
    async def async_schedule_task_confirm() -> Response:
        """async 确认创建定时任务（智能建议场景）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskResp
        from internal.service.schedule_task_service import ScheduleTaskService
        from internal.service.task_dedup_service import TaskDedupService

        body = await request.get_json(force=True, silent=True) or {}
        name = str(body.get("name") or "定时任务").strip()
        prompt = str(body.get("prompt") or "").strip()
        trigger_type = str(body.get("trigger_type") or "cron").strip()
        cron_expression = str(body.get("cron_expression") or "").strip()
        fingerprint = str(body.get("fingerprint") or "").strip()
        if not prompt or (trigger_type == "cron" and not cron_expression):
            return _json_resp(
                code="validate_error",
                message="缺少需求或定时表达式",
                data={"prompt": ["缺少需求或定时表达式"]},
                status=400,
            )
        task = await _to_thread(
            _get_service(ScheduleTaskService).create_task,
            account,
            name,
            prompt,
            cron_expression,
            cron_humanized=str(body.get("cron_humanized") or ""),
            trigger_type=trigger_type,
            interval_config=body.get("interval_config") or None,
            run_at=body.get("run_at"),
            app_id=body.get("app_id") or None,
            task_type=body.get("task_type") or None,
            input_params=body.get("input_params") or None,
            desktop_device_id=body.get("desktop_device_id"),
        )
        if fingerprint:
            await _to_thread(
                _get_service(TaskDedupService).mark_consumed, fingerprint
            )
        return _ok(ScheduleTaskResp.pre_dump_process(task))

    @quart_app.post("/schedule-tasks/reject-suggestion")
    async def async_schedule_task_reject_suggestion() -> Response:
        """async 忽略定时任务建议。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.task_dedup_service import TaskDedupService

        body = await request.get_json(force=True, silent=True) or {}
        fingerprint = str(body.get("fingerprint") or "").strip()
        if fingerprint:
            await _to_thread(_get_service(TaskDedupService).mark_rejected, fingerprint)
        return _ok_msg("已忽略该建议")

    @quart_app.post("/schedule-tasks/humanize")
    async def async_schedule_task_humanize() -> Response:
        """async 将 cron 表达式翻译为人类可读描述。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.schedule_intent_parser import ScheduleIntentParser

        body = await request.get_json(force=True, silent=True) or {}
        cron_expression = str(body.get("cron_expression") or "").strip()
        if not cron_expression:
            return _json_resp(
                code="validate_error",
                message="定时表达式不能为空",
                data={"cron_expression": ["定时表达式不能为空"]},
                status=400,
            )
        parser = _get_service(ScheduleIntentParser)
        try:
            cron_humanized = await _to_thread(parser.humanize, cron_expression)
        except Exception as exc:
            return _json_resp(
                code="validate_error",
                message=str(exc),
                data={"cron_expression": [str(exc)]},
                status=400,
            )
        return _ok({"cron_humanized": cron_humanized})

    @quart_app.get("/schedule-tasks/<uuid:task_id>")
    async def async_schedule_task_get(task_id) -> Response:
        """async 获取定时任务详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskResp
        from internal.service.schedule_task_service import ScheduleTaskService

        task = await _to_thread(
            _get_service(ScheduleTaskService).get_task, task_id, account
        )
        return _ok(ScheduleTaskResp.pre_dump_process(task))

    @quart_app.put("/schedule-tasks/<uuid:task_id>")
    async def async_schedule_task_update(task_id) -> Response:
        """async 更新定时任务。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskResp
        from internal.service.schedule_task_service import ScheduleTaskService

        body = await request.get_json(force=True, silent=True) or {}
        try:
            await _to_thread(
                _get_service(ScheduleTaskService).update_task,
                task_id,
                account,
                name=body.get("name"),
                prompt=body.get("prompt"),
                cron_expression=body.get("cron_expression"),
                description=body.get("description"),
                enabled=body.get("enabled"),
                cron_humanized=body.get("cron_humanized"),
                trigger_type=body.get("trigger_type"),
                interval_config=body.get("interval_config"),
                run_at=body.get("run_at"),
                app_id=body.get("app_id"),
                task_type=body.get("task_type"),
                input_params=body.get("input_params"),
                desktop_device_id=body.get("desktop_device_id"),
            )
        except Exception as exc:
            return _json_resp(
                code="validate_error",
                message=str(exc),
                data={"cron_expression": [str(exc)]},
                status=400,
            )
        # update_task 返回的实例在 auto_commit 后已脱离 session，重新查询以安全序列化
        task = await _to_thread(
            _get_service(ScheduleTaskService).get_task, task_id, account
        )
        return _ok(ScheduleTaskResp.pre_dump_process(task))

    @quart_app.delete("/schedule-tasks/<uuid:task_id>")
    async def async_schedule_task_delete(task_id) -> Response:
        """async 删除定时任务（进入回收站，可指定留存天数；agent 代删默认 7 天）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.schedule_task_service import ScheduleTaskService

        payload = await request.get_json(force=True, silent=True) or {}
        await _to_thread(
            _get_service(ScheduleTaskService).delete_task,
            task_id,
            account,
            retention_days=payload.get("retention_days"),
            agent_id=payload.get("agent_id"),
        )
        return _ok_msg("定时任务已删除")

    @quart_app.post("/schedule-tasks/<uuid:task_id>/enable")
    async def async_schedule_task_enable(task_id) -> Response:
        """async 启用/停用定时任务。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskResp
        from internal.service.schedule_task_service import ScheduleTaskService

        body = await request.get_json(force=True, silent=True) or {}
        enabled = bool(body.get("enabled", True))
        await _to_thread(
            _get_service(ScheduleTaskService).update_task, task_id, account, enabled=enabled
        )
        # update_task 返回的实例在 auto_commit 后已脱离 session（commit 会使部分字段过期），
        # 重新查询一次以拿到可安全序列化的实例。
        task = await _to_thread(
            _get_service(ScheduleTaskService).get_task, task_id, account
        )
        return _ok(ScheduleTaskResp.pre_dump_process(task))

    @quart_app.post("/schedule-tasks/<uuid:task_id>/run-now")
    async def async_schedule_task_run_now(task_id) -> Response:
        """async 立即执行定时任务。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskRunResp
        from internal.service.schedule_execution_service import ScheduleExecutionService
        from internal.service.schedule_task_service import ScheduleTaskService

        task = await _to_thread(
            _get_service(ScheduleTaskService).get_task, task_id, account
        )
        run = await _to_thread(
            _get_service(ScheduleExecutionService).execute_task,
            task,
            trigger_source="manual",
        )
        # execute_task 在「账号并发上限」或「任务锁被占用」时返回 None：这是可预期的
        # 业务状态（任务正在执行），不能把 None 传进序列化层（历史：pre_dump_process(None)
        # → AttributeError → 500 HTML，前端误报「后端服务可能未更新」）。
        if run is None:
            return _json_resp(
                None,
                code="task_running",
                message="任务正在执行中或已达并发上限，请稍后再试",
            )
        return _ok(ScheduleTaskRunResp.pre_dump_process(run))

    @quart_app.get("/schedule-tasks/<uuid:task_id>/runs")
    async def async_schedule_task_runs(task_id) -> Response:
        """async 获取定时任务执行记录。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskRunResp
        from internal.service.schedule_task_service import ScheduleTaskService

        runs, total = await _to_thread(
            _get_service(ScheduleTaskService).list_runs,
            task_id,
            account,
            _int_arg("page", 1),
            _int_arg("page_size", 20),
        )
        return _ok({"items": ScheduleTaskRunResp.dump_many(runs), "total": total})

    @quart_app.get("/assistant-agent/capabilities")
    async def async_get_assistant_agent_capabilities() -> Response:
        """async 获取辅助 Agent 当前可用能力。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import AssistantAgentService

        capabilities = await _to_thread(
            _get_service(AssistantAgentService).get_capabilities
        )
        return _ok({"capabilities": capabilities})

    @quart_app.post("/assistant-agent/home-route")
    async def async_home_route() -> Response:
        """主页会话路由（只读）：判断新消息是续接旧会话还是新话题。

        移动端主界面发消息前调用，用返回的 decision 决定：
        - resume → 直接发到 `conversation_id`（不弹执行位置选择）；
        - new → 弹「这次在哪做」后再发送；
        - clarify → 展示候选卡让用户点选，不静默猜。

        本接口不创建会话、不写库，只做检索与精判。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(silent=True) or {}
        query = str(payload.get("query") or "").strip()
        if not query:
            return _json_resp(
                code="invalid_param", message="query 不能为空", data={}, status=400
            )

        from internal.service.home_session_router import HomeSessionRouter

        decision = await _to_thread(
            _get_service(HomeSessionRouter).resolve, account, query
        )
        return _ok(
            {
                "decision": decision.decision,
                "conversation_id": decision.conversation_id,
                "confidence": decision.confidence,
                "reason": decision.reason,
                "candidates": [
                    {
                        "conversation_id": item.get("conversation_id"),
                        "title": item.get("title") or "",
                        "summary": str(
                            item.get("summary") or item.get("recent_text") or ""
                        )[:120],
                        "score": item.get("score"),
                    }
                    for item in decision.candidates
                ],
            }
        )

    @quart_app.post("/assistant-agent/chat/<uuid:task_id>/stop")
    async def async_stop_assistant_agent_chat(task_id) -> Response:
        """async 停止与辅助智能体的对话聊天。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import AssistantAgentService

        await _to_thread(
            _get_service(AssistantAgentService).stop_chat, task_id, account
        )
        return _ok_msg("停止辅助智能体会话成功")

    @quart_app.get("/assistant-agent/running-tasks")
    async def async_list_account_running_tasks() -> Response:
        """账号级运行任务汇总（桌面组件收起态状态栏 / 悬停列表）。

        与会话级 `/conversations/<id>/running-tasks` 同源（活动 run + 子任务），
        跨会话按最新任务聚合；只读，不写状态。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.running_task_service import RunningTaskService

        result = await _to_thread(
            _get_service(RunningTaskService).list_for_account, account
        )
        return _ok(result)

    @quart_app.get("/assistant-agent/conversations/<uuid:conversation_id>/running-tasks")
    async def async_list_running_tasks(conversation_id) -> Response:
        """会话内运行任务聚合：主任务 / 子代理 / 待审批（终端由前端合并进度）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.running_task_service import RunningTaskService

        result = await _to_thread(
            _get_service(RunningTaskService).list_for_conversation,
            account,
            str(conversation_id),
        )
        return _ok(result)

    @quart_app.post(
        "/assistant-agent/conversations/<uuid:conversation_id>/running-tasks/"
        "<string:kind>/<string:task_id>/<string:action>"
    )
    async def async_operate_running_task(conversation_id, kind, task_id, action) -> Response:
        """挂起 / 恢复 / 终止一个运行任务（按 kind 分派到对应执行层）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.running_task_service import RunningTaskService

        service = _get_service(RunningTaskService)
        if action == "suspend":
            result = await _to_thread(
                service.suspend, account, str(conversation_id), kind, task_id
            )
        elif action == "resume":
            result = await _to_thread(
                service.resume, account, str(conversation_id), kind, task_id
            )
        elif action == "cancel":
            result = await _to_thread(
                service.cancel, account, str(conversation_id), kind, task_id
            )
        else:
            return _ok({"ok": False, "error": f"不支持的操作: {action}"})
        return _ok(result)

    # ------------------------------------------------------------------
    # 对话排队（运行中插话的「排队等待」）
    # ------------------------------------------------------------------

    @quart_app.get("/assistant-agent/conversations/<uuid:conversation_id>/queue")
    async def async_list_chat_queue(conversation_id) -> Response:
        """读取会话排队：items（FIFO）、paused、running、执行中的 run。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_queue_service import ChatQueueService

        await _resolve_queue_conversation(account, conversation_id)
        service = _get_service(ChatQueueService)
        conversation_key = str(conversation_id)
        items = await _to_thread(service.list_items, conversation_key)
        paused = await _to_thread(service.is_paused, conversation_key)
        running = await _conversation_is_running(conversation_key)
        active = await _to_thread(_active_run_for_conversation, conversation_key)
        # 「正在执行的那条排队消息」：队列项出队后由 run 承接，只有 run 里还留着
        # queue_item_id。把它一并返回，其他端才能看到「第 1 条已消费并在执行」，
        # 而不是凭空少一条（2026-11-30 多端一致性优化）。
        active_item_id = str((active or {}).get("queue_item_id") or "")
        return _ok(
            {
                "items": items,
                "paused": paused,
                "running": running,
                "active_run_id": str((active or {}).get("run_id") or ""),
                "active_message_id": str((active or {}).get("message_id") or ""),
                "active_frame_count": int((active or {}).get("frame_count") or 0),
                # 正在被消费的排队项（跨端共享，用于「已消费」展示）
                "active_queue_item_id": active_item_id,
                "active_queue_query": (
                    str((active or {}).get("query") or "") if active_item_id else ""
                ),
            }
        )

    @quart_app.post("/assistant-agent/conversations/<uuid:conversation_id>/queue")
    async def async_enqueue_chat_queue(conversation_id) -> Response:
        """追加一条排队消息（当前任务结束后由服务端自动发送）。

        执行位置以**会话当前绑定**为准（`conversation.desktop_device_id`），
        入队时固化，排队后其他端切换执行位置不影响已排队任务。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import ValidateErrorException
        from internal.service.chat_queue_service import (
            ChatQueueFullError,
            ChatQueueService,
        )

        conversation = await _resolve_queue_conversation(account, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        query = str(payload.get("query") or "").strip()
        if not query:
            raise ValidateErrorException("排队消息不能为空")

        service = _get_service(ChatQueueService)
        try:
            item = await _to_thread(
                service.enqueue,
                str(conversation_id),
                account.id,
                query=query,
                image_urls=list(payload.get("image_urls") or []),
                audio_urls=list(payload.get("audio_urls") or []),
                video_urls=list(payload.get("video_urls") or []),
                # 文档附件（2026-12-05 审计补）：此前排队不接收 file_urls，
                # 用户带 PDF 选择「排队等待」时文档被静默丢弃。
                file_urls=list(payload.get("file_urls") or []),
                device_id=conversation.desktop_device_id,
                reasoning_effort=str(payload.get("reasoning_effort") or ""),
                entry_kind=_infer_queue_entry_kind(conversation),
                entry_payload={
                    "app_id": str(conversation.app_id or ""),
                    "invoke_from": str(conversation.invoke_from or ""),
                },
            )
        except ChatQueueFullError as exc:
            return _json_resp(
                code="conflict",
                message=str(exc),
                data={},
                status=409,
            )
        return _ok({"item": item})

    @quart_app.delete(
        "/assistant-agent/conversations/<uuid:conversation_id>/queue/<string:item_id>"
    )
    async def async_remove_chat_queue_item(conversation_id, item_id) -> Response:
        """删除一条排队消息（任意在线端均可操作）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_queue_service import ChatQueueService

        await _resolve_queue_conversation(account, conversation_id)
        service = _get_service(ChatQueueService)
        removed = await _to_thread(
            service.remove, str(conversation_id), str(item_id)
        )
        return _ok({"removed": removed})

    @quart_app.post(
        "/assistant-agent/conversations/<uuid:conversation_id>/queue/pause"
    )
    async def async_pause_chat_queue(conversation_id) -> Response:
        """暂停 / 恢复队列（用户点「停止」时暂停，点「继续发送」时恢复）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_queue_service import ChatQueueService

        await _resolve_queue_conversation(account, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        paused = bool(payload.get("paused", True))
        service = _get_service(ChatQueueService)
        await _to_thread(service.set_paused, str(conversation_id), paused)
        return _ok({"paused": paused})

    @quart_app.post(
        "/assistant-agent/conversations/<uuid:conversation_id>/queue/claim"
    )
    async def async_claim_chat_queue(conversation_id) -> Response:
        """原子认领队首。多端同时触发时只有一端能拿到（active 锁）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_queue_service import ChatQueueService

        await _resolve_queue_conversation(account, conversation_id)
        service = _get_service(ChatQueueService)
        claimed = await _to_thread(service.claim_next, str(conversation_id))
        return _ok(claimed or {"item": None, "claim_token": ""})

    @quart_app.post(
        "/assistant-agent/conversations/<uuid:conversation_id>/queue/ack"
    )
    async def async_ack_chat_queue(conversation_id) -> Response:
        """确认认领项已成功发起（从 processing 移除并释放 active 锁）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_queue_service import ChatQueueService

        await _resolve_queue_conversation(account, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        service = _get_service(ChatQueueService)
        removed = await _to_thread(
            service.ack,
            str(conversation_id),
            str(payload.get("item_id") or ""),
            str(payload.get("claim_token") or ""),
        )
        return _ok({"acknowledged": removed})

    @quart_app.post(
        "/assistant-agent/conversations/<uuid:conversation_id>/queue/release"
    )
    async def async_release_chat_queue(conversation_id) -> Response:
        """发送失败时把认领项放回队首。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_queue_service import ChatQueueService

        await _resolve_queue_conversation(account, conversation_id)
        payload = await request.get_json(force=True, silent=True) or {}
        service = _get_service(ChatQueueService)
        restored = await _to_thread(
            service.release,
            str(conversation_id),
            str(payload.get("item_id") or ""),
            str(payload.get("claim_token") or ""),
        )
        return _ok({"released": restored})


    @quart_app.get("/assistant-agent/messages")
    async def async_get_assistant_agent_messages_with_page() -> Response:
        """async 获取与辅助智能体的消息分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.assistant_agent_schema import GetAssistantAgentMessagesWithPageResp
        from internal.service import AssistantAgentService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            created_at=_field(_int_arg("created_at", None), None),
            conversation_id=_field(request.args.get("conversation_id"), None),
        )
        messages, paginator = await _to_thread(
            _get_service(AssistantAgentService).get_conversation_messages_with_page,
            req,
            account,
        )
        resp = GetAssistantAgentMessagesWithPageResp(many=True)
        return _ok({"list": resp.dump(messages), "paginator": asdict(paginator)})

    @quart_app.get("/assistant-agent/conversations")
    async def async_get_assistant_agent_conversations() -> Response:
        """async 获取与辅助智能体的最近会话列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.assistant_agent_schema import GetAssistantAgentConversationsResp
        from internal.service import AssistantAgentService

        req = SimpleNamespace(
            limit=_field(_int_arg("limit", 10), 10),
        )
        conversations = await _to_thread(
            _get_service(AssistantAgentService).get_conversations, req, account
        )
        resp = GetAssistantAgentConversationsResp(many=True)
        return _ok(resp.dump(conversations))

    @quart_app.post("/assistant-agent/delete-conversation")
    async def async_delete_assistant_agent_conversation() -> Response:
        """async 清空与辅助智能体的聊天会话记录。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import AssistantAgentService

        await _to_thread(
            _get_service(AssistantAgentService).delete_conversation, account
        )
        return _ok_msg("清空辅助智能体会话成功")

    @quart_app.get("/openapi/api-keys")
    async def async_get_api_keys_with_page() -> Response:
        """async 获取当前账号的 API 密钥分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.api_key_schema import GetApiKeysWithPageResp
        from internal.service import ApiKeyService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
        )
        api_keys, paginator = await _to_thread(
            _get_service(ApiKeyService).get_api_keys_with_page, req, account
        )
        resp = GetApiKeysWithPageResp(many=True)
        return _ok({"list": resp.dump(api_keys), "paginator": asdict(paginator)})

    @quart_app.post("/openapi/api-keys")
    async def async_create_api_key() -> Response:
        """async 创建 API 密钥。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error",
                message="名称不能为空",
                data={"name": ["名称不能为空"]},
                status=400,
            )
        req = SimpleNamespace(
            name=_field(name),
            description=_field(str(payload.get("description") or "")),
        )
        created_api_key = await _to_thread(
            _get_service(ApiKeyService).create_api_key, req, account
        )
        api_key_value = (
            created_api_key.get("api_key")
            if isinstance(created_api_key, dict)
            else getattr(created_api_key, "api_key", "")
        )
        return _ok({"api_key": api_key_value})

    @quart_app.post("/openapi/api-keys/<uuid:api_key_id>")
    async def async_update_api_key(api_key_id) -> Response:
        """async 更新 API 密钥信息。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        payload = await request.get_json(force=True, silent=True) or {}
        req_data = {}
        if payload.get("name"):
            req_data["name"] = str(payload["name"])
        if payload.get("description"):
            req_data["description"] = str(payload["description"])
        await _to_thread(
            _get_service(ApiKeyService).update_api_key, api_key_id, account, **req_data
        )
        return _ok_msg("更新API密钥成功")

    @quart_app.post("/openapi/api-keys/<uuid:api_key_id>/is-active")
    async def async_update_api_key_is_active(api_key_id) -> Response:
        """async 更新 API 密钥激活状态。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        payload = await request.get_json(force=True, silent=True) or {}
        req_data = {"is_active": bool(payload.get("is_active", True))}
        await _to_thread(
            _get_service(ApiKeyService).update_api_key, api_key_id, account, **req_data
        )
        return _ok_msg("更新API密钥激活状态成功")

    @quart_app.post("/openapi/api-keys/<uuid:api_key_id>/delete")
    async def async_delete_api_key(api_key_id) -> Response:
        """async 删除 API 密钥。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import ApiKeyService

        await _to_thread(
            _get_service(ApiKeyService).delete_api_key, api_key_id, account
        )
        return _ok_msg("删除API密钥成功")

    @quart_app.post("/assistant-agent/chat")
    async def async_assistant_agent_chat() -> Response:
        """提交对话任务，并以 SSE 订阅 run 事件。

        关键语义：SSE 只是订阅者。客户端断开只会关闭订阅生成器，Celery worker
        继续执行并把终态落库；用户可凭 run_id 重新订阅/查询状态。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        query = str(payload.get("query") or "").strip()
        if not query:
            return _json_resp(
                code="validate_error",
                message="用户提问query不能为空",
                data={"query": ["用户提问query不能为空"]},
                status=400,
            )

        run, run_service, error = await _create_chat_run(account, payload)
        if error is not None:
            return error
        # 支持断线重连：after = 已消费的原始帧数
        after = _int_arg("after", 0)
        return _sse_response(run_service.iter_frames(run["run_id"], after=after))

    @quart_app.post("/assistant-agent/chat/background")
    async def async_assistant_agent_chat_background() -> Response:
        """提交对话任务后立即返回 run_id（不占用 HTTP 连接，任务后台执行）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        query = str(payload.get("query") or "").strip()
        if not query:
            return _json_resp(
                code="validate_error",
                message="用户提问query不能为空",
                data={"query": ["用户提问query不能为空"]},
                status=400,
            )

        run, _run_service, error = await _create_chat_run(account, payload)
        if error is not None:
            return error
        return _json_resp(
            code="success",
            message="任务已提交，将在后台执行",
            data={"run_id": run["run_id"], "status": run["status"]},
            status=202,
        )

    @quart_app.get("/assistant-agent/conversations/<uuid:conversation_id>/active-run")
    async def async_assistant_agent_conversation_active_run(conversation_id) -> Response:
        """查询该会话当前进行中的 run（跨端/重新进入会话时恢复工作步骤）。

        为什么需要：本端发起的流只存在前端内存（SSE 连接）里，刷新页面、切到
        另一个入口（组件 → 会话页）、换设备打开同一会话时，历史接口只返回
        已落库消息，进行中的步骤无处可查——表现就是「用户消息 + 空助手卡，
        但状态显示还在工作」。前端拿到 run_id 后用
        ``/assistant-agent/chat/runs/<run_id>/stream?after=0`` 回放即可看到步骤。

        归属校验失败一律按「无活跃」处理（不泄漏他人 run）。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        run = await _to_thread(_active_run_for_conversation, str(conversation_id))
        if not run or str(run.get("account_id") or "") != str(account.id):
            return _ok({"run": None})
        return _ok(
            {
                "run": {
                    "run_id": str(run.get("run_id") or ""),
                    "message_id": str(run.get("message_id") or ""),
                    "status": str(run.get("status") or ""),
                    "conversation_id": str(run.get("conversation_id") or ""),
                    "entry_kind": str(run.get("entry_kind") or ""),
                    "query": str(run.get("query") or "")[:200],
                    "frame_count": int(run.get("frame_count") or 0),
                    "answer_preview": str(run.get("answer_preview") or "")[:200],
                }
            }
        )

    @quart_app.get("/assistant-agent/chat/runs/<uuid:run_id>")
    async def async_assistant_agent_chat_run_status(run_id) -> Response:
        """查询对话 run 的运行态（移动端轮询/重连用）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_run_service import ChatRunService

        run_service = _get_service(ChatRunService)
        status = await _to_thread(run_service.get_for_account, str(run_id), account.id)
        if status is None:
            return _json_resp(
                code="not_found",
                message="任务不存在或已过期",
                data={},
                status=404,
            )
        return _ok(status)

    @quart_app.get("/assistant-agent/chat/runs/<uuid:run_id>/stream")
    async def async_assistant_agent_chat_run_stream(run_id) -> Response:
        """重新订阅一个 run 的 SSE 事件（after 为已消费帧数）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_run_service import ChatRunService

        run_service = _get_service(ChatRunService)
        status = await _to_thread(run_service.get_for_account, str(run_id), account.id)
        if status is None:
            return _json_resp(
                code="not_found",
                message="任务不存在或已过期",
                data={},
                status=404,
            )
        after = _int_arg("after", 0)
        return _sse_response(run_service.iter_frames(str(run_id), after=after))

    @quart_app.post("/assistant-agent/chat/runs/<uuid:run_id>/stop")
    async def async_assistant_agent_chat_run_stop(run_id) -> Response:
        """显式取消一个 run（只有这里和旧 stop 接口会取消任务）。

        ``pause_queue``（默认 true）：用户点「停止」= 整个任务停下来，排队队列
        同步冻结；「立即发送（打断）」由前端显式传 false，队列继续在下一轮消费。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_run_service import ChatRunService

        run_service = _get_service(ChatRunService)
        status = await _to_thread(run_service.get_for_account, str(run_id), account.id)
        if status is None:
            return _json_resp(
                code="not_found",
                message="任务不存在或已过期",
                data={},
                status=404,
            )
        await _to_thread(run_service.request_cancel, str(run_id))

        body = await request.get_json(force=True, silent=True) or {}
        pause_queue = bool(body.get("pause_queue", True))
        conversation_id = str(status.get("conversation_id") or "").strip()
        if pause_queue and conversation_id:
            await _pause_chat_queue_for_conversation(conversation_id)

        message_id = str(status.get("message_id") or "").strip()
        if message_id:
            from internal.service import AssistantAgentService

            service = _get_service(AssistantAgentService)
            try:
                await _to_thread(
                    AssistantAgentService.stop_chat,
                    UUID(message_id),
                    account,
                    service,
                )
            except Exception:
                # 任务可能刚好自然结束；cancel_requested 仍会阻止后续执行
                logger.warning("run stop 调用 stop_chat 失败 run_id=%s", run_id, exc_info=True)
        return _ok({"run_id": str(run_id), "cancel_requested": True})

    @quart_app.post("/assistant-agent/chat/runs/<uuid:run_id>/force-stop")
    async def async_assistant_agent_chat_run_force_stop(run_id) -> Response:
        """强制收口一个卡住的 run（前端停止超时后的兜底）。

        先把执行侧停止标记置上，再把 run 状态机强制写终态；即使 worker 线程
        卡在外部调用里，UI/轮询也不会继续停在 running。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_run_service import ChatRunService

        run_service = _get_service(ChatRunService)
        status = await _to_thread(run_service.get_for_account, str(run_id), account.id)
        if status is None:
            return _json_resp(
                code="not_found",
                message="任务不存在或已过期",
                data={},
                status=404,
            )
        await _to_thread(run_service.request_cancel, str(run_id))
        # force-stop 是「停止」的兜底路径，与普通 stop 一样默认冻结队列。
        body = await request.get_json(force=True, silent=True) or {}
        pause_queue = bool(body.get("pause_queue", True))
        conversation_id = str(status.get("conversation_id") or "").strip()
        if pause_queue and conversation_id:
            await _pause_chat_queue_for_conversation(conversation_id)
        message_id = str(status.get("message_id") or "").strip()
        if message_id:
            from internal.service import AssistantAgentService

            service = _get_service(AssistantAgentService)
            try:
                await _to_thread(
                    AssistantAgentService.stop_chat,
                    UUID(message_id),
                    account,
                    service,
                )
            except Exception:
                logger.warning(
                    "run force-stop 调用 stop_chat 失败 run_id=%s",
                    run_id,
                    exc_info=True,
                )
        await _to_thread(
            run_service.force_finish,
            str(run_id),
            "cancelled",
            error="用户强制停止：任务未在停止请求后及时收口",
        )
        return _ok({"run_id": str(run_id), "force_closed": True})

    @quart_app.post("/assistant-agent/chat/runs/<uuid:run_id>/resume")
    async def async_assistant_agent_chat_run_resume(run_id) -> Response:
        """从断点续跑一个失败 run（仅当存在 pending checkpoint 时可用）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.chat_run_service import ChatRunService

        run_service = _get_service(ChatRunService)
        status = await _to_thread(run_service.get_for_account, str(run_id), account.id)
        if status is None:
            return _json_resp(
                code="not_found", message="任务不存在或已过期", data={}, status=404
            )
        resume_token = status.get("resume_token")
        conversation_id = str(status.get("conversation_id") or "")
        if not isinstance(resume_token, dict) or not resume_token or not conversation_id:
            return _json_resp(
                code="conflict",
                message="该任务没有可续跑的断点，请重试原任务",
                data={},
                status=409,
            )
        payload = {
            "query": str(status.get("query") or ""),
            "conversation_id": conversation_id,
            # 附件与设备绑定从 run status 读回（2026-12-05 审计补）。
            #
            # 此前这里写死 `image_urls: []` / `device_id: None`，且完全没有
            # audio/video/file_urls —— 带图/带文档的任务失败后点「继续执行」，
            # 原附件全部丢失，Agent 在「没有素材」的状态下重跑。
            # 现在 `set_request` 落库了这些字段，这里原样复原。
            "image_urls": list(status.get("image_urls") or []),
            "audio_urls": list(status.get("audio_urls") or []),
            "video_urls": list(status.get("video_urls") or []),
            "file_urls": list(status.get("file_urls") or []),
            "device_id": status.get("device_id"),
            "reasoning_effort": "",
            "resume": True,
            # 断点续跑的**权威线程标识**（2026-12-05 审计补）。
            #
            # 此前只把 resume_token 当「存在性判断」（能不能点继续），
            # 里面记录的 thread_id 整个丢掉 —— 下游只能靠
            # `_is_checkpoint_by_conversation_enabled()` 重新推导
            # `conv:<id>`，一旦 checkpoint 开关关闭或推导路径变化，
            # 续跑就退化成「新会话重跑」（已完成步骤全部重做）。
            "checkpoint_thread_id": str(resume_token.get("thread_id") or ""),
        }
        run, new_run_service, error = await _create_chat_run(account, payload)
        if error is not None:
            return error
        return _sse_response(
            new_run_service.iter_frames(run["run_id"], after=0)
        )

    @quart_app.get("/assistant-agent/background-tasks/<task_id>")
    async def async_background_task_status(task_id: str) -> Response:
        """查询本机后台任务状态（前端轮询；完成后返回终态 + 输出预览）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import AssistantAgentService

        service = _get_service(AssistantAgentService)
        result = await _to_thread(service.get_background_task_status, account, task_id)
        if not result.get("ok"):
            return _json_resp(
                data=result,
                code="background_task_unavailable",
                message=str(result.get("error") or ""),
                status=404,
            )
        return _ok(result)

    @quart_app.post("/assistant-agent/introduction")
    async def async_generate_assistant_agent_introduction() -> Response:
        """async 生成辅助 Agent 个性化欢迎介绍（SSE 流式）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import AssistantAgentService

        response = await _to_thread(
            _get_service(AssistantAgentService).generate_introduction, account
        )
        if _is_sync_iterator(response):
            return _sse_response(response)
        return _ok(response.data)

    @quart_app.post("/openapi/chat")
    async def async_openapi_chat() -> Response:
        """async 开放 Chat 对话接口（SSE 流式）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.openapi_service import OpenAPIService

        payload = await request.get_json(force=True, silent=True) or {}
        raw_app_id = payload.get("app_id")
        try:
            app_id = UUID(str(raw_app_id))
        except (ValueError, TypeError):
            return _json_resp(
                code="validate_error",
                message="应用id不能为空",
                data={"app_id": ["应用id不能为空"]},
                status=400,
            )
        req = SimpleNamespace(
            app_id=_field(app_id),
            end_user_id=_field(str(payload.get("end_user_id") or "")),
            conversation_id=_field(str(payload.get("conversation_id") or "")),
            query=_field(str(payload.get("query") or "")),
            image_urls=_field(payload.get("image_urls") or []),
            audio_urls=_field(payload.get("audio_urls") or []),
            video_urls=_field(payload.get("video_urls") or []),
        )
        response = await _to_thread(_get_service(OpenAPIService).chat, req, account)
        if _is_sync_iterator(response):
            return _sse_response(response)
        return _ok(response.data)
