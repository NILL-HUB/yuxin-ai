"""会话路由模块（从 asgi_app.py 拆分）：/conversations/* 全家族。"""
from dataclasses import asdict
from types import SimpleNamespace

from quart import Response, request

from app.http import support as _support
from app.http.support import (
    _err,
    _field,
    _json_resp,
    _ok,
    _ok_msg,
    _resolve_account,
    _to_thread,
)

_registered = False


def _get_conversation_service():
    return _support._get_conversation_service()


def _get_service(cls):
    return _support._get_service(cls)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/conversations/recent")
    async def async_recent_conversations() -> Response:
        """async 最近会话列表：async session 直查，不占用工作线程。

        分页：`page` / `page_size`（默认 1/20）。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.conversation_schema import (
            RECENT_MAX_SCAN,
            RECENT_PAGE_SIZE_MAX,
            normalize_pagination,
        )

        raw_page_size = request.args.get("page_size")

        def _int_param(name: str, default: int) -> int:
            raw = request.args.get(name)
            if raw in (None, ""):
                return default
            try:
                return int(raw)
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须为整数")

        try:
            page = _int_param("page", 1)
            page_size = _int_param("page_size", 20)
            page, page_size = normalize_pagination(
                page,
                page_size,
                max_page_size=RECENT_PAGE_SIZE_MAX,
                max_offset=RECENT_MAX_SCAN,
            )
        except (TypeError, ValueError) as exc:
            return _err("invalid_param", str(exc) or "分页参数非法", 400)

        # 注：这里曾把 env `ASSISTANT_AGENT_ID` 作为参数透传给 service —— 该参数
        # 在 service 内只用于"死富化"（组装器不消费），且生产 env 值是悬空 id。
        # 已随幽灵 app 根治删除：助手身份的展示名由 `ASSISTANT_AGENT_DISPLAY_NAME`
        # 常量提供，助手应用 id 的解析统一走 `assistant_agent_resolver`。
        #
        # `device_id`（可选）：移动端「按执行位置分区」——`cloud` 仅云端会话；
        # 具体设备 id 仅该设备会话；不传保持既有混排（桌面端行为不变）。
        service_kwargs = {}
        device_scope = request.args.get("device_id") or None
        if device_scope:
            service_kwargs["device_scope"] = device_scope
        # 多取到当前页末尾再切片：service 仍只接受 limit（单次扫描上限 1000），
        # 避免为翻页在 service 内引入第二套 paginator。
        results = await _get_conversation_service().get_recent_conversations_async(
            account,
            limit=page * page_size,
            **service_kwargs,
        )
        start = (page - 1) * page_size
        return _ok(results[start:start + page_size])

    @quart_app.get("/conversations/placements")
    async def async_conversation_placements() -> Response:
        """移动端会话入口：按执行位置聚合「有会话的」位置（云端置顶）。

        只有产生过会话的位置才出现（自动绑定但没用过的设备不出现）；
        清空某位置全部会话后该位置自动消失；计数与位置过滤后的列表口径一致。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        items = await _to_thread(
            _get_conversation_service().get_conversation_placements, account
        )
        return _ok(items)

    @quart_app.get("/conversations/schedule-groups")
    async def async_schedule_conversation_groups() -> Response:
        """定时任务会话**按任务聚合**：任务卡（名称/频率/执行次数）+ 按天分组的日期列表。

        为什么独立于 `/conversations/recent`：后者是"最近会话混排"语义（助手/调试/
        公开应用逐条），而定时任务会话需要**按任务归属聚合**才可读。两者数据形态
        不同，混在一起会破坏各自语义。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        raw_limit = request.args.get("limit") or 50
        try:
            limit = max(1, min(int(raw_limit), 200))
        except ValueError:
            limit = 50

        results = await _to_thread(
            _get_conversation_service().list_schedule_groups,
            account,
            limit=limit,
        )
        return _ok(results)

    @quart_app.get("/conversations/schedule-groups/<uuid:task_id>/runs")
    async def async_schedule_conversation_group_runs(task_id) -> Response:
        """某定时任务的执行明细（可按业务时区日期过滤）。

        ``date``（``YYYY-MM-DD``）为空时返回最近若干次执行。每项含 ``conversation_id``
        —— 前端据此进入该次执行的上下文（读历史 + 继续对话）。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        raw_limit = request.args.get("limit") or 100
        try:
            limit = max(1, min(int(raw_limit), 200))
        except ValueError:
            limit = 100

        results = await _to_thread(
            _get_conversation_service().list_schedule_group_runs,
            account,
            task_id,
            date=request.args.get("date") or "",
            limit=limit,
        )
        return _ok(results)

    @quart_app.get("/conversations/<uuid:conversation_id>/messages")
    async def async_conversation_messages(conversation_id) -> Response:
        """async 会话消息分页：async session 直查，不占用工作线程。

        游标：
        - `created_at`：秒级时间戳，返回该时刻及更旧的消息（naive UTC 比较）；
        - `last_id`：上一页最后一条消息 id，返回**早于**该消息（更旧）的历史消息，
          按 (created_at, id) 双键 keyset 分页；与 `current_page` 同时传时先定位
          游标再在其内部按页偏移。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.conversation_schema import (
            MESSAGES_PAGE_SIZE_MAX,
            GetConversationMessagesWithPageResp,
            normalize_pagination,
        )

        raw_last_id = request.args.get("last_id")

        def _int_param(name: str, default: int) -> int:
            raw = request.args.get(name)
            if raw in (None, ""):
                return default
            try:
                return int(raw)
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须为整数")

        try:
            # 游标必须转 int：query 参数天生是字符串，"0" 为真值会让
            # service 走 created_at 分支并以字符串调用 fromtimestamp 直接 500
            # （表现为「打开任意历史会话的消息列表都打不开」）。
            current_page = _int_param("current_page", 1)
            page_size = _int_param("page_size", 20)
            created_at = _int_param("created_at", 0)
            current_page, page_size = normalize_pagination(
                current_page,
                page_size,
                default_page_size=20,
                max_page_size=MESSAGES_PAGE_SIZE_MAX,
            )
            if created_at < 0:
                raise ValueError("created_at 不能为负数")
            last_id = None
            if raw_last_id not in (None, ""):
                from uuid import UUID

                try:
                    last_id = UUID(raw_last_id)
                except (TypeError, ValueError):
                    raise ValueError("last_id 必须为合法的消息 id")
        except (TypeError, ValueError) as exc:
            return _err("invalid_param", str(exc) or "分页参数非法", 400)

        req = SimpleNamespace(
            current_page=_field(current_page, 1),
            page_size=_field(page_size, 20),
            created_at=_field(created_at, 0),
            last_id=_field(last_id),
        )

        from internal.exception import NotFoundException, ValidateErrorException

        try:
            messages, paginator = await _get_conversation_service().get_conversation_messages_with_page_async(
                conversation_id,
                req,
                account,
            )
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        except ValidateErrorException as exc:
            return _err("invalid_cursor", str(exc), 400)

        resp = GetConversationMessagesWithPageResp(many=True)
        data = {"list": resp.dump(messages), "paginator": asdict(paginator)}
        return _ok(data)

    @quart_app.get("/conversations/<uuid:conversation_id>/credits")
    async def async_conversation_credits(conversation_id) -> Response:
        """会话算力消耗汇总：每条消息的消耗 + 会话累计（聊天卡片回显历史用）。

        实时流只带「本轮」消耗；历史会话需要服务端回填，否则刷新后
        「本次消耗 / 会话累计消耗」全部消失（2026-10-08 反馈）。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException

        try:
            data = await _to_thread(
                _get_conversation_service().summarize_conversation_credits,
                conversation_id,
                account,
            )
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        return _ok(data)

    @quart_app.post("/conversations/<uuid:conversation_id>/delete")
    async def async_delete_conversation(conversation_id) -> Response:
        """async 删除会话（软删除 + 进入回收站，可指定留存天数；agent 代删默认 7 天）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            await _to_thread(
                _get_conversation_service().delete_conversation,
                conversation_id,
                account,
                retention_days=payload.get("retention_days"),
                agent_id=payload.get("agent_id"),
            )
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        return _ok_msg("删除会话成功")

    @quart_app.post("/conversations/batch-delete")
    async def async_batch_delete_conversations() -> Response:
        """批量删除会话（软删除 + 回收站；只删除当前账号自己的会话）。

        body: `{conversation_ids: string[], retention_days?: number}`
        返回: `{deleted_count, failed_ids}` —— 无权 / 不存在 / 已删除的 id
        跳过并列入 `failed_ids`，不会因单个失败中断整批。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from uuid import UUID

        from internal.exception import ValidateErrorException

        payload = await request.get_json(force=True, silent=True) or {}
        raw_ids = payload.get("conversation_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return _err("invalid_conversation_ids", "请选择要删除的会话", 400)
        try:
            conversation_ids = [UUID(str(item)) for item in raw_ids]
        except (TypeError, ValueError):
            return _err("invalid_conversation_ids", "conversation_ids 包含非法会话 id", 400)

        try:
            data = await _to_thread(
                _get_conversation_service().batch_delete_conversations,
                conversation_ids,
                account,
                retention_days=payload.get("retention_days"),
            )
        except ValidateErrorException as exc:
            return _err("invalid_batch_delete", str(exc), 400)
        return _ok(data)

    @quart_app.post("/conversations/<uuid:conversation_id>/compact")
    async def async_compact_conversation(conversation_id) -> Response:
        """手动压缩会话上下文：生成一条 manual 分段（摘要 + 事实台账）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import ValidateErrorException

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            result = await _to_thread(
                _get_conversation_service().compact_conversation,
                conversation_id,
                account,
                instructions=payload.get("instructions"),
            )
        except ValidateErrorException as exc:
            return _err("nothing_to_compact", str(exc), 400)
        return _ok(result)

    @quart_app.get("/conversations/<uuid:conversation_id>/tasks")
    async def async_list_tasks(conversation_id) -> Response:
        """任务树：本轮/本会话派发的子任务（inline + detached）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err
        from internal.exception import NotFoundException
        from internal.model import Conversation, Message, TaskSession

        def _list():
            service = _get_conversation_service()
            service.get_conversation(conversation_id, account)
            db = service.db
            latest = (
                db.session.query(Message)
                .filter(Message.conversation_id == conversation_id)
                .order_by(Message.created_at.desc())
                .first()
            )
            from internal.service.task_session_service import TaskSessionService

            return TaskSessionService(db=db).list_tasks(
                conversation_id, latest.id if latest else None
            )

        try:
            tasks = await _to_thread(_list)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        return _ok(tasks)

    @quart_app.get("/conversations/<uuid:conversation_id>/tasks/<uuid:task_session_id>")
    async def async_task_detail(conversation_id, task_session_id) -> Response:
        """任务详情：inline 返回父消息轨迹；detached 额外返回子会话消息。"""
        account, err = await _resolve_account()
        if err is not None:
            return err
        from internal.exception import NotFoundException
        from internal.model import Message, MessageAgentThought

        def _detail():
            service = _get_conversation_service()
            service.get_conversation(conversation_id, account)
            db = service.db
            from internal.service.task_session_service import TaskSessionService

            task_service = TaskSessionService(db=db)
            task = task_service.get_task(conversation_id, task_session_id)
            if task is None:
                raise ValueError("task not found")
            trace = (
                db.session.query(MessageAgentThought)
                .filter(MessageAgentThought.message_id == task.parent_message_id)
                .order_by(MessageAgentThought.created_at.asc())
                .limit(300)
                .all()
            )
            messages = []
            if task.child_conversation_id:
                rows = (
                    db.session.query(Message)
                    .filter(Message.conversation_id == task.child_conversation_id)
                    .order_by(Message.created_at.asc())
                    .limit(100)
                    .all()
                )
                messages = [
                    {
                        "id": str(row.id),
                        "query": row.query,
                        "answer": row.answer,
                        "created_at": row.created_at.isoformat() if row.created_at else None,
                    }
                    for row in rows
                ]
            detail = [item for item in task_service.list_tasks(conversation_id) if item["id"] == str(task.id)]
            # 完整结果：列表里的 result_preview 只保留 500 字，详情必须给全文，
            # 否则 completed 任务只能看到被截断的一段，用户无从判断到底做成了什么
            # （2026-11-24 截图：出片草稿任务详情被截断）。
            payload = getattr(task, "result_payload", None) or {}
            full_result = ""
            if isinstance(payload, dict):
                full_result = str(
                    payload.get("answer") or payload.get("result") or ""
                ).strip()
            return {
                "task": detail[0] if detail else None,
                "result": full_result,
                "messages": messages,
                "trace": [
                    {
                        "event": row.event,
                        "thought": row.thought,
                        "observation": row.observation,
                        "tool": row.tool,
                        "tool_input": row.tool_input,
                        "created_at": row.created_at.isoformat() if row.created_at else None,
                    }
                    for row in trace
                ],
            }

        try:
            data = await _to_thread(_detail)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        except ValueError:
            return _err("task_not_found", "任务不存在", 404)
        return _ok(data)

    @quart_app.post("/conversations/<uuid:conversation_id>/tasks/<uuid:task_session_id>/detach")
    async def async_detach_task(conversation_id, task_session_id) -> Response:
        """把长任务提升为子会话（幂等）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err
        from internal.exception import NotFoundException

        def _detach():
            service = _get_conversation_service()
            service.get_conversation(conversation_id, account)
            from internal.service.task_session_service import TaskSessionService

            return TaskSessionService(db=service.db).detach(
                conversation_id, task_session_id
            )

        try:
            data = await _to_thread(_detach)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        except ValueError as exc:
            return _err("detach_failed", str(exc), 400)
        return _ok(data)

    @quart_app.post("/conversations/<uuid:conversation_id>/messages/<uuid:message_id>/delete")
    async def async_delete_message(conversation_id, message_id) -> Response:
        """async 删除会话消息。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException

        try:
            await _to_thread(
                _get_conversation_service().delete_message,
                conversation_id,
                message_id,
                account,
            )
        except NotFoundException:
            return _err("message_not_found", "该消息不存在", 404)
        return _ok_msg("删除会话消息成功")

    @quart_app.post("/conversations/<uuid:conversation_id>/messages/<uuid:message_id>/feedback")
    async def async_message_feedback(conversation_id, message_id) -> Response:
        """记录用户对某条回答的点赞/点踩（原因可选）。

        反馈只回填 task_episode（负反馈把 pending/resolved 标为 unresolved 并进入归因），
        不直接修改 Agent/工具配置。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(silent=True) or {}

        from internal.exception import NotFoundException
        from internal.service.message_feedback_service import MessageFeedbackService

        try:
            result = await _to_thread(
                _get_service(MessageFeedbackService).submit,
                account=account,
                conversation_id=conversation_id,
                message_id=message_id,
                rating=payload.get("rating") or "",
                score=payload.get("score"),
                reason=payload.get("reason") or "",
                comment=payload.get("comment") or "",
            )
        except NotFoundException:
            return _err("message_not_found", "该消息不存在", 404)
        except ValueError as exc:
            return _err("invalid_feedback", str(exc), 400)
        return _ok(result)

    @quart_app.get("/conversations/<uuid:conversation_id>/name")
    async def async_get_conversation_name(conversation_id) -> Response:
        """async 获取会话名称。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException

        try:
            conversation = await _to_thread(
                _get_conversation_service().get_conversation, conversation_id, account
            )
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        return _ok({"name": conversation.name})

    @quart_app.get("/conversations/<uuid:conversation_id>/execution-target")
    async def async_get_conversation_execution_target(conversation_id) -> Response:
        """读取会话执行位置：cloud（NULL）或 device（指定设备）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException

        try:
            target = await _to_thread(
                _get_conversation_service().get_execution_target,
                conversation_id,
                account,
            )
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)
        return _ok(target.to_payload())

    @quart_app.patch("/conversations/<uuid:conversation_id>/execution-target")
    async def async_update_conversation_execution_target(conversation_id) -> Response:
        """切换会话执行位置；只写绑定，在线状态由执行时解析器判定。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        scope = str(payload.get("scope") or "").strip().lower()
        device_id = str(payload.get("device_id") or "").strip()

        from internal.exception import NotFoundException

        try:
            target = await _to_thread(
                _get_conversation_service().update_execution_target,
                conversation_id,
                account,
                scope=scope,
                device_id=device_id,
            )
        except NotFoundException as exc:
            return _err("conversation_execution_target_invalid", str(exc), 404)
        return _ok(target.to_payload())

    @quart_app.post("/conversations/<uuid:conversation_id>/name")
    async def async_update_conversation_name(conversation_id) -> Response:
        """async 更新会话名称。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        from internal.schema.conversation_schema import validate_conversation_name

        try:
            name = validate_conversation_name(payload.get("name"))
        except ValueError as exc:
            return _err("invalid_param", str(exc), 400)

        await _to_thread(
            _get_conversation_service().update_conversation,
            conversation_id,
            account,
            name=name,
        )
        return _ok_msg("修改会话名称成功")

    @quart_app.post("/conversations/<uuid:conversation_id>/is-pinned")
    async def async_update_conversation_is_pinned(conversation_id) -> Response:
        """async 更新会话置顶状态。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True) or {}
        is_pinned = bool(payload.get("is_pinned"))

        await _to_thread(
            _get_conversation_service().update_conversation,
            conversation_id,
            account,
            is_pinned=is_pinned,
        )
        return _ok_msg("修改会话置顶状态成功")

    @quart_app.get("/conversations/search")
    async def async_search_conversations() -> Response:
        """async 搜索会话及其消息内容。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        query = str(request.args.get("query") or "")
        raw_limit = request.args.get("limit") or 50
        try:
            limit = max(1, min(int(raw_limit), 200))
        except ValueError:
            limit = 50

        conversations = await _to_thread(
            _get_conversation_service().search_conversations,
            account,
            query,
            limit,
        )
        from internal.schema.conversation_schema import SearchConversationsResp

        resp = SearchConversationsResp(many=True)
        return _ok(resp.dump(conversations))

    @quart_app.get("/conversations/<uuid:conversation_id>/variables")
    async def async_get_variables(conversation_id) -> Response:
        """async 获取会话变量列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.conversation_variable_service import ConversationVariableService

        try:
            await _to_thread(_get_conversation_service().get_conversation, conversation_id, account)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)

        variables = await _to_thread(
            _get_service(ConversationVariableService).get_variables, conversation_id
        )
        return _ok({"list": variables})

    @quart_app.post("/conversations/<uuid:conversation_id>/variables")
    async def async_set_variable(conversation_id) -> Response:
        """async 设置会话变量。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from pydantic import ValidationError
        from internal.exception import NotFoundException
        from internal.schema.conversation_variable_schema import SetVariableReq
        from internal.service.conversation_variable_service import ConversationVariableService

        try:
            await _to_thread(_get_conversation_service().get_conversation, conversation_id, account)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)

        payload = await request.get_json(force=True) or {}
        try:
            req = SetVariableReq(**payload)
        except ValidationError as ex:
            errors = {
                ".".join(str(loc) for loc in error["loc"]): [error["msg"]]
                for error in ex.errors()
            }
            first_msg = next(iter(errors.values()))[0]
            return _json_resp(code="validate_error", message=first_msg, data=errors, status=400)

        variable = await _to_thread(
            _get_service(ConversationVariableService).set_variable,
            conversation_id,
            req.name,
            req.value,
            req.value_type,
        )
        return _ok(variable)

    @quart_app.post("/conversations/<uuid:conversation_id>/variables/batch")
    async def async_batch_set_variables(conversation_id) -> Response:
        """async 批量设置会话变量。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from pydantic import ValidationError
        from internal.exception import NotFoundException
        from internal.schema.conversation_variable_schema import BatchSetVariablesReq
        from internal.service.conversation_variable_service import ConversationVariableService

        try:
            await _to_thread(_get_conversation_service().get_conversation, conversation_id, account)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)

        payload = await request.get_json(force=True) or {}
        try:
            req = BatchSetVariablesReq(**payload)
        except ValidationError as ex:
            errors = {
                ".".join(str(loc) for loc in error["loc"]): [error["msg"]]
                for error in ex.errors()
            }
            first_msg = next(iter(errors.values()))[0]
            return _json_resp(code="validate_error", message=first_msg, data=errors, status=400)

        variables = await _to_thread(
            _get_service(ConversationVariableService).batch_set_variables,
            conversation_id,
            req.variables,
        )
        return _ok({"list": variables})

    @quart_app.post("/conversations/<uuid:conversation_id>/variables/<string:name>/delete")
    async def async_delete_variable(conversation_id, name) -> Response:
        """async 删除会话变量。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.conversation_variable_service import ConversationVariableService

        try:
            await _to_thread(_get_conversation_service().get_conversation, conversation_id, account)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)

        await _to_thread(
            _get_service(ConversationVariableService).delete_variable,
            conversation_id,
            name,
        )
        return _ok_msg("删除变量成功")

    @quart_app.post("/conversations/<uuid:conversation_id>/variables/delete-all")
    async def async_delete_all_variables(conversation_id) -> Response:
        """async 清空会话变量。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.conversation_variable_service import ConversationVariableService

        try:
            await _to_thread(_get_conversation_service().get_conversation, conversation_id, account)
        except NotFoundException:
            return _err("conversation_not_found", "该会话不存在或被删除", 404)

        count = await _to_thread(
            _get_service(ConversationVariableService).delete_variables_by_conversation,
            conversation_id,
        )
        return _ok({"count": count})
