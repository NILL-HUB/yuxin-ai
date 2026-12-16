"""知识库与 MCP 路由模块（从 asgi_app.py 拆分）：/space/*、/external-data-sources*、/tool-confirmations*、/mcp-providers*。"""
from dataclasses import asdict
from types import SimpleNamespace
from uuid import UUID

from quart import Response, request

from app.http import support as _support
from app.http.support import (
    _err,
    _field,
    _int_arg,
    _json_resp,
    _ok,
    _ok_msg,
    _resolve_account,
    _to_thread,
)

_registered = False


def _parse_partition_id_arg(raw) -> "UUID | None":
    """解析分区 id query 参数：非法或缺失返回 None。"""
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return UUID(str(raw).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def _get_service(cls):
    return _support._get_service(cls)


# 用户端知识库「单库路径」：/space/knowledge-bases/<uuid>[/...]（列表路径无 uuid，不匹配）
import re as _re

_KB_BASE_PATH_RE = _re.compile(r"^/space/knowledge-bases/([0-9a-fA-F-]{36})(?:/|$)")


def _recycle_delete_payload(obj) -> dict:
    """删除接口回执：是否直接永久删除、体积、自动清理了多少旧条目。

    单条超过账号回收站上限时会被直接彻底销毁、不留在回收站
    （oversize_purged=True），前端必须提示“不可恢复”；其余情况沿用既有成功语义，
    仅多带体积与自动清理摘要。
    """
    result = getattr(obj, "recycle_delete_result", None)
    return {
        "deleted": True,
        "oversize_purged": bool(getattr(result, "oversize_purged", False)),
        "size_bytes": int(getattr(result, "size_bytes", 0) or 0),
        "auto_purged_count": len(getattr(result, "purged_item_ids", []) or []),
        "auto_purged_bytes": int(getattr(result, "auto_purged_bytes", 0) or 0),
    }


def _request_device_id() -> str:
    """请求方设备标识（桌面端经 X-Device-Id 头自报；web/手机为空）。

    本地知识库 = **设备私有**（2026-10-17 用户设计）：用户端按该头过滤可见性；
    Agent 链路不走 HTTP（工具直查 service），跨设备访问不受此限制。
    """
    return str(request.headers.get("X-Device-Id") or "").strip()


async def _resolve_confirmation_actor():
    """解析工具确认主体：统一要求登录（WebApp 游客通道已下线）。"""
    return await _resolve_account()


def _dump_confirmation_in_thread(fn):
    """在线程内完成查询 + 序列化。

    `ToolConfirmationService` 走 `BaseService.auto_commit`，退出时归还（remove）
    scoped session；若在 `to_thread` 里查询、回到事件循环线程再 `dump()`，ORM 对象
    已 detached → 属性访问抛错 → **业务成功但响应 500**（实测：确认写入 confirmed
    后接口返回 500）。因此查询与序列化必须留在同一线程内完成。
    """

    def _run():
        from internal.schema.tool_confirmation_schema import (
            ToolConfirmationListResp,
            ToolConfirmationResp,
        )

        result = fn()
        _mark_grantable(result)
        if isinstance(result, tuple):
            # 分页查询：(rows, paginator) → items + 总条数
            rows, paginator = result
            return ToolConfirmationListResp().dump(
                {"items": rows, "total": paginator.total_record}
            )
        if isinstance(result, list):
            return ToolConfirmationListResp().dump({"items": result, "total": len(result)})
        return ToolConfirmationResp().dump(result)

    return _run


def _mark_grantable(result) -> None:
    """给确认记录挂上 grantable（是否允许「以后不再询问」），供前端决定是否显示勾选框。

    ORM 实例上加临时属性即可被 marshmallow 读取；按 tool_name 去重，避免逐行查库。
    """
    rows = []
    if isinstance(result, tuple):
        rows = list(result[0] or [])
    elif isinstance(result, list):
        rows = list(result)
    elif result is not None:
        rows = [result]
    if not rows:
        return
    try:
        from internal.service.action_review_service import ActionReviewService

        reviewer = _get_service(ActionReviewService)
        cache: dict[str, bool] = {}
        for row in rows:
            name = str(getattr(row, "tool_name", "") or "")
            if not name:
                continue
            if name not in cache:
                cache[name] = bool(reviewer.is_grantable(name))
            try:
                row.grantable = cache[name]
            except Exception:
                pass
    except Exception:
        import logging

        logging.getLogger(__name__).warning("计算确认卡片 grantable 失败", exc_info=True)



def _grant_after_confirm(account, confirmation) -> None:
    """审批卡勾选「以后不再询问」→ 写入用户级工具授权（不可授权的工具静默跳过）。"""
    try:
        from internal.service.action_consequence import resolve_consequence
        from internal.service.action_review_service import ActionReviewService
        from internal.service.user_tool_grant_service import UserToolGrantService

        reviewer = _get_service(ActionReviewService)
        tool_name = str(getattr(confirmation, "tool_name", "") or "")
        if not tool_name or not reviewer.is_grantable(tool_name):
            return
        consequence = resolve_consequence(
            tool_name, getattr(confirmation, "tool_input", None) or {}
        ).consequence
        _get_service(UserToolGrantService).grant(
            account.id,
            tool_name,
            consequence,
            source="card",
            reason="审批卡勾选「以后不再询问」",
        )
    except Exception:
        import logging

        logging.getLogger(__name__).warning("审批卡授权写入失败（不影响本次确认）", exc_info=True)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    def _masked_data_source(row) -> dict:
        """序列化单条数据源并对 config 脱敏，避免密钥回传前端。"""
        from internal.schema.external_data_source_schema import ExternalDataSourceResp
        from internal.service.external_data_source_credentials import mask_config

        payload = ExternalDataSourceResp().dump(row)
        payload["config"] = mask_config(getattr(row, "config", None))
        return payload

    @quart_app.get("/external-data-sources")
    async def async_external_data_source_list() -> Response:
        """async 获取外部数据源列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.external_data_source_service import ExternalDataSourceService

        data_sources = await _to_thread(
            _get_service(ExternalDataSourceService).list_data_sources,
            account=account,
            status=request.args.get("status") or "",
        )
        items = [_masked_data_source(row) for row in data_sources]
        return _ok({"items": items, "total": len(items)})

    @quart_app.post("/external-data-sources")
    async def async_external_data_source_create() -> Response:
        """async 创建外部数据源连接。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.external_data_source_service import ExternalDataSourceService
        from internal.service.knowledge_base_service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        source_name = str(payload.get("source_name") or "").strip()
        source_type = str(payload.get("source_type") or "").strip()
        if not source_name or not source_type:
            return _json_resp(
                code="validate_error",
                message="source_name/source_type 不能为空",
                data={"source_name": ["source_name/source_type 不能为空"]},
                status=400,
            )
        kb_id_raw = payload.get("knowledge_base_id")
        if kb_id_raw:
            knowledge_base = await _to_thread(
                _get_service(KnowledgeBaseService).get_user_content_base,
                UUID(str(kb_id_raw)),
                account,
            )
        else:
            knowledge_base = await _to_thread(
                _get_service(KnowledgeBaseService).create_user_content_base,
                name=source_name,
                account=account,
            )
        data_source = await _to_thread(
            _get_service(ExternalDataSourceService).create_connection,
            account=account,
            knowledge_base=knowledge_base,
            source_type=source_type,
            source_name=source_name,
            config=payload.get("config") or {},
        )
        return _ok(_masked_data_source(data_source))

    @quart_app.get("/external-data-sources/<uuid:data_source_id>")
    async def async_external_data_source_get(data_source_id) -> Response:
        """async 获取外部数据源详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.external_data_source_service import ExternalDataSourceService

        data_source = await _to_thread(
            _get_service(ExternalDataSourceService).get_data_source,
            data_source_id,
            account,
        )
        return _ok(_masked_data_source(data_source))

    @quart_app.delete("/external-data-sources/<uuid:data_source_id>")
    async def async_external_data_source_delete(data_source_id) -> Response:
        """async 删除外部数据源连接（进入回收站，可指定留存天数；agent 代删默认 7 天）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.external_data_source_service import ExternalDataSourceService

        payload = await request.get_json(force=True, silent=True) or {}
        await _to_thread(
            _get_service(ExternalDataSourceService).delete_data_source,
            data_source_id,
            account,
            retention_days=payload.get("retention_days"),
            agent_id=payload.get("agent_id"),
        )
        return _ok({"deleted": True})

    @quart_app.post("/external-data-sources/<uuid:data_source_id>/authorize")
    async def async_external_data_source_authorize(data_source_id) -> Response:
        """async 授权外部数据源。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.external_data_source_service import ExternalDataSourceService

        payload = await request.get_json(force=True, silent=True) or {}
        data_source = await _to_thread(
            _get_service(ExternalDataSourceService).authorize_data_source,
            data_source_id,
            account,
            payload.get("auth_config") or {},
        )
        return _ok(_masked_data_source(data_source))

    @quart_app.post("/external-data-sources/<uuid:data_source_id>/sync")
    async def async_external_data_source_sync(data_source_id) -> Response:
        """async 手动同步外部数据源。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.external_data_source_schema import ExternalDataSourceSyncResp
        from internal.service.external_data_source_service import ExternalDataSourceService

        result = await _to_thread(
            _get_service(ExternalDataSourceService).manual_sync,
            data_source_id,
            account,
        )
        return _ok(ExternalDataSourceSyncResp().dump(result))

    @quart_app.get("/tool-confirmations")
    async def async_tool_confirmation_list() -> Response:
        """async 获取工具确认列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.tool_confirmation_service import ToolConfirmationService

        return _ok(await _to_thread(_dump_confirmation_in_thread(
            lambda: _get_service(ToolConfirmationService).list_confirmations(
                account=account,
                status=request.args.get("status") or "",
                current_page=request.args.get("current_page", 1, type=int),
                page_size=request.args.get("page_size", 20, type=int),
            )
        )))

    @quart_app.get("/tool-confirmations/<uuid:confirmation_id>")
    async def async_tool_confirmation_get(confirmation_id) -> Response:
        """async 获取工具确认详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.tool_confirmation_schema import ToolConfirmationResp
        from internal.service.tool_confirmation_service import ToolConfirmationService

        return _ok(await _to_thread(_dump_confirmation_in_thread(
            lambda: _get_service(ToolConfirmationService).get_confirmation(
                confirmation_id, account
            )
        )))

    @quart_app.post("/tool-confirmations")
    async def async_tool_confirmation_create() -> Response:
        """async 创建工具确认。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.tool_confirmation_schema import ToolConfirmationResp
        from internal.service.tool_confirmation_service import ToolConfirmationService

        payload = await request.get_json(force=True, silent=True) or {}
        tool_name = str(payload.get("tool_name") or "")
        if not tool_name:
            return _json_resp(
                code="validate_error",
                message="tool_name 不能为空",
                data={"tool_name": ["tool_name 不能为空"]},
                status=400,
            )
        return _ok(await _to_thread(_dump_confirmation_in_thread(
            lambda: _get_service(ToolConfirmationService).create_confirmation(
                account=account,
                tool_name=tool_name,
                risk_level=str(payload.get("risk_level") or ""),
                tool_input=payload.get("tool_input"),
                spent_credits=payload.get("spent_credits"),
                reason=str(payload.get("reason") or ""),
                target_system=str(payload.get("target_system") or ""),
                target_environment=str(payload.get("target_environment") or ""),
                execution_summary=str(payload.get("execution_summary") or ""),
                impact_scope=str(payload.get("impact_scope") or ""),
                rollback_strategy=str(payload.get("rollback_strategy") or ""),
                audit_hint=str(payload.get("audit_hint") or ""),
            )
        )))

    @quart_app.post("/tool-confirmations/<uuid:confirmation_id>/confirm")
    async def async_tool_confirmation_confirm(confirmation_id) -> Response:
        """确认工具执行；body.remember=true 时同时写入「以后不再询问」授权。"""
        account, err = await _resolve_confirmation_actor()
        if err is not None:
            return err

        from quart import request

        from internal.service.tool_confirmation_service import ToolConfirmationService

        payload = await request.get_json(force=True, silent=True) or {}
        remember = bool(payload.get("remember"))

        def _confirm_and_maybe_grant():
            confirmation = _get_service(ToolConfirmationService).confirm(
                confirmation_id, account
            )
            if remember:
                _grant_after_confirm(account, confirmation)
            return confirmation

        return _ok(await _to_thread(_dump_confirmation_in_thread(_confirm_and_maybe_grant)))

    @quart_app.post("/tool-confirmations/<uuid:confirmation_id>/cancel")
    async def async_tool_confirmation_cancel(confirmation_id) -> Response:
        """async 取消工具执行。"""
        account, err = await _resolve_confirmation_actor()
        if err is not None:
            return err

        from internal.schema.tool_confirmation_schema import ToolConfirmationResp
        from internal.service.tool_confirmation_service import ToolConfirmationService

        return _ok(await _to_thread(_dump_confirmation_in_thread(
            lambda: _get_service(ToolConfirmationService).cancel(
                confirmation_id, account
            )
        )))

    @quart_app.post("/tool-confirmations/<uuid:confirmation_id>/redirect")
    async def async_tool_confirmation_redirect(confirmation_id) -> Response:
        """async 执行中纠正：确认等待期把用户新消息注入当前轮。"""
        account, err = await _resolve_confirmation_actor()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        message = str(payload.get("message") or "").strip()
        if not message:
            return _json_resp(
                code="validate_error",
                message="redirect message 不能为空",
                status=400,
            )

        from internal.core.agent.adapters.hermes.midturn_redirect import set_redirect
        from internal.service.tool_confirmation_service import ToolConfirmationService

        # 校验确认归属后再写纠正消息，避免任意 confirmation_id 被污染。
        confirmation = await _to_thread(
            _get_service(ToolConfirmationService).get_confirmation,
            confirmation_id,
            account,
        )
        if confirmation.status != "pending":
            return _json_resp(
                code="invalid_state",
                message="该确认已结束，无法再发送纠正",
                status=400,
            )
        ok = await _to_thread(set_redirect, str(confirmation_id), message)
        if not ok:
            return _json_resp(code="internal_error", message="纠正消息暂存失败", status=500)
        return _ok({"redirected": True, "confirmation_id": str(confirmation_id)})

    @quart_app.get("/subtasks/<string:request_id>")
    async def async_subtask_snapshot(request_id) -> Response:
        """async 查询一次 Agent 执行的子任务实时状态（Hermes /agents 对齐）。"""
        account, err = await _resolve_confirmation_actor()
        if err is not None:
            return err

        from internal.service.subtask_registry_service import SubtaskRegistryService

        snapshot = await _to_thread(
            _get_service(SubtaskRegistryService).snapshot,
            str(request_id),
        )
        if snapshot is None:
            return _json_resp(
                code="not_found",
                message="subtask run not found",
                status=404,
            )
        return _ok(snapshot)

    @quart_app.post("/subtasks/<string:request_id>/cancel")
    async def async_subtask_cancel(request_id) -> Response:
        """async 取消一次 Agent 执行（公共子代理生命周期 API）。"""
        account, err = await _resolve_confirmation_actor()
        if err is not None:
            return err

        from internal.service.subtask_registry_service import SubtaskRegistryService

        registry = _get_service(SubtaskRegistryService)
        snapshot = await _to_thread(registry.snapshot, str(request_id))
        if snapshot is None:
            return _json_resp(
                code="not_found",
                message="subtask run not found",
                status=404,
            )
        cancelled = await _to_thread(registry.cancel, str(request_id))
        return _ok({
            "cancelled": cancelled,
            "reason": "" if cancelled else "no_cancel_token_in_this_worker",
        })

    @quart_app.post("/subtasks/<string:request_id>/redirect")
    async def async_subtask_redirect(request_id) -> Response:
        """async 执行中纠正：向一次执行注入用户新指令（任意工具执行阶段）。"""
        account, err = await _resolve_confirmation_actor()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        message = str(payload.get("message") or "").strip()
        if not message:
            return _json_resp(
                code="validate_error",
                message="redirect message 不能为空",
                status=400,
            )

        from internal.core.agent.adapters.hermes.midturn_redirect import (
            set_request_redirect,
        )
        from internal.service.subtask_registry_service import SubtaskRegistryService

        registry = _get_service(SubtaskRegistryService)
        snapshot = await _to_thread(registry.snapshot, str(request_id))
        if snapshot is None:
            return _json_resp(
                code="not_found",
                message="subtask run not found",
                status=404,
            )
        ok = await _to_thread(set_request_redirect, str(request_id), message)
        if not ok:
            return _json_resp(code="internal_error", message="纠正消息暂存失败", status=500)
        return _ok({"redirected": True, "request_id": str(request_id)})

    @quart_app.get("/space/storage/usage")
    async def async_get_storage_usage() -> Response:
        """async 获取用户端存储用量概览（供用量面板）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.storage_quota_service import StorageQuotaService

        summary = await _to_thread(
            _get_service(StorageQuotaService).get_usage_summary,
            account.id,
            device_id=_request_device_id(),
        )
        return _ok(summary)

    @quart_app.get("/space/storage/knowledge-bases")
    async def async_list_kb_storage_usage() -> Response:
        """async 按知识库拆分存储占用（用量卡片 drill-down）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.storage_quota_service import StorageQuotaService

        result = await _to_thread(
            _get_service(StorageQuotaService).list_knowledge_base_usage,
            account.id,
            page=_int_arg("page", 1),
            page_size=_int_arg("page_size", 20),
            search_word=request.args.get("search_word") or "",
            device_id=_request_device_id(),
        )
        return _ok(result)

    @quart_app.before_request
    async def _guard_kb_local_visibility():
        """本地知识库**设备可见性**守门（只作用于用户端单库路径）。

        规则（2026-10-17 用户设计）：`storage_location=local` 的库仅对其**归属
        设备**可见——请求方设备（X-Device-Id）不匹配（含 web/手机无本机身份）
        一律 404、不泄漏存在性；云端库不受限。Agent 链路（工具/检索）直查
        service、不经本中间件——「手机端控制本机，小钰能找到本机内容」成立。
        """
        match = _KB_BASE_PATH_RE.match(request.path)
        if not match:
            return None
        from internal.model import KnowledgeBase
        from internal.service import KnowledgeBaseService

        try:
            base = await _to_thread(
                _get_service(KnowledgeBaseService).get, KnowledgeBase, UUID(match.group(1))
            )
        except Exception:
            # 解析失败一律放行到端点（由端点按既有鉴权/404 语义处理，避免误伤）
            return None
        if base is None:
            return None
        if str(getattr(base, "storage_location", "") or "cloud") != "local":
            return None
        device_id = _request_device_id()
        owner_device = str(getattr(base, "local_device_id", "") or "")
        if device_id and owner_device and device_id == owner_device:
            return None
        return _json_resp(code="not_found", message="知识库不存在", data={}, status=404)

    @quart_app.get("/space/knowledge-bases")
    async def async_get_knowledge_bases_with_page() -> Response:
        """async 获取用户端知识库分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.knowledge_base_schema import GetKnowledgeBasesWithPageResp
        from internal.service import KnowledgeBaseService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            search_word=_field(request.args.get("search_word"), None),
        )
        knowledge_bases, paginator = await _to_thread(
            _get_service(KnowledgeBaseService).list_user_content_bases,
            req,
            account,
            requester_device_id=_request_device_id(),
        )
        resp = GetKnowledgeBasesWithPageResp(many=True)
        return _ok({"list": resp.dump(knowledge_bases), "paginator": asdict(paginator)})

    @quart_app.post("/space/knowledge-bases")
    async def async_create_knowledge_base() -> Response:
        """async 创建用户端知识库。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error",
                message="知识库名称不能为空",
                data={"name": ["知识库名称不能为空"]},
                status=400,
            )
        storage_location = str(payload.get("storage_location") or "cloud").strip().lower()
        request_device_id = _request_device_id()
        if storage_location == "local" and not request_device_id:
            # 本机库必须知道"落在哪台设备"——web/手机无本机身份，不能建
            return _err(
                "validate_error",
                "本机知识库需要桌面客户端在线创建（内容存在你的电脑上）",
                400,
            )
        req = SimpleNamespace(
            name=_field(name),
            description=_field(str(payload.get("description") or "")),
            icon=_field(str(payload.get("icon") or "")),
            base_type=_field(str(payload.get("base_type") or "mixed")),
            partition_mode=_field(str(payload.get("partition_mode") or "none")),
            # 存储位置（cloud/local）：**必须透传**——service 读 req.storage_location，
            # 漏了这一层会静默落成默认 cloud（2026-10-17 实测：建"本机"库落成云端）
            storage_location=_field(storage_location),
            # 本地库：归属设备=创建方设备；自定义目录（空=桌面端默认根）
            local_device_id=_field(request_device_id if storage_location == "local" else ""),
            local_root=_field(str(payload.get("local_root") or "") if storage_location == "local" else ""),
        )
        await _to_thread(
            _get_service(KnowledgeBaseService).create_user_content_base_with_req,
            req,
            account,
        )
        return _ok_msg("创建知识库成功")

    @quart_app.get("/space/knowledge-bases/<uuid:knowledge_base_id>")
    async def async_get_knowledge_base(knowledge_base_id) -> Response:
        """async 获取知识库详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.knowledge_base_schema import GetKnowledgeBaseResp
        from internal.service import KnowledgeBaseService

        knowledge_base = await _to_thread(
            _get_service(KnowledgeBaseService).get_user_content_base_detail,
            knowledge_base_id,
            account,
        )
        return _ok(GetKnowledgeBaseResp().dump(knowledge_base))

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>")
    async def async_update_knowledge_base(knowledge_base_id) -> Response:
        """async 更新知识库。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        req = SimpleNamespace(
            name=_field(str(payload.get("name") or "")),
            description=_field(str(payload.get("description") or "")),
            icon=_field(str(payload.get("icon") or "")),
            # 存储位置可建后切换（只影响后续新内容落点）：空串=不改动（service 语义）
            storage_location=_field(str(payload.get("storage_location") or "")),
            enabled=_field(payload.get("enabled")),
            auto_collect_artifacts=_field(payload.get("auto_collect_artifacts")),
        )
        await _to_thread(
            _get_service(KnowledgeBaseService).update_user_content_base,
            knowledge_base_id,
            req,
            account,
        )
        return _ok_msg("更新知识库成功")

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/backfill-artifacts")
    async def async_backfill_my_assets(knowledge_base_id) -> Response:
        """把文件中心历史产物补录进「我的资产」（用户手动触发，幂等）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err
        from internal.entity.knowledge_entity import KnowledgeCreatedFrom
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service import KnowledgeBaseService

        service = _get_service(KnowledgeBaseService)
        try:
            base = await _to_thread(
                service.get_user_content_base, knowledge_base_id, account
            )
            if str(getattr(base, "created_from", "") or "") != KnowledgeCreatedFrom.MY_ASSETS.value:
                raise ValidateErrorException("只有「我的资产」支持回填历史产物")
            result = await _to_thread(service.backfill_my_assets, account)
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return _json_resp(code="validate_error", message=str(exc), status=400)
        return _ok(result)

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/delete")
    async def async_delete_knowledge_base(knowledge_base_id) -> Response:
        """async 删除知识库（进入回收站，可指定留存天数；agent 代删默认 7 天）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        deleted = await _to_thread(
            _get_service(KnowledgeBaseService).delete_user_content_base,
            knowledge_base_id,
            account,
            retention_days=payload.get("retention_days"),
            agent_id=payload.get("agent_id"),
        )
        return _ok(_recycle_delete_payload(deleted))

    @quart_app.get("/space/knowledge-bases/<uuid:knowledge_base_id>/partitions")
    async def async_list_partitions(knowledge_base_id) -> Response:
        """async 列出知识库分区（两级树，供前端导航）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_partition_service import KnowledgePartitionService

        # 先校验板块归属，避免越权读取他人分区结构
        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        partitions = await _to_thread(
            _get_service(KnowledgePartitionService).list_partitions,
            knowledge_base_id,
        )
        return _ok([
            {
                "id": str(partition.id),
                "name": partition.name,
                "partition_key": partition.partition_key,
                "parent_id": str(partition.parent_id) if partition.parent_id else "",
                "description": partition.description or "",
                "sort_order": partition.sort_order or 0,
            }
            for partition in partitions
        ])

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/partitions")
    async def async_create_partition(knowledge_base_id) -> Response:
        """async 创建知识库分区（最多两级）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_partition_service import KnowledgePartitionService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error",
                message="分区名称不能为空",
                data={"name": ["分区名称不能为空"]},
                status=400,
            )

        parent_id_raw = str(payload.get("parent_id") or "").strip()
        parent_id = None
        if parent_id_raw:
            try:
                parent_id = UUID(parent_id_raw)
            except (TypeError, ValueError):
                return _json_resp(
                    code="validate_error",
                    message="父分区标识非法",
                    data={"parent_id": ["父分区标识非法"]},
                    status=400,
                )

        # partition_key 未传时由名称派生（唯一约束要求非空）
        partition_key = str(payload.get("partition_key") or "").strip() or name

        # sort_order 来自 JSON body（注意不能用 _int_arg，它只读 query 参数）
        try:
            sort_order = int(payload.get("sort_order") or 0)
        except (TypeError, ValueError):
            sort_order = 0

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        partition = await _to_thread(
            _get_service(KnowledgePartitionService).create_partition,
            knowledge_base_id=knowledge_base_id,
            name=name,
            partition_key=partition_key,
            parent_id=parent_id,
            description=str(payload.get("description") or ""),
            sort_order=sort_order,
        )
        return _ok({"id": str(partition.id), "name": partition.name})

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/partitions/<uuid:partition_id>/delete"
    )
    async def async_delete_partition(knowledge_base_id, partition_id) -> Response:
        """async 删除分区（分区非空时拒绝）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_partition_service import KnowledgePartitionService

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        await _to_thread(
            _get_service(KnowledgePartitionService).delete_partition,
            knowledge_base_id,
            partition_id,
        )
        return _ok_msg("删除分区成功")

    @quart_app.get("/space/knowledge-bases/tags")
    async def async_list_knowledge_tags() -> Response:
        """列出当前账号的标签（知识库素材打标选择器）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_tag_service import KnowledgeTagService

        tags = await _to_thread(
            _get_service(KnowledgeTagService).list_account_tags, account.id
        )
        return _ok([{"id": str(tag.id), "name": tag.name} for tag in tags])

    @quart_app.post("/space/knowledge-bases/tags")
    async def async_create_knowledge_tag() -> Response:
        """创建当前账号的自定义标签（同名幂等）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_tag_service import KnowledgeTagService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error",
                message="标签名称不能为空",
                data={"name": ["标签名称不能为空"]},
                status=400,
            )
        try:
            tag = await _to_thread(
                _get_service(KnowledgeTagService).create_account_tag,
                account.id,
                name,
            )
        except Exception as exc:
            return _err("validate_error", str(exc), 400)
        return _ok({"id": str(tag.id), "name": tag.name})

    @quart_app.get("/space/knowledge-bases/<uuid:knowledge_base_id>/image-groups")
    async def async_list_image_groups(knowledge_base_id) -> Response:
        """列出知识库图片组。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        groups = await _to_thread(
            _get_service(KnowledgeImageGroupService).list_groups,
            knowledge_base_id,
            account.id,
        )
        return _ok(
            [
                {
                    "id": str(group.id),
                    "name": group.name,
                    "description": group.description or "",
                    "cover_document_id": str(group.cover_document_id) if group.cover_document_id else "",
                    "item_count": int(getattr(group, "item_count", 0) or 0),
                }
                for group in groups
            ]
        )

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/image-groups")
    async def async_create_image_group(knowledge_base_id) -> Response:
        """创建图片组（可同时指定图片素材列表）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        payload = await request.get_json(force=True, silent=True) or {}
        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        try:
            group = await _to_thread(
                _get_service(KnowledgeImageGroupService).create_group,
                knowledge_base_id,
                account.id,
                payload.get("name"),
                str(payload.get("description") or ""),
                payload.get("document_ids") or [],
            )
        except ValidateErrorException as exc:
            return _json_resp(code="validate_error", message=str(exc), status=400)
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        return _ok(
            {
                "id": str(group.id),
                "name": group.name,
                "description": group.description or "",
                "item_count": int(getattr(group, "item_count", 0) or 0),
            }
        )

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/image-groups/<uuid:group_id>"
    )
    async def async_update_image_group(knowledge_base_id, group_id) -> Response:
        """更新图片组名称/描述/封面。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        payload = await request.get_json(force=True, silent=True) or {}
        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        try:
            group = await _to_thread(
                _get_service(KnowledgeImageGroupService).update_group,
                knowledge_base_id,
                group_id,
                account.id,
                name=payload.get("name") if "name" in payload else None,
                description=(
                    payload.get("description") if "description" in payload else None
                ),
                cover_document_id=(
                    payload.get("cover_document_id")
                    if "cover_document_id" in payload
                    else None
                ),
            )
        except ValidateErrorException as exc:
            return _json_resp(code="validate_error", message=str(exc), status=400)
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        return _ok(
            {
                "id": str(group.id),
                "name": group.name,
                "description": group.description or "",
                "cover_document_id": str(group.cover_document_id) if group.cover_document_id else "",
            }
        )

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/image-groups/<uuid:group_id>/delete"
    )
    async def async_delete_image_group(knowledge_base_id, group_id) -> Response:
        """删除图片组（不删除组内图片素材）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        try:
            await _to_thread(
                _get_service(KnowledgeImageGroupService).delete_group,
                knowledge_base_id,
                group_id,
                account.id,
            )
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        return _ok_msg("删除图片组成功")

    @quart_app.get(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/image-groups/<uuid:group_id>/items"
    )
    async def async_list_image_group_items(knowledge_base_id, group_id) -> Response:
        """列出图片组内素材。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        try:
            items = await _to_thread(
                _get_service(KnowledgeImageGroupService).list_group_items,
                knowledge_base_id,
                group_id,
                account.id,
            )
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        return _ok(items)

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/image-groups/<uuid:group_id>/items"
    )
    async def async_add_image_group_item(knowledge_base_id, group_id) -> Response:
        """把图片素材加入图片组。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        payload = await request.get_json(force=True, silent=True) or {}
        document_id_raw = str(payload.get("document_id") or "").strip()
        try:
            document_uuid = UUID(document_id_raw)
        except (TypeError, ValueError):
            return _json_resp(
                code="validate_error",
                message="素材标识不能为空或非法",
                status=400,
            )
        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        try:
            item = await _to_thread(
                _get_service(KnowledgeImageGroupService).add_item,
                knowledge_base_id,
                group_id,
                account.id,
                document_uuid,
                caption=str(payload.get("caption") or ""),
                sort_order=payload.get("sort_order"),
            )
        except ValidateErrorException as exc:
            return _json_resp(code="validate_error", message=str(exc), status=400)
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        return _ok({"id": str(item.id), "document_id": str(document_uuid)})

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/image-groups/<uuid:group_id>/items/<uuid:document_id>/delete"
    )
    async def async_remove_image_group_item(knowledge_base_id, group_id, document_id) -> Response:
        """把图片素材从图片组移除（不删除素材）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        try:
            await _to_thread(
                _get_service(KnowledgeImageGroupService).remove_item,
                knowledge_base_id,
                group_id,
                account.id,
                document_id,
            )
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        return _ok_msg("移除成功")

    @quart_app.get(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/image-groups"
    )
    async def async_list_document_image_groups(knowledge_base_id, document_id) -> Response:
        """列出素材所属的图片组。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_image_group_service import KnowledgeImageGroupService

        await _to_thread(
            _get_service(KnowledgeBaseService).ensure_document_in_base,
            knowledge_base_id,
            document_id,
            account,
        )
        groups = await _to_thread(
            _get_service(KnowledgeImageGroupService).list_document_groups,
            knowledge_base_id,
            document_id,
            account.id,
        )
        return _ok(
            [
                {
                    "id": str(group.id),
                    "name": group.name,
                    "item_count": int(getattr(group, "item_count", 0) or 0),
                }
                for group in groups
            ]
        )

    @quart_app.get("/space/knowledge-bases/<uuid:knowledge_base_id>/tags")
    async def async_list_knowledge_base_tags(knowledge_base_id) -> Response:
        """列出知识库板块级标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_tag_service import KnowledgeTagService

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        tags = await _to_thread(
            _get_service(KnowledgeTagService).list_base_tags,
            knowledge_base_id,
        )
        return _ok([{"id": str(tag.id), "name": tag.name} for tag in tags])

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/tags")
    async def async_attach_knowledge_base_tag(knowledge_base_id) -> Response:
        """为知识库板块打标签（仅允许当前账号自己的标签）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_tag_service import KnowledgeTagService

        payload = await request.get_json(force=True, silent=True) or {}
        tag_id_raw = str(payload.get("tag_id") or "").strip()
        if not tag_id_raw:
            return _json_resp(
                code="validate_error",
                message="标签标识不能为空",
                data={"tag_id": ["标签标识不能为空"]},
                status=400,
            )
        try:
            tag_id = UUID(tag_id_raw)
        except (TypeError, ValueError):
            return _json_resp(
                code="validate_error",
                message="标签标识非法",
                data={"tag_id": ["标签标识非法"]},
                status=400,
            )
        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        owned_tag = await _to_thread(
            _get_service(KnowledgeTagService).get_owned_active_tag,
            account.id,
            tag_id,
        )
        if owned_tag is None:
            return _json_resp(
                code="not_found",
                message="标签不存在或不属于当前账号",
                status=404,
            )
        link = await _to_thread(
            _get_service(KnowledgeTagService).attach_base_tag,
            account.id,
            knowledge_base_id,
            tag_id,
        )
        return _ok({"id": str(link.id)})

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/tags/<uuid:tag_id>/delete"
    )
    async def async_detach_knowledge_base_tag(knowledge_base_id, tag_id) -> Response:
        """移除知识库板块标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_tag_service import KnowledgeTagService

        await _to_thread(
            _get_service(KnowledgeBaseService).get_accessible_base,
            knowledge_base_id,
            account,
        )
        await _to_thread(
            _get_service(KnowledgeTagService).detach_base_tag,
            knowledge_base_id,
            tag_id,
        )
        return _ok_msg("移除标签成功")

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/tags/suggest"
    )
    async def async_suggest_document_tags(knowledge_base_id, document_id) -> Response:
        """自动打标建议：从当前账号已有标签中推荐相关标签，apply=true 时直接添加。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import FailException
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_tag_service import KnowledgeTagService

        await _to_thread(
            _get_service(KnowledgeBaseService).ensure_document_in_base,
            knowledge_base_id,
            document_id,
            account,
        )
        payload = await request.get_json(force=True, silent=True) or {}
        apply_now = bool(payload.get("apply"))
        try:
            suggestions = await _to_thread(
                _get_service(KnowledgeTagService).suggest_document_tags,
                document_id,
                account.id,
            )
        except FailException as exc:
            return _json_resp(code="fail", message=str(exc), status=400)
        suggestion_payload = [
            {"id": str(tag.id), "name": tag.name} for tag in suggestions
        ]
        applied: list[dict[str, str]] = []
        if apply_now:
            for tag in suggestions:
                link = await _to_thread(
                    _get_service(KnowledgeTagService).attach_document_tag,
                    account.id,
                    document_id,
                    tag.id,
                    verify_document=True,
                )
                applied.append({"id": str(link.id), "tag_id": str(tag.id), "name": tag.name})
        return _ok({"suggestions": suggestion_payload, "applied": applied})

    @quart_app.get(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/tags"
    )
    async def async_list_document_tags(knowledge_base_id, document_id) -> Response:
        """async 列出素材标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_tag_service import KnowledgeTagService

        # 校验板块归属 + 素材必须属于该板块（防按任意 document_id 读取标签）
        await _to_thread(
            _get_service(KnowledgeBaseService).ensure_document_in_base,
            knowledge_base_id,
            document_id,
            account,
        )
        tags = await _to_thread(
            _get_service(KnowledgeTagService).list_document_tags,
            document_id,
        )
        return _ok([{"id": str(tag.id), "name": tag.name} for tag in tags])

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/tags"
    )
    async def async_attach_document_tag(knowledge_base_id, document_id) -> Response:
        """async 为素材打标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_tag_service import KnowledgeTagService

        payload = await request.get_json(force=True, silent=True) or {}
        tag_id_raw = str(payload.get("tag_id") or "").strip()
        if not tag_id_raw:
            return _json_resp(
                code="validate_error",
                message="标签标识不能为空",
                data={"tag_id": ["标签标识不能为空"]},
                status=400,
            )
        try:
            tag_id = UUID(tag_id_raw)
        except (TypeError, ValueError):
            return _json_resp(
                code="validate_error",
                message="标签标识非法",
                data={"tag_id": ["标签标识非法"]},
                status=400,
            )

        # 校验板块归属 + 素材必须属于该板块（防 IDOR）
        await _to_thread(
            _get_service(KnowledgeBaseService).ensure_document_in_base,
            knowledge_base_id,
            document_id,
            account,
        )
        owned_tag = await _to_thread(
            _get_service(KnowledgeTagService).get_owned_active_tag,
            account.id,
            tag_id,
        )
        if owned_tag is None:
            return _json_resp(
                code="not_found",
                message="标签不存在或不属于当前账号",
                status=404,
            )
        link = await _to_thread(
            _get_service(KnowledgeTagService).attach_document_tag,
            account.id,
            document_id,
            tag_id,
            verify_document=True,
        )
        return _ok({"id": str(link.id)})

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>"
        "/tags/<uuid:tag_id>/delete"
    )
    async def async_detach_document_tag(knowledge_base_id, document_id, tag_id) -> Response:
        """async 移除素材标签。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.knowledge_tag_service import KnowledgeTagService

        # 校验板块归属 + 素材必须属于该板块（防 IDOR）
        await _to_thread(
            _get_service(KnowledgeBaseService).ensure_document_in_base,
            knowledge_base_id,
            document_id,
            account,
        )
        await _to_thread(
            _get_service(KnowledgeTagService).detach_document_tag,
            document_id,
            tag_id,
        )
        return _ok_msg("移除标签成功")

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/hit")
    async def async_hit_test(knowledge_base_id) -> Response:
        """async 知识库召回测试。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.entity.dataset_entity import RetrievalStrategy
        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        # 字段口径必须与服务的读取一致（query / retrieval_strategy / k）。
        # 历史 bug：此处只构造了 top_k，而 hit_test 读 req.k / req.retrieval_strategy，
        # 召回测试必然 500（AttributeError）。
        query = str(payload.get("query") or "").strip()
        if not query:
            return _json_resp(
                code="validate_error",
                message="查询语句不能为空",
                data={"query": ["查询语句不能为空"]},
                status=400,
            )
        # 默认与生产对话一致用 hybrid（向量 + 全文）：实测（2026-11-21 01:40，8 篇文档
        # 5 个查询）纯 semantic 的 Top1 只对 1/5（「尿酸」召回「杭州攻略」），
        # 而对话链路（hybrid + rerank）能正确答出体检数据。召回测试页应与线上一致。
        retrieval_strategy = str(payload.get("retrieval_strategy") or RetrievalStrategy.HYBRID.value).strip().lower()
        if retrieval_strategy not in {item.value for item in RetrievalStrategy}:
            return _json_resp(
                code="validate_error",
                message="检索策略格式错误",
                data={"retrieval_strategy": ["检索策略格式错误"]},
                status=400,
            )
        try:
            k = int(payload.get("k") or 5)
        except (TypeError, ValueError):
            k = 5
        raw_score = payload.get("score")
        try:
            score = float(raw_score) if raw_score is not None else None
        except (TypeError, ValueError):
            score = None
        req = SimpleNamespace(
            query=_field(query),
            retrieval_strategy=_field(retrieval_strategy),
            k=_field(max(1, min(10, k))),
            score=_field(score),
        )
        hit_result = await _to_thread(
            _get_service(KnowledgeBaseService).hit_test,
            knowledge_base_id,
            req,
            account,
        )
        return _ok(hit_result)

    @quart_app.get("/space/knowledge-bases/<uuid:knowledge_base_id>/documents")
    async def async_get_documents_with_page(knowledge_base_id) -> Response:
        """async 获取知识库文档分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.entity.dataset_entity import DocumentStatus
        from internal.entity.knowledge_entity import DocumentMediaType
        from internal.schema.knowledge_base_schema import GetKnowledgeDocumentsWithPageResp
        from internal.service import KnowledgeBaseService

        status_value = str(request.args.get("status") or "").strip().lower()
        if status_value and status_value not in {item.value for item in DocumentStatus}:
            return _json_resp(
                code="validate_error",
                message="处理状态取值不合法",
                data={"status": ["处理状态取值不合法"]},
                status=400,
            )
        media_type_value = str(request.args.get("media_type") or "").strip().lower()
        if media_type_value and media_type_value not in {item.value for item in DocumentMediaType}:
            return _json_resp(
                code="validate_error",
                message="媒体类型取值不合法",
                data={"media_type": ["媒体类型取值不合法"]},
                status=400,
            )
        image_group_value = str(request.args.get("image_group_id") or "").strip()
        if image_group_value:
            try:
                UUID(image_group_value)
            except (TypeError, ValueError):
                return _json_resp(
                    code="validate_error",
                    message="图片组标识非法",
                    data={"image_group_id": ["图片组标识非法"]},
                    status=400,
                )
        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            search_word=_field(request.args.get("search_word"), None),
            partition_id=_field(_parse_partition_id_arg(request.args.get("partition_id")), None),
            status=_field(status_value),
            media_type=_field(media_type_value),
            image_group_id=_field(image_group_value),
        )
        documents, paginator = await _to_thread(
            _get_service(KnowledgeBaseService).get_documents_with_page,
            knowledge_base_id,
            req,
            account,
        )
        resp = GetKnowledgeDocumentsWithPageResp(many=True)
        return _ok({"list": resp.dump(documents), "paginator": asdict(paginator)})

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/upload")
    async def async_upload_document(knowledge_base_id) -> Response:
        """async 上传文档到知识库。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService
        from internal.service.upload_policy_service import UploadPolicyService

        limit_bytes = await _to_thread(
            lambda: _get_service(UploadPolicyService).resolve_direct_upload_limit(
                account.id
            )
        )
        if request.content_length and request.content_length > limit_bytes + 1024 * 1024:
            return _json_resp(
                code="validate_error",
                message=(
                    f"单个文件不能超过 {max(1, limit_bytes // (1024 * 1024))}MB，"
                    "请升级套餐或使用分片上传"
                ),
                status=400,
            )
        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return _json_resp(
                code="validate_error",
                message="请选择要上传的文件",
                data={"file": ["请选择要上传的文件"]},
                status=400,
            )
        form = (await request.form) or {}
        partition_id = str(form.get("partition_id") or "").strip() or None
        await _to_thread(
            _get_service(KnowledgeBaseService).upload_document,
            knowledge_base_id,
            file,
            account,
            partition_id=partition_id,
        )
        return _ok_msg("上传文档成功")

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/local-import")
    async def async_import_local_documents(knowledge_base_id) -> Response:
        """桌面端本机导入：登记已复制到库根目录的文件（不上传云端、不计配额）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service import KnowledgeBaseService

        payload = await request.get_json(silent=True)
        paths = payload.get("paths") if isinstance(payload, dict) else None
        if not isinstance(paths, list) or not paths:
            return _json_resp(
                code="validate_error",
                message="请选择要导入的本机文件",
                status=400,
            )
        try:
            partition_id = str((payload or {}).get("partition_id") or "").strip() or None
            documents = await _to_thread(
                lambda: _get_service(KnowledgeBaseService).import_local_documents(
                    knowledge_base_id,
                    account,
                    paths=paths,
                    device_id=_request_device_id(),
                    partition_id=partition_id,
                )
            )
        except NotFoundException as exc:
            return _json_resp(code="not_found", message=str(exc), status=404)
        except ValidateErrorException as exc:
            return _json_resp(code="validate_error", message=str(exc), status=400)
        return _ok(
            {
                "count": len(documents),
                "documents": [
                    {"id": str(document.id), "name": document.name}
                    for document in documents
                ],
            }
        )

    @quart_app.get("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>")
    async def async_get_document(knowledge_base_id, document_id) -> Response:
        """async 获取文档详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.knowledge_base_schema import GetKnowledgeDocumentResp
        from internal.service import KnowledgeBaseService

        document = await _to_thread(
            _get_service(KnowledgeBaseService).get_document_detail,
            knowledge_base_id,
            document_id,
            account,
        )
        return _ok(GetKnowledgeDocumentResp().dump(document))

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/update"
    )
    async def async_update_document(knowledge_base_id, document_id) -> Response:
        """更新素材名称/所属分区。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.exception import ValidateErrorException
        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        updates = {}
        if "name" in payload:
            updates["name"] = payload.get("name")
        if "partition_id" in payload:
            updates["partition_id"] = payload.get("partition_id")
        if not updates:
            return _err("validate_error", "没有可更新的字段", 400)
        try:
            document = await _to_thread(
                _get_service(KnowledgeBaseService).update_document,
                knowledge_base_id,
                document_id,
                account,
                updates,
            )
        except ValidateErrorException as exc:
            return _json_resp(code="validate_error", message=str(exc), status=400)
        return _ok(
            {
                "id": str(document.id),
                "name": getattr(document, "name", ""),
                "partition_id": str(getattr(document, "partition_id", "") or "") or None,
            }
        )

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/delete")
    async def async_delete_document(knowledge_base_id, document_id) -> Response:
        """async 删除文档（进入回收站，可指定留存天数；agent 代删默认 7 天）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        deleted = await _to_thread(
            _get_service(KnowledgeBaseService).delete_document,
            knowledge_base_id,
            document_id,
            account,
            retention_days=payload.get("retention_days"),
            agent_id=payload.get("agent_id"),
        )
        return _ok(_recycle_delete_payload(deleted))

    @quart_app.post(
        "/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/reparse"
    )
    async def async_reparse_document(knowledge_base_id, document_id) -> Response:
        """async 重新解析失败/卡住的文档（复用索引 Celery 任务，I-021）。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        result = await _to_thread(
            _get_service(KnowledgeBaseService).reparse_document,
            knowledge_base_id,
            document_id,
            account,
        )
        return _ok(result)

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/l2")
    async def async_trigger_document_l2(knowledge_base_id, document_id) -> Response:
        """async 触发某素材的 L2 深度解析（按需，不做定时轮询）。

        请求体可选 `start_sec` / `end_sec`：给出时按显式区间密抽，
        否则由 L1 命中帧自动推导窗口。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        await _to_thread(
            _get_service(KnowledgeBaseService).trigger_document_l2,
            knowledge_base_id,
            document_id,
            account,
            start_sec=payload.get("start_sec"),
            end_sec=payload.get("end_sec"),
        )
        return _ok_msg("L2 深度解析已触发")

    @quart_app.get("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/segments")
    async def async_get_segments_with_page(knowledge_base_id, document_id) -> Response:
        """async 获取文档片段分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.knowledge_base_schema import GetKnowledgeSegmentsWithPageResp
        from internal.service import KnowledgeBaseService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            search_word=_field(request.args.get("search_word"), None),
        )
        segments, paginator = await _to_thread(
            _get_service(KnowledgeBaseService).get_segments_with_page,
            knowledge_base_id,
            document_id,
            req,
            account,
        )
        resp = GetKnowledgeSegmentsWithPageResp(many=True)
        return _ok({"list": resp.dump(segments), "paginator": asdict(paginator)})

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/segments/<uuid:segment_id>")
    async def async_update_segment(knowledge_base_id, document_id, segment_id) -> Response:
        """async 更新文档片段。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        # 字段口径必须与 UpdateKnowledgeSegmentReq 及服务读取一致（enabled / content）。
        # 历史 bug：此处构造 is_enabled，服务读 req.enabled → AttributeError（必 500）；
        # 且 content 缺省被补成 ""，只切启停会把片段内容清空。未提供的字段一律传 None。
        raw_enabled = payload.get("enabled")
        if isinstance(raw_enabled, str):
            normalized = raw_enabled.strip().lower()
            if normalized in {"true", "1"}:
                raw_enabled = True
            elif normalized in {"false", "0"}:
                raw_enabled = False
            else:
                return _err("validate_error", "enabled 必须是布尔值（true/false）", 400)
        elif raw_enabled is not None and not isinstance(raw_enabled, bool):
            return _err("validate_error", "enabled 必须是布尔值（true/false）", 400)

        req = SimpleNamespace(
            enabled=_field(raw_enabled),
            content=_field(payload.get("content")),
        )
        await _to_thread(
            _get_service(KnowledgeBaseService).update_segment,
            knowledge_base_id,
            document_id,
            segment_id,
            req,
            account,
        )
        return _ok_msg("更新片段成功")

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/documents/<uuid:document_id>/reassemble")
    async def async_reassemble_document(knowledge_base_id, document_id) -> Response:
        """async 按时间线编排重建视频（成片编辑器提交入口）。

        请求体：`{"clips": [{"document_id": "...", "segment_index": 3}, ...], "name": ""}`
        `segment_index` 为 1-based 段落序号，0/缺省取整段。结构性校验在前
        （片段非空 / 必含 document_id / 序号非负整数），业务校验（素材归属、
        序号越界、文件下载）留在 `VideoEditService.reassemble_document`。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err

        payload = await request.get_json(force=True, silent=True) or {}
        clips = payload.get("clips")
        if not isinstance(clips, list) or not clips:
            return _err("invalid_param", "编排至少需要一个片段")
        for clip in clips:
            if not isinstance(clip, dict) or not str(clip.get("document_id") or "").strip():
                return _err("invalid_param", "编排片段缺少 document_id")
            try:
                segment_index = int(clip.get("segment_index") or 0)
            except (TypeError, ValueError):
                return _err("invalid_param", "编排片段的段落序号必须是整数（0 表示整段）")
            if segment_index < 0:
                return _err("invalid_param", "编排片段的段落序号不能为负")

        from internal.task.video_edit_tasks import video_reassemble_task

        async_result = await _to_thread(
            video_reassemble_task.delay,
            str(knowledge_base_id), str(document_id), clips,
            str(payload.get("name") or "").strip(), str(account.id),
        )
        return _ok({"task_id": str(getattr(async_result, "id", ""))})

    @quart_app.post("/space/knowledge-bases/<uuid:knowledge_base_id>/regenerate-icon")
    async def async_knowledge_base_regenerate_icon(knowledge_base_id) -> Response:
        """async 重新生成知识库图标。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        icon_url = await _to_thread(
            _get_service(KnowledgeBaseService).regenerate_icon, knowledge_base_id, account
        )
        return _ok({"icon": icon_url})

    @quart_app.post("/space/knowledge-bases/generate-icon-preview")
    async def async_knowledge_base_generate_icon_preview() -> Response:
        """async 生成知识库图标预览。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import KnowledgeBaseService

        payload = await request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip()
        if not name:
            return _json_resp(
                code="validate_error",
                message="知识库名称不能为空",
                data={"name": ["知识库名称不能为空"]},
                status=400,
            )
        icon_url = await _to_thread(
            _get_service(KnowledgeBaseService).generate_icon_preview,
            name,
            str(payload.get("description") or ""),
        )
        return _ok({"icon": icon_url})

    @quart_app.get("/space/system-knowledge-bases")
    async def async_list_system_knowledge_bases() -> Response:
        """async 列出对 Agent 可读的系统知识库。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service.scoped_knowledge_service import UserContentKnowledgeService

        user_content_service = _get_service(UserContentKnowledgeService)
        bases = await _to_thread(user_content_service.list_readable_system_bases)
        result = [
            {
                "id": str(base.id),
                "name": base.name,
                "description": base.description or "",
                "knowledge_scope": base.knowledge_scope,
            }
            for base in bases
        ]
        return _ok({"list": result})

    @quart_app.get("/mcp-providers/categories")
    async def async_get_mcp_categories_for_space() -> Response:
        """async 获取个人空间 MCP 分类列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.mcp_schema import GetMcpCategoriesResp

        return _ok(GetMcpCategoriesResp().dump({}))

    @quart_app.get("/mcp-providers")
    async def async_get_mcp_providers_with_page() -> Response:
        """async 获取个人 MCP 分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.mcp_schema import McpProviderResp
        from internal.service.mcp_service import McpService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            search_word=_field(request.args.get("search_word"), None),
        )
        providers, paginator = await _to_thread(
            _get_service(McpService).get_mcp_providers_with_page, req, account
        )
        resp = McpProviderResp(many=True)
        return _ok({"list": resp.dump(providers), "paginator": asdict(paginator)})

    @quart_app.get("/mcp-providers/<uuid:provider_id>")
    async def async_get_mcp_provider(provider_id) -> Response:
        """async 获取个人 MCP 详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.mcp_schema import McpProviderResp
        from internal.service.mcp_service import McpService

        provider = await _to_thread(
            _get_service(McpService).get_mcp_provider, provider_id, account
        )
        return _ok(McpProviderResp().dump(provider))

