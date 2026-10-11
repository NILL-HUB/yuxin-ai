"""Admin 管理端点 Quart 异步迁移（批次 7）。

将 internal/router/router.py 中以下 handler 注册的 Flask 同步端点迁移为
Quart async 端点（挂载到 asgi_app.quart_app）：
- admin_rbac_handler         -> AdminRbacService
- admin_customer_user_handler -> AdminCustomerUserService
- admin_billing_plan_handler -> AdminBillingPlanService
- admin_storage_handler      -> StorageConfigService / StorageMigrationService
- admin_agent_pool_handler   -> AdminAgentPoolService
- admin_sub_pool_handler     -> AdminSubPoolService

每个端点函数体内第一行 ``from app.http import asgi_app as a``，
以规避模块导入阶段的循环依赖。
"""

import logging
from dataclasses import replace
import json as _json
import os as _os

from quart import request

logger = logging.getLogger(__name__)


_registered = False


def _build_kkfileview_url(url):
    """生成 kkFileView 在线预览地址（与 admin_storage_handler 逻辑一致）。"""
    import base64
    from urllib.parse import quote

    if not url:
        return None
    if url.startswith(("http://", "https://")):
        preview_file_url = url
    else:
        inner_host = (_os.getenv("KKFILEVIEW_FILE_HOST") or "http://llmops-nginx:80").rstrip("/")
        preview_file_url = f"{inner_host}{url}"
    encoded = base64.b64encode(preview_file_url.encode("utf-8")).decode("ascii")
    return f"/kkfileview/onlinePreview?url={quote(encoded, safe='')}"


def _local_file_exists(key) -> bool:
    """本地存储后端下判断文件实体是否仍存在。"""
    import os.path as _osp

    from internal.service.storage.local_storage_service import _get_local_storage_root

    storage_root = _osp.abspath(_get_local_storage_root())
    safe_key = _osp.normpath(key or "").lstrip("/\\")
    if ".." in safe_key.split(_osp.sep):
        return False
    return _osp.isfile(_osp.join(storage_root, safe_key))


def _build_file_items(
    files,
    runtime_storage_service,
    *,
    dedupe_groups=None,
    sources=None,
    valid_ids=None,
):
    """为迁移文件列表补充访问 URL 与 kkFileView 预览 URL。"""
    from internal.lib.helper import datetime_to_timestamp

    dedupe_groups = dedupe_groups or {}
    sources = sources or {}
    valid_ids = valid_ids or set()
    items = []
    for file in files:
        url = None
        kkfileview_url = None
        file_id = str(file.id)
        group_key = (getattr(file, "hash", "") or "").strip() or (file.key or "")
        group = dedupe_groups.get(group_key) or {}
        source = sources.get(file_id) or {
            "type": "unknown",
            "label": "直接上传 / 未知",
        }
        try:
            backend = (getattr(file, "storage_backend", "") or "").strip() or None
            url = runtime_storage_service.get_file_url(file.key, backend=backend)
            file_missing = file_id not in valid_ids
            if file_missing:
                url = None
                kkfileview_url = None
            else:
                kkfileview_url = _build_kkfileview_url(url)
        except Exception:
            pass
        in_use = False
        try:
            from app.http import asgi_app as a
            from internal.service.storage.storage_migration_service import StorageMigrationService
            in_use = a._get_service(StorageMigrationService)._is_file_in_use(file_id)
        except Exception:
            in_use = False
        resolved_backend = (
            (getattr(file, "storage_backend", "") or "").strip()
            or runtime_storage_service.active_backend()
        )
        items.append(
            {
                "id": file_id,
                "name": getattr(file, "name", ""),
                "key": getattr(file, "key", ""),
                "size": getattr(file, "size", 0),
                "extension": getattr(file, "extension", ""),
                "mime_type": getattr(file, "mime_type", ""),
                "hash": getattr(file, "hash", ""),
                "storage_backend": getattr(file, "storage_backend", None),
                "resolved_backend": resolved_backend,
                "url": url,
                "kkfileview_url": kkfileview_url,
                "source_type": source.get("type", "unknown"),
                "source_label": source.get("label", "直接上传 / 未知"),
                "duplicate_count": int(group.get("size") or 1),
                "is_latest": bool(group.get("latest_id") == file_id),
                "is_valid": file_id in valid_ids,
                "in_use": in_use,
                "created_at": datetime_to_timestamp(getattr(file, "created_at", None)),
            }
        )
    return items


def _build_board_executor():
    """构造板块工具执行闸门（无状态，每次新建即可）。"""
    from internal.service.admin_agent_board_tools import BoardToolExecutor

    return BoardToolExecutor()


def _build_draft_service(a):
    """构造通用变更草稿服务（Db 依赖由 injector 提供）。"""
    from internal.service.admin_change_draft_service import AdminChangeDraftService

    return a._get_service(AdminChangeDraftService)


def _build_audit_service():
    """构造审计服务（session=None → 走全局 db.session）。"""
    from internal.service.audit_log_service import AuditLogService

    return AuditLogService()


def _build_execution_service(a, *, board_executor, draft_service, audit_log_service):
    """构造执行编排服务。

    独立成模块级工厂是**刻意留的测试接缝**：该服务的三个依赖都需按请求现场
    组装（board_executor 无状态、draft/audit 依赖 db），因此无法经
    `_get_service` 单例解析；路由测试据此替换整条执行链，避免为了测"路由接线"
    而把真实 DB 写链路拉进来。
    """
    from internal.service.admin_agent_execution_service import (
        AdminAgentExecutionService,
    )

    return AdminAgentExecutionService(
        board_executor=board_executor,
        draft_service=draft_service,
        audit_log_service=audit_log_service,
    )


def _build_budget_gate():
    """构造预算闸门（ADMIN-P4 T2）。

    独立成模块级工厂同样是测试接缝：invoke / usage 路由据此替换为抛错或
    桩计数的替身，避免测路由接线时依赖真实 Redis。
    """
    from internal.core.admin_agent_budget import AdminAgentBudgetGate

    return AdminAgentBudgetGate()


def _list_board_actions() -> dict:
    """拍平板块动作注册表为展示结构。

    返回 ``{"boards": [...板块名...], "actions": [...动作明细...]}``：
    前端既要知道"有哪些板块"（分组渲染），也要知道"每个板块能做什么"
    （动作明细与所需权限点）。
    """
    from internal.core.admin_agent_boards import BOARD_ACTIONS
    from internal.service.admin_agent_board_tools import available_boards

    return {
        "boards": list(available_boards()),
        "actions": [
            {
                "board": action.board,
                "action": action.action,
                "kind": action.kind,
                "permission_code": action.permission_code,
                "description": action.description,
            }
            for action in BOARD_ACTIONS
        ],
    }


def _dump_draft(draft) -> dict:
    """序列化变更草稿（UUID / datetime → 字符串 / 时间戳）。"""
    from internal.lib.helper import datetime_to_timestamp

    return {
        "id": str(draft.id),
        "policy_type": draft.policy_type,
        "target_id": draft.target_id,
        "before_config": draft.before_config or {},
        "after_config": draft.after_config or {},
        "diff": draft.diff or {},
        "impact": draft.impact or {},
        "status": draft.status,
        "created_at": datetime_to_timestamp(draft.created_at),
    }


def _dump_agent_in_thread(agent, dump):
    """写操作后的序列化：在**本线程内**重新查询 attached 实例再 dump。

    为什么需要：写方法（create/update）在 ``auto_commit`` 归还 session 后，ORM 对象即脱管；
    ``_to_thread`` 退出还会 remove session，此后在主线程访问 ``agent.updated_at`` 会抛
    DetachedInstanceError → 业务已写入但接口 500（与审批确认/取消 P0 同型）。

    查不到行时退回入参对象：仅出现在单测替身（无真实落库）或异常场景，
    目的是让「序列化」这一步永远不成为 500 的来源（业务写入结果以服务层返回为准）。
    """
    from internal.extension.database_extension import db
    from internal.model.admin_agent import AdminAgent

    row = None
    try:
        row = db.session.query(AdminAgent).filter(AdminAgent.id == agent.id).one_or_none()
    except Exception:
        logger.warning("写操作后重新查询 Agent 失败，退回入参对象序列化", exc_info=True)
    return dump(row if row is not None else agent)


def _dump_agent(agent) -> dict:
    """序列化管理端 Agent 定义（UUID / datetime → 字符串 / 时间戳）。"""
    from internal.lib.helper import datetime_to_timestamp

    return {
        "id": str(agent.id),
        "name": agent.name,
        "description": agent.description or "",
        "prompt_key": agent.prompt_key,
        "granted_permissions": list(agent.granted_permissions or []),
        "automation_policy": dict(agent.automation_policy or {}),
        "budget_config": dict(agent.budget_config or {}),
        "enabled": bool(agent.enabled),
        "created_at": datetime_to_timestamp(agent.created_at),
        "updated_at": datetime_to_timestamp(agent.updated_at),
    }


def _timestamp(value):
    from internal.lib.helper import datetime_to_timestamp

    return datetime_to_timestamp(value)


async def _admin_memory_confirmation_decision(agent_id, confirmation_id, *, approve: bool):
    """机密记忆读取确认的批准/拒绝（两个端点共用；避免两处各写一套判定）。

    主体键与召回一致（``MemoryOwnerKey.for_admin``）：只有该 Agent 记忆主体的
    确认记录可见/可操作，跨主体一律 404。
    """
    from app.http import asgi_app as a

    permission = "agent_pool:manage"
    admin, err = await a._resolve_admin_permission(permission)
    if err is not None:
        return err

    from uuid import UUID

    from internal.entity.memory_owner_entity import MemoryOwnerKey
    from internal.exception import NotFoundException
    from internal.service.admin_agent_service import AdminAgentService
    from internal.service.memory.read_confirmation_service import (
        MemoryReadConfirmationService,
    )

    admin_user_id = UUID(str(admin.get("id")))

    def _run():
        if a._get_service(AdminAgentService).get_agent(
            agent_id=agent_id, admin_user_id=admin_user_id
        ) is None:
            raise NotFoundException("Agent 不存在")
        owner_key = MemoryOwnerKey.for_admin(admin_user_id, agent_id=agent_id).to_key()
        service = a._get_service(MemoryReadConfirmationService)
        if approve:
            service.confirm(confirmation_id, owner_key=owner_key)
        else:
            service.cancel(confirmation_id, owner_key=owner_key)
        return service.get(confirmation_id, owner_key=owner_key)

    try:
        return a._ok(await a._to_thread(_run))
    except NotFoundException as exc:
        return a._json_resp(code="not_found", message=str(exc), status=404)


def register_routes(quart_app):
    """把批次 7 的 Admin 端点注册到 quart_app（幂等，重复调用直接返回）。"""
    global _registered
    if _registered:
        return
    _registered = True

    def _int_arg(name, default):
        raw = request.args.get(name)
        try:
            return int(raw) if raw not in (None, "") else default
        except (TypeError, ValueError):
            return default

    async def _operator_context():
        from app.http.admin_routes_6 import _get_operator_context

        return await _get_operator_context()

    # ------------------------------------------------------------------
    # admin_rbac_handler -> AdminRbacService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/roles")
    async def admin_rbac_list_roles():
        from app.http import asgi_app as a
        from internal.schema.admin_rbac_schema import RoleResp
        from internal.service.admin_rbac_service import AdminRbacService

        result = await a._to_thread(a._get_service(AdminRbacService).list_roles)
        resp = RoleResp(many=True)
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/roles")
    async def admin_rbac_create_role():
        from app.http import asgi_app as a
        from internal.schema.admin_rbac_schema import RoleResp
        from internal.service.admin_rbac_service import AdminRbacService

        payload = await request.get_json(force=True, silent=True) or {}
        code = str(payload.get("code") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not code:
            return a._json_resp(
                code="validate_error",
                message="角色编码不能为空",
                data={"code": ["角色编码不能为空"]},
                status=400,
            )
        if not name:
            return a._json_resp(
                code="validate_error",
                message="角色名称不能为空",
                data={"name": ["角色名称不能为空"]},
                status=400,
            )
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminRbacService).create_role,
            code=code,
            name=name,
            description=str(payload.get("description") or ""),
            permission_codes=payload.get("permission_codes", []) or [],
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = RoleResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/roles/<string:role_code>")
    async def admin_rbac_get_role(role_code):
        from app.http import asgi_app as a
        from internal.schema.admin_rbac_schema import RoleResp
        from internal.service.admin_rbac_service import AdminRbacService

        result = await a._to_thread(a._get_service(AdminRbacService).get_role, role_code)
        resp = RoleResp()
        return a._ok(resp.dump(result))

    @quart_app.patch("/admin/roles/<string:role_code>")
    async def admin_rbac_update_role(role_code):
        from app.http import asgi_app as a
        from internal.schema.admin_rbac_schema import RoleResp
        from internal.service.admin_rbac_service import AdminRbacService

        payload = await request.get_json(force=True, silent=True) or {}
        operator_id, ip, user_agent = await _operator_context()
        name = payload.get("name")
        if name is not None:
            name = str(name)
        description = payload.get("description")
        if description is not None:
            description = str(description)
        result = await a._to_thread(
            a._get_service(AdminRbacService).update_role,
            role_code,
            name=name,
            description=description,
            permission_codes=payload.get("permission_codes") if "permission_codes" in payload else None,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = RoleResp()
        return a._ok(resp.dump(result))

    @quart_app.delete("/admin/roles/<string:role_code>")
    async def admin_rbac_delete_role(role_code):
        from app.http import asgi_app as a
        from internal.service.admin_rbac_service import AdminRbacService

        operator_id, ip, user_agent = await _operator_context()
        await a._to_thread(
            a._get_service(AdminRbacService).delete_role,
            role_code,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        return a._ok_msg("删除角色成功")

    @quart_app.get("/admin/permissions")
    async def admin_rbac_list_permissions():
        from app.http import asgi_app as a
        from internal.schema.admin_rbac_schema import PermissionResp
        from internal.service.admin_rbac_service import AdminRbacService

        result = await a._to_thread(a._get_service(AdminRbacService).list_permissions)
        resp = PermissionResp(many=True)
        return a._ok(resp.dump(result))

    # ------------------------------------------------------------------
    # admin_agent_handler -> AdminAgentService（管理端 Agent 治理，设计 §4）
    # ------------------------------------------------------------------
    @quart_app.get("/admin/agents/assignable-permissions")
    async def admin_agent_assignable_permissions():
        """返回当前管理员**可下放**的权限点（交集，不是全量目录）。

        设计 §4.3「展示即受限」：管理员看不到自己没有的权限点，无从选择。
        注意：这里返回的是**后端算好的交集**，而不是"把全量目录交给前端过滤"
        ——前端过滤不是安全边界。具体的保存校验在
        `assert_grantable`（第二层），运行时在每次请求实时重算（第三层）。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from internal.schema.admin_agent_schema import (
            AdminAgentAssignablePermissionsResp,
        )
        from internal.service.admin_agent_service import AdminAgentService

        service = a._get_service(AdminAgentService)
        admin_permissions = list(admin.get("permissions") or [])
        codes = await a._to_thread(
            service.list_assignable_permissions,
            admin_permissions=admin_permissions,
        )
        permissions = await a._to_thread(
            service.list_assignable_permission_details,
            admin_permissions=admin_permissions,
        )
        resp = AdminAgentAssignablePermissionsResp()
        return a._ok(resp.dump({"codes": codes, "permissions": permissions}))

    @quart_app.get("/admin/agents/boards")
    async def admin_agent_boards_list():
        """列出已登记的治理板块与动作。

        供前端渲染"这个 Agent 能做什么"，也是 `available_boards()` 的生产消费者。
        注意路径用 `boards` 而非 uuid，与 `/admin/agents/<uuid:agent_id>/*` 不冲突。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        return a._ok(_list_board_actions())

    @quart_app.post("/admin/agents/<uuid:agent_id>/invoke")
    async def admin_agent_invoke(agent_id):
        """执行一个板块动作（管理端 Agent 治理，设计 §7.1 执行四步）。

        权限点由全局 RBAC 门禁强制为 `agent_pool:manage`（见 support.py）——
        执行入口代表"让 Agent 在后台动手"，不接受只读权限触发。

        本路由只做接线：把当前管理员的**实时权限**交给 `get_principal`
        重算三重交集，再把分流/执行/审计交给 `AdminAgentExecutionService`。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from internal.schema.admin_agent_schema import AdminAgentInvokeReq
        from internal.service.admin_agent_service import AdminAgentService

        body = await request.get_json(force=True, silent=True) or {}
        form = AdminAgentInvokeReq()
        try:
            req = form.load(body)
        except Exception as exc:
            return a._json_resp(
                code="validate_error", message=f"参数错误: {exc}", status=400
            )

        # 必须转 UUID：服务层契约声明 admin_user_id: UUID，且
        # admin_agent.owner_admin_user_id 是 UUID 列——传字符串会让
        # get_agent 的属主比较恒不相等，合法属主也会被误判 403。
        from uuid import UUID

        admin_user_id = UUID(str(admin.get("id")))
        admin_permissions = list(admin.get("permissions") or [])

        def _run():
            principal = a._get_service(AdminAgentService).get_principal(
                agent_id=agent_id,
                admin_user_id=admin_user_id,
                admin_permissions=admin_permissions,
            )
            if principal is None:
                return None
            # 预算闸门（ADMIN-P4 T2）：invoke 是"让 Agent 在后台动手"的入口，
            # 执行前先取 agent 定义中的 budget_config 做校验并累计周期用量。
            # 超限抛 AdminAgentBudgetExceeded（ValueError 子类）→ 下方转 400。
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None
            # tokens=0 是正确语义：invoke 执行单个板块动作、不调 LLM，无 token
            # 消耗；带 LLM 的对话链路（AdminAgentChatService.chat）自行记账 token。
            _build_budget_gate().check_and_record(
                str(agent.id), getattr(agent, "budget_config", None) or {}
            )
            execution = _build_execution_service(
                a,
                board_executor=_build_board_executor(),
                draft_service=_build_draft_service(a),
                audit_log_service=_build_audit_service(),
            )
            return execution.run(
                principal,
                board=req["board"],
                action=req["action"],
                payload=req.get("payload") or {},
            )

        try:
            result = await a._to_thread(_run)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        if result is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        return a._ok(result)

    @quart_app.get("/admin/agents/<uuid:agent_id>/budget/usage")
    async def admin_agent_budget_usage(agent_id):
        """查询某 Agent 当前周期的预算用量（执行次数 / token，ADMIN-P4 T2）。

        只读查询 → agent_pool:read（support.py 的 /admin/agents GET 分支已覆盖，
        无需新增路由权限映射）。透出 budget_config（前端展示额度）与当前计数。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from uuid import UUID

        from internal.service.admin_agent_service import AdminAgentService

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None
            budget_config = getattr(agent, "budget_config", None) or {}
            usage = _build_budget_gate().usage(str(agent.id), budget_config)
            return {"budget_config": budget_config, "usage": usage}

        try:
            result = await a._to_thread(_run)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        if result is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        return a._ok(result)

    @quart_app.get("/admin/agents/<uuid:agent_id>/drafts")
    async def admin_agent_drafts(agent_id):
        """列出某 Agent 产出的待应用变更草稿（供后台「待批准变更」消费）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from internal.schema.admin_agent_schema import AdminAgentDraftListResp
        from internal.service.admin_agent_service import AdminAgentService

        # 同 invoke：服务层契约为 UUID，传字符串会误判 403。
        from uuid import UUID

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None
            rows = _build_draft_service(a).list_drafts(status="pending")
            # 草稿表用 impact.agent_id 记录提议者，据此做归属隔离
            mine = [
                d
                for d in rows
                if str((d.impact or {}).get("agent_id") or "") == str(agent_id)
            ]
            return {"items": [_dump_draft(d) for d in mine]}

        try:
            result = await a._to_thread(_run)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        if result is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        resp = AdminAgentDraftListResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/agents/<uuid:agent_id>/drafts/<uuid:draft_id>/apply")
    async def admin_agent_draft_apply(agent_id, draft_id):
        """应用一条待批准变更草稿：**先记账、再执行板块动作**。

        为什么需要这条路由：supervised 档的写动作会产出草稿，Agent 也会告诉管理员
        「去审批界面点应用」——但此前只有「列出草稿」的接口，**没有应用/回滚入口**
        （服务层 `AdminChangeDraftService.apply_draft` 零调用方），草稿永远无法生效，
        supervised 写操作实际是死胡同（实测：草稿已生成、apply 请求 404）。

        执行顺序与 `AdminAgentExecutionService` 一致：先 apply_draft 落台账（审计留痕），
        再调板块实现体；板块校验失败时把可读原因返回（草稿已标记 applied，如需撤销用回滚）。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from uuid import UUID

        from internal.entity.admin_agent_entity import AutomationLevel
        from internal.service.admin_agent_board_tools import BoardToolExecutor
        from internal.service.admin_agent_service import AdminAgentService

        admin_user_id = UUID(str(admin.get("id")))
        admin_permissions = list(admin.get("permissions") or [])

        def _run():
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None, None
            draft = _build_draft_service(a).get_draft(draft_id)
            # 归属隔离：只允许应用本 Agent 提议的草稿
            if str((draft.impact or {}).get("agent_id") or "") not in ("", str(agent_id)):
                raise PermissionError("该草稿不属于此 Agent")
            if str(draft.status) != "pending":
                raise ValueError(f"仅 pending 状态可应用，当前为 {draft.status}")
            board = str((draft.impact or {}).get("board") or draft.policy_type or "")
            action = str((draft.impact or {}).get("action") or "")
            if not board or not action:
                raise ValueError("草稿缺少 board/action 信息，无法执行")
            payload = dict(draft.after_config or {})

            # 身份与权限交集由服务层唯一权威构造（路由不重算三重交集）
            principal = a._get_service(AdminAgentService).get_principal(
                agent_id=agent_id,
                admin_user_id=admin_user_id,
                admin_permissions=admin_permissions,
            )
            if principal is None:
                return None, None
            # 人工「应用」即人工授权：本次按 autonomous 执行（不再二次转草稿）
            principal = replace(
                principal,
                automation_policy={board: AutomationLevel.AUTONOMOUS},
            )
            applied = _build_draft_service(a).apply_draft(
                draft_id=draft_id, applied_by=admin_user_id
            )
            result = BoardToolExecutor().execute(
                principal, board=board, action=action, payload=payload
            )
            return _dump_draft(applied), result

        try:
            dumped, result = await a._to_thread(_run)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except LookupError as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        except Exception as exc:  # noqa: BLE001
            from internal.exception import FailException, NotFoundException

            if isinstance(exc, NotFoundException):
                return a._json_resp(code="not_found", message=str(exc), status=404)
            if isinstance(exc, FailException):
                return a._json_resp(code="validate_error", message=str(exc), status=400)
            raise
        if dumped is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        return a._ok({"draft": dumped, "result": result})

    @quart_app.post("/admin/agents/<uuid:agent_id>/drafts/<uuid:draft_id>/rollback")
    async def admin_agent_draft_rollback(agent_id, draft_id):
        """回滚一条已应用的变更草稿（标记 rolled_back，供审计追溯）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from uuid import UUID

        from internal.service.admin_agent_service import AdminAgentService

        admin_user_id = UUID(str(admin.get("id")))
        payload = await request.get_json(force=True, silent=True) or {}
        reason = str(payload.get("reason") or "").strip()

        def _run():
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None
            draft = _build_draft_service(a).get_draft(draft_id)
            if str((draft.impact or {}).get("agent_id") or "") not in ("", str(agent_id)):
                raise PermissionError("该草稿不属于此 Agent")
            rolled = _build_draft_service(a).rollback_draft(
                draft_id=draft_id, rolled_back_by=admin_user_id, reason=reason
            )
            return _dump_draft(rolled)

        try:
            dumped = await a._to_thread(_run)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except LookupError as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        if dumped is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        return a._ok(dumped)

    @quart_app.post("/admin/agents/<uuid:agent_id>/schedules")
    async def admin_agent_schedule_create(agent_id):
        """为管理端 Agent 创建周期执行任务（ADMIN-P4 T3）。

        body: ``{name, prompt?, cron_expression, board, action, payload?}``。
        board/action/payload 写入 ``input_params``，执行时由
        ``ScheduleExecutionService`` 按 `admin_agent_execution` 分支调
        ``AdminAgentExecutionService.run``。显式传 ``admin_agent_chat=False``
        保持单动作语义（该路由只给精确 board/action，不含对话式任务）。

        PATCH(schedule): 兼容别名——能力已统一到平台级 /admin/schedule-tasks
        （前端已跳转该页）。本路由保留供旧客户端过渡，内部仍调同一
        ScheduleTaskService；收编计划：待旧客户端下线后移除。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from uuid import UUID

        from internal.exception import FailException
        from internal.service.admin_agent_service import AdminAgentService
        from internal.service.schedule_task_service import ScheduleTaskService

        body = await request.get_json(force=True, silent=True) or {}
        admin_user_id = UUID(str(admin.get("id")))
        name = str(body.get("name") or "").strip()
        cron_expression = str(body.get("cron_expression") or "").strip()
        board = str(body.get("board") or "").strip()
        action = str(body.get("action") or "").strip()
        if not name or not cron_expression or not board or not action:
            return a._json_resp(
                code="validate_error",
                message="name/cron_expression/board/action 不能为空",
                status=400,
            )

        def _run():
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None
            return a._get_service(ScheduleTaskService).create_task(
                account=None,
                name=name,
                prompt=str(body.get("prompt") or ""),
                cron_expression=cron_expression,
                owner_type="admin",
                admin_agent_id=agent_id,
                admin_user_id=admin_user_id,
                # B 通道语义是「按精确 board/action 单动作执行」：`create_task`
                # 的 `admin_agent_chat` 默认值为 True（L2 对话链），若沿用默认值，
                # 任务会被改写成 admin_agent_chat 类型并忽略 board/action，请求体
                # 里的 board/action 形同虚设。显式关闭以保持单动作语义。
                admin_agent_chat=False,
                input_params={
                    "board": board,
                    "action": action,
                    "payload": body.get("payload") or {},
                },
            )

        try:
            task = await a._to_thread(_run)
        except FailException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        if task is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        from internal.schema.schedule_task_schema import ScheduleTaskResp

        return a._ok(ScheduleTaskResp.pre_dump_process(task))

    @quart_app.get("/admin/agents/<uuid:agent_id>/schedules")
    async def admin_agent_schedule_list(agent_id):
        """列出某管理端 Agent 的周期执行任务（ADMIN-P4 T3）。

        PATCH(schedule): 兼容别名——能力已统一到平台级 /admin/schedule-tasks
        （前端已跳转该页）。本路由保留供旧客户端过渡，内部仍调同一
        ScheduleTaskService；收编计划：待旧客户端下线后移除。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from internal.schema.schedule_task_schema import ScheduleTaskResp
        from internal.service.schedule_task_service import ScheduleTaskService

        page = _int_arg("page", 1)
        page_size = _int_arg("page_size", 20)
        tasks, total = await a._to_thread(
            a._get_service(ScheduleTaskService).list_tasks,
            None,
            page,
            page_size,
            "admin",
            agent_id=agent_id,
        )
        return a._ok({"items": ScheduleTaskResp.dump_many(tasks), "total": total})

    @quart_app.delete("/admin/agents/<uuid:agent_id>/schedules/<uuid:task_id>")
    async def admin_agent_schedule_delete(agent_id, task_id):
        """删除某管理端 Agent 的周期执行任务（ADMIN-P4 T3）。

        先确认任务确实绑定本 Agent，再进入平台回收站。

        PATCH(schedule): 兼容别名——能力已统一到平台级 /admin/schedule-tasks
        （前端已跳转该页）。本路由保留供旧客户端过渡，内部仍调同一
        ScheduleTaskService；收编计划：待旧客户端下线后移除。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from uuid import UUID

        from internal.exception import FailException
        from internal.service.schedule_task_service import ScheduleTaskService

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            task = a._get_service(ScheduleTaskService).get_task(
                task_id, None, owner_type="admin"
            )
            if task is None or str(task.admin_agent_id or "") != str(agent_id):
                return None
            a._get_service(ScheduleTaskService).delete_task(
                task_id,
                None,
                owner_type="admin",
                agent_id=admin_user_id,
            )
            return True

        try:
            result = await a._to_thread(_run)
        except FailException as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        if result is None:
            return a._json_resp(code="not_found", message="定时任务不存在", status=404)
        return a._ok_msg("删除成功")

    @quart_app.get("/admin/agents/<uuid:agent_id>/memory/stats")
    async def admin_agent_memory_stats(agent_id):
        """管理端 Agent 记忆规模统计 + 最近片段（ADMIN-P4 T4）。

        只读视图（agent_pool:read）；Agent 归属校验后调用
        ``AdminMemoryReadService.memory_stats``（Neo4j 不可用/异常时返回空结构）。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from uuid import UUID

        from internal.service.admin_agent_service import AdminAgentService
        from internal.service.memory.admin_memory_read import AdminMemoryReadService

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None
            return a._get_service(AdminMemoryReadService).memory_stats(
                admin_user_id=admin_user_id, agent_id=agent_id
            )

        result = await a._to_thread(_run)
        if result is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        return a._ok(result)

    @quart_app.get("/admin/agents/<uuid:agent_id>/memory/list")
    async def admin_agent_memory_list(agent_id):
        """分页列出管理端 Agent 的记忆节点（ADMIN-P4 T4）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from uuid import UUID

        from internal.service.admin_agent_service import AdminAgentService
        from internal.service.memory.admin_memory_read import AdminMemoryReadService

        admin_user_id = UUID(str(admin.get("id")))
        page = _int_arg("page", 1)
        page_size = _int_arg("page_size", 20)

        def _run():
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                return None
            return a._get_service(AdminMemoryReadService).list_memories(
                admin_user_id=admin_user_id, agent_id=agent_id, page=page, page_size=page_size
            )

        result = await a._to_thread(_run)
        if result is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        return a._ok(result)

    @quart_app.get("/admin/agents/<uuid:agent_id>/memory/confirmations/<string:confirmation_id>")
    async def admin_agent_memory_confirmation_detail(agent_id, confirmation_id):
        """读取确认详情（机密记忆确认卡片用）。

        主体键与召回一致（``MemoryOwnerKey.for_admin``），跨 Agent/跨管理员一律 404。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from uuid import UUID

        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.exception import NotFoundException
        from internal.service.admin_agent_service import AdminAgentService
        from internal.service.memory.read_confirmation_service import (
            MemoryReadConfirmationService,
        )

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            if a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            ) is None:
                raise NotFoundException("Agent 不存在")
            owner_key = MemoryOwnerKey.for_admin(
                admin_user_id, agent_id=agent_id
            ).to_key()
            return a._get_service(MemoryReadConfirmationService).get(
                confirmation_id, owner_key=owner_key
            )

        try:
            return a._ok(await a._to_thread(_run))
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)

    @quart_app.post(
        "/admin/agents/<uuid:agent_id>/memory/confirmations/<string:confirmation_id>/confirm"
    )
    async def admin_agent_memory_confirmation_confirm(agent_id, confirmation_id):
        """允许读取命中过机密记忆的条目（授权在 TTL 内生效，见确认服务）。"""
        return await _admin_memory_confirmation_decision(
            agent_id, confirmation_id, approve=True
        )

    @quart_app.post(
        "/admin/agents/<uuid:agent_id>/memory/confirmations/<string:confirmation_id>/cancel"
    )
    async def admin_agent_memory_confirmation_cancel(agent_id, confirmation_id):
        """拒绝读取（不写入任何授权）。"""
        return await _admin_memory_confirmation_decision(
            agent_id, confirmation_id, approve=False
        )

    @quart_app.get("/admin/agents")
    async def admin_agent_list():
        """列出当前管理员**自己创建**的管理端 Agent（设计 §2：仅创建者可用）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from internal.schema.admin_agent_schema import AdminAgentListResp
        from internal.service.admin_agent_builtin_agents import AdminAgentBuiltinService
        from internal.service.admin_agent_service import AdminAgentService
        from uuid import UUID

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            # 预置 Agent 幂等补建：首次打开列表即补齐缺失的内置 Agent
            a._get_service(AdminAgentBuiltinService).ensure_builtin_agents(admin_user_id)
            return a._get_service(AdminAgentService).list_agents(admin_user_id=admin_user_id)

        rows = await a._to_thread(_run)
        resp = AdminAgentListResp()
        return a._ok(resp.dump({"items": [_dump_agent(r) for r in rows]}))

    @quart_app.post("/admin/agents")
    async def admin_agent_create():
        """创建一个管理端 Agent，并把权限子集显式下放给它（设计 §4）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from internal.schema.admin_agent_schema import (
            AdminAgentCreateReq,
            AdminAgentResp,
        )
        from internal.service.admin_agent_service import AdminAgentService
        from uuid import UUID

        body = await request.get_json(force=True, silent=True) or {}
        form = AdminAgentCreateReq()
        try:
            req = form.load(body)
        except Exception as exc:
            return a._json_resp(
                code="validate_error", message=f"参数错误: {exc}", status=400
            )

        admin_user_id = UUID(str(admin.get("id")))
        admin_permissions = list(admin.get("permissions") or [])

        def _run():
            return a._get_service(AdminAgentService).create_agent(
                admin_user_id=admin_user_id,
                admin_permissions=admin_permissions,
                name=req["name"],
                description=req.get("description") or "",
                prompt_key=req.get("prompt_key"),
                granted_permissions=req.get("granted_permissions") or [],
                automation_policy=req.get("automation_policy") or {},
                budget_config=req.get("budget_config") or {},
            )

        def _run_and_dump():
            agent = _run()
            # 提交后对象已脱管：必须在本线程内重新查询并序列化
            return _dump_agent_in_thread(agent, _dump_agent)

        try:
            dumped = await a._to_thread(_run_and_dump)
        except ValueError as exc:
            # assert_grantable / _validate_policy 的拒绝（越界下放、非法自动化级别）
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        if dumped is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        resp = AdminAgentResp()
        return a._ok(resp.dump(dumped))

    @quart_app.patch("/admin/agents/<uuid:agent_id>")
    async def admin_agent_update(agent_id):
        """更新管理端 Agent；未提供的字段保持原值。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from internal.schema.admin_agent_schema import (
            AdminAgentResp,
            AdminAgentUpdateReq,
        )
        from internal.service.admin_agent_service import AdminAgentService
        from uuid import UUID

        body = await request.get_json(force=True, silent=True) or {}
        form = AdminAgentUpdateReq()
        try:
            req = form.load(body)
        except Exception as exc:
            return a._json_resp(
                code="validate_error", message=f"参数错误: {exc}", status=400
            )

        admin_user_id = UUID(str(admin.get("id")))
        admin_permissions = list(admin.get("permissions") or [])

        def _run():
            return a._get_service(AdminAgentService).update_agent(
                agent_id=agent_id,
                admin_user_id=admin_user_id,
                admin_permissions=admin_permissions,
                name=req.get("name"),
                description=req.get("description"),
                prompt_key=req.get("prompt_key"),
                granted_permissions=req.get("granted_permissions"),
                automation_policy=req.get("automation_policy"),
                budget_config=req.get("budget_config"),
                enabled=req.get("enabled"),
            )

        def _run_and_dump():
            agent = _run()
            # 提交后对象已脱管：必须在本线程内重新查询并序列化
            return _dump_agent_in_thread(agent, _dump_agent)

        try:
            dumped = await a._to_thread(_run_and_dump)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except LookupError as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        except ValueError as exc:
            return a._json_resp(code="validate_error", message=str(exc), status=400)
        if dumped is None:
            return a._json_resp(code="not_found", message="Agent 不存在", status=404)
        resp = AdminAgentResp()
        return a._ok(resp.dump(dumped))

    @quart_app.delete("/admin/agents/<uuid:agent_id>")
    async def admin_agent_delete(agent_id):
        """删除管理端 Agent（仅创建者）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from internal.service.admin_agent_service import AdminAgentService
        from uuid import UUID

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            a._get_service(AdminAgentService).delete_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )

        try:
            await a._to_thread(_run)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except LookupError as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        return a._ok_msg("删除 Agent 成功")

    @quart_app.post("/admin/memory/gdpr-delete")
    async def admin_memory_gdpr_delete():
        """记忆 GDPR 级联删除：按主体清理 Neo4j + pgvector + Redis（ADMIN-P4）。

        路由只做接线：接收主体分解字段（user / admin / agent），在服务端构造
        ``MemoryOwnerKey``（不信任客户端裸 key），交由 ``MemoryGovernor.gdpr_delete``
        执行并写审计。

        body: ``{subject_type: "user"|"admin"|"agent", subject_id, agent_id?}``
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from uuid import UUID

        body = await request.get_json(force=True, silent=True) or {}
        subject_type = str(body.get("subject_type") or "").strip().lower()
        subject_id = str(body.get("subject_id") or "").strip()
        agent_id = body.get("agent_id")

        from internal.entity.memory_owner_entity import MemoryOwnerKey

        def _bad(message):
            return a._json_resp(code="validate_error", message=message, status=400)

        try:
            if subject_type == "user":
                owner_key = MemoryOwnerKey.for_user(UUID(subject_id)).to_key()
            elif subject_type == "admin":
                owner_key = MemoryOwnerKey.for_admin(UUID(subject_id)).to_key()
            elif subject_type == "agent":
                if not agent_id:
                    return _bad("agent 主体必须提供 agent_id")
                owner_key = MemoryOwnerKey.for_admin(
                    UUID(subject_id), agent_id=UUID(str(agent_id))
                ).to_key()
            else:
                return _bad("subject_type 必须为 user / admin / agent")
        except (TypeError, ValueError):
            return _bad("subject_id / agent_id 必须为合法 UUID")

        def _run():
            from internal.service.memory.memory_governor import MemoryGovernor

            return MemoryGovernor().gdpr_delete(owner_key)

        stats = await a._to_thread(_run)
        return a._ok({"owner_key": owner_key, "stats": stats})

    @quart_app.post("/admin/agents/<uuid:agent_id>/chat")
    async def admin_agent_chat(agent_id):
        """与某个管理端 Agent 对话（SSE 流式）。

        路由只做接线：把当前管理员的**实时权限**与查询交给
        `AdminAgentChatService.chat`，由它完成 principal → 会话 → 提示词
        → 工具循环 → 落库，并逐帧 yield SSE。
        """
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:manage")
        if err is not None:
            return err

        from internal.schema.admin_agent_chat_schema import AdminAgentChatReq
        from internal.service.admin_agent_chat_service import AdminAgentChatService
        from uuid import UUID

        body = await request.get_json(force=True, silent=True) or {}
        form = AdminAgentChatReq()
        try:
            req = form.load(body)
        except Exception as exc:
            return a._json_resp(
                code="validate_error", message=f"参数错误: {exc}", status=400
            )

        # 同 invoke/drafts：服务契约是 UUID，传字符串会让属主比较恒不相等
        admin_user_id = UUID(str(admin.get("id")))
        admin_permissions = list(admin.get("permissions") or [])
        # conversation_id 同为服务契约里的 UUID：schema 只保证它是字符串，
        # 直接透传会让会话查询拿字符串与 UUID 列比较（SQLite 方言下走 UUID
        # 绑定处理，直接 AttributeError），故在此归一化；非法值 400。
        conversation_id = req.get("conversation_id") or None
        if conversation_id is not None:
            try:
                conversation_id = UUID(str(conversation_id))
            except (TypeError, ValueError):
                return a._json_resp(
                    code="validate_error",
                    message="conversation_id 必须为合法 UUID",
                    data={"conversation_id": ["conversation_id 必须为合法 UUID"]},
                    status=400,
                )

        generator = a._get_service(AdminAgentChatService).chat(
            agent_id=agent_id,
            admin_user_id=admin_user_id,
            admin_permissions=admin_permissions,
            query=req["query"],
            conversation_id=conversation_id,
        )
        return a._sse_response(generator)

    @quart_app.get("/admin/agents/<uuid:agent_id>/conversations")
    async def admin_agent_conversations(agent_id):
        """列出某 Agent 的会话（仅创建者可见）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from internal.exception import NotFoundException
        from internal.schema.admin_agent_chat_schema import (
            AdminAgentConversationListResp,
        )
        from internal.service.admin_agent_service import AdminAgentService
        from internal.service.admin_agent_conversation_service import (
            AdminAgentConversationService,
        )
        from uuid import UUID

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            # 先校验 Agent 归属：非属主 → PermissionError；不存在 → 404。
            # `get_agent` 对不存在返回 None（不抛错），若不显式判空，该端点会
            # 对不存在的 Agent 返回 200 + 空列表，与「不存在 404」契约不符。
            agent = a._get_service(AdminAgentService).get_agent(
                agent_id=agent_id, admin_user_id=admin_user_id
            )
            if agent is None:
                raise NotFoundException("Agent 不存在")
            return a._get_service(AdminAgentConversationService).list_conversations(
                admin_agent_id=agent_id, admin_user_id=admin_user_id
            )

        try:
            rows = await a._to_thread(_run)
        except PermissionError as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        resp = AdminAgentConversationListResp()
        return a._ok(
            resp.dump(
                {
                    "items": [
                        {
                            "id": str(row.id),
                            "admin_agent_id": str(row.admin_agent_id),
                            "title": row.title,
                            "created_at": _timestamp(row.created_at),
                            "updated_at": _timestamp(row.updated_at),
                        }
                        for row in rows
                    ]
                }
            )
        )

    @quart_app.get("/admin/agents/conversations/<uuid:conversation_id>/messages")
    async def admin_agent_conversation_messages(conversation_id):
        """列出某会话的消息（仅会话归属管理员可见）。"""
        from app.http import asgi_app as a

        admin, err = await a._resolve_admin_permission("agent_pool:read")
        if err is not None:
            return err

        from internal.exception import ForbiddenException, NotFoundException
        from internal.schema.admin_agent_chat_schema import (
            AdminAgentChatMessageListResp,
        )
        from internal.service.admin_agent_conversation_service import (
            AdminAgentConversationService,
        )
        from uuid import UUID

        admin_user_id = UUID(str(admin.get("id")))

        def _run():
            service = a._get_service(AdminAgentConversationService)
            service.get_conversation(conversation_id, admin_user_id=admin_user_id)
            return service.list_messages(conversation_id=conversation_id)

        try:
            rows = await a._to_thread(_run)
        except ForbiddenException as exc:
            return a._json_resp(code="forbidden", message=str(exc), status=403)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)
        resp = AdminAgentChatMessageListResp()
        return a._ok(
            resp.dump(
                {
                    "items": [
                        {
                            "id": str(row.id),
                            "role": row.role,
                            "content": row.content,
                            "tool_calls": list(row.tool_calls or []),
                            "created_at": _timestamp(row.created_at),
                        }
                        for row in rows
                    ]
                }
            )
        )

    # ------------------------------------------------------------------
    # admin_customer_user_handler -> AdminCustomerUserService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/users")
    async def admin_customer_user_list():
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import AdminCustomerUserPageResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).list_customer_users,
            keyword=request.args.get("keyword") or "",
            status=request.args.get("status") or "",
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
        )
        resp = AdminCustomerUserPageResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/users")
    async def admin_customer_user_create():
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import AdminCustomerUserResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        payload = await request.get_json(force=True, silent=True) or {}
        email = str(payload.get("email") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not email:
            return a._json_resp(
                code="validate_error",
                message="邮箱不能为空",
                data={"email": ["邮箱不能为空"]},
                status=400,
            )
        if not name:
            return a._json_resp(
                code="validate_error",
                message="名称不能为空",
                data={"name": ["名称不能为空"]},
                status=400,
            )
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).create_customer_user,
            email=email,
            name=name,
            password=str(payload.get("password") or ""),
            username=str(payload.get("username") or "").strip(),
            phone=str(payload.get("phone") or "").strip(),
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminCustomerUserResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/users/<uuid:account_id>")
    async def admin_customer_user_get(account_id):
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import AdminCustomerUserResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).get_customer_user, account_id
        )
        resp = AdminCustomerUserResp()
        return a._ok(resp.dump(result))

    @quart_app.patch("/admin/users/<uuid:account_id>")
    async def admin_customer_user_update(account_id):
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import AdminCustomerUserResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        payload = await request.get_json(force=True, silent=True) or {}
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).update_customer_user,
            account_id,
            name=str(payload["name"]) if payload.get("name") is not None else None,
            email=str(payload["email"]) if payload.get("email") is not None else None,
            phone=str(payload["phone"]) if payload.get("phone") is not None else None,
            password=str(payload["password"]) if payload.get("password") is not None else None,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminCustomerUserResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/users/<uuid:account_id>/delete")
    async def admin_customer_user_delete(account_id):
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import AdminCustomerUserResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        payload = await request.get_json(force=True, silent=True) or {}
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).delete_customer_user,
            account_id,
            reason=str(payload.get("reason") or ""),
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
            retention_days=payload.get("retention_days"),
        )
        resp = AdminCustomerUserResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/users/<uuid:account_id>/disable")
    async def admin_customer_user_disable(account_id):
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import AdminCustomerUserResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        payload = await request.get_json(force=True, silent=True) or {}
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).disable_customer_user,
            account_id,
            reason=str(payload.get("reason") or ""),
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminCustomerUserResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/users/<uuid:account_id>/enable")
    async def admin_customer_user_enable(account_id):
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import AdminCustomerUserResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).enable_customer_user,
            account_id,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminCustomerUserResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/users/<uuid:account_id>/sessions/revoke")
    async def admin_customer_user_revoke_sessions(account_id):
        from app.http import asgi_app as a
        from internal.schema.admin_customer_user_schema import RevokeCustomerUserSessionsResp
        from internal.service.admin_customer_user_service import AdminCustomerUserService

        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminCustomerUserService).revoke_customer_user_sessions,
            account_id,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = RevokeCustomerUserSessionsResp()
        return a._ok(resp.dump(result))

    # ------------------------------------------------------------------
    # admin_billing_plan_handler -> AdminBillingPlanService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/plans")
    async def admin_plan_list():
        from app.http import asgi_app as a
        from internal.schema.admin_billing_plan_schema import AdminPlanPageResp
        from internal.service.admin_billing_plan_service import AdminBillingPlanService

        result = await a._to_thread(
            a._get_service(AdminBillingPlanService).list_plans,
            keyword=request.args.get("keyword") or "",
            status=request.args.get("status") or "",
            current_page=_int_arg("current_page", 1),
            page_size=_int_arg("page_size", 20),
        )
        resp = AdminPlanPageResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/plans")
    async def admin_plan_create():
        from app.http import asgi_app as a
        from internal.schema.admin_billing_plan_schema import AdminPlanResp
        from internal.service.admin_billing_plan_service import AdminBillingPlanService

        payload = await request.get_json(force=True, silent=True) or {}
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminBillingPlanService).create_plan,
            payload,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminPlanResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/billing-config")
    async def admin_billing_config_get():
        from app.http import asgi_app as a
        from internal.schema.admin_billing_config_schema import BillingConfigResp
        from internal.service.admin_billing_config_service import AdminBillingConfigService

        code = request.args.get("code") or None
        result = await a._to_thread(a._get_service(AdminBillingConfigService).get_config, code)
        resp = BillingConfigResp()
        return a._ok(resp.dump(result))

    @quart_app.put("/admin/billing-config")
    async def admin_billing_config_upsert():
        from app.http import asgi_app as a
        from internal.schema.admin_billing_config_schema import BillingConfigResp
        from internal.service.admin_billing_config_service import AdminBillingConfigService

        payload = await request.get_json(force=True, silent=True) or {}
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminBillingConfigService).upsert_config,
            payload,
            code=payload.get("code") or None,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = BillingConfigResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/plans/<uuid:plan_id>")
    async def admin_plan_get(plan_id):
        from app.http import asgi_app as a
        from internal.schema.admin_billing_plan_schema import AdminPlanResp
        from internal.service.admin_billing_plan_service import AdminBillingPlanService

        result = await a._to_thread(a._get_service(AdminBillingPlanService).get_plan, plan_id)
        resp = AdminPlanResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/plans/<uuid:plan_id>")
    async def admin_plan_update(plan_id):
        from app.http import asgi_app as a
        from internal.schema.admin_billing_plan_schema import AdminPlanResp
        from internal.service.admin_billing_plan_service import AdminBillingPlanService

        payload = await request.get_json(force=True, silent=True) or {}
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminBillingPlanService).update_plan,
            plan_id,
            payload,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminPlanResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/plans/<uuid:plan_id>/status")
    async def admin_plan_set_status(plan_id):
        from app.http import asgi_app as a
        from internal.schema.admin_billing_plan_schema import AdminPlanResp
        from internal.service.admin_billing_plan_service import AdminBillingPlanService

        payload = await request.get_json(force=True, silent=True) or {}
        status_raw = payload.get("status")
        if status_raw is None or str(status_raw).strip() == "":
            return a._json_resp(
                code="validate_error",
                message="status不能为空",
                data={"status": ["status不能为空"]},
                status=400,
            )
        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminBillingPlanService).set_plan_status,
            plan_id,
            str(status_raw),
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminPlanResp()
        return a._ok(resp.dump(result))

    @quart_app.delete("/admin/plans/<uuid:plan_id>")
    async def admin_plan_delete(plan_id):
        from app.http import asgi_app as a
        from internal.schema.admin_billing_plan_schema import AdminPlanResp
        from internal.service.admin_billing_plan_service import AdminBillingPlanService

        operator_id, ip, user_agent = await _operator_context()
        result = await a._to_thread(
            a._get_service(AdminBillingPlanService).delete_plan,
            plan_id,
            operator_id=operator_id,
            ip=ip,
            user_agent=user_agent,
        )
        resp = AdminPlanResp()
        return a._ok(resp.dump(result))

    # ------------------------------------------------------------------
    # admin_storage_handler -> StorageConfigService / StorageMigrationService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/storage/overview")
    async def admin_storage_overview():
        from app.http import asgi_app as a
        from internal.schema.admin_storage_schema import StorageOverviewSchema
        from internal.service.storage.storage_config_service import StorageConfigService

        active_backend = await a._to_thread(a._get_service(StorageConfigService).get_active_backend)
        configs = await a._to_thread(a._get_service(StorageConfigService).list_configs)
        stats = await a._to_thread(a._get_service(StorageConfigService).get_storage_stats)
        overview = {
            "active_backend": active_backend,
            "backend_items": configs,
            "stats": stats,
        }
        resp = StorageOverviewSchema()
        return a._ok(resp.dump(overview))

    @quart_app.get("/admin/storage/configs")
    async def admin_storage_list_configs():
        from app.http import asgi_app as a
        from internal.schema.admin_storage_schema import StorageConfigListSchema
        from internal.service.storage.storage_config_service import StorageConfigService

        configs = await a._to_thread(a._get_service(StorageConfigService).list_configs)
        resp = StorageConfigListSchema()
        return a._ok(resp.dump({"items": configs}))

    @quart_app.post("/admin/storage/configs/<string:backend>")
    async def admin_storage_update_config(backend):
        from app.http import asgi_app as a
        from internal.schema.admin_storage_schema import StorageConfigItemSchema
        from internal.service.storage.storage_config_service import StorageConfigService

        payload = await request.get_json(force=True, silent=True) or {}
        configs = payload.get("configs") or {}
        if isinstance(configs, str):
            try:
                configs = _json.loads(configs)
            except (ValueError, TypeError):
                configs = {}
        config = await a._to_thread(
            a._get_service(StorageConfigService).upsert_config, backend, configs
        )
        resp = StorageConfigItemSchema()
        return a._ok(resp.dump(config))

    @quart_app.post("/admin/storage/activate")
    async def admin_storage_activate():
        from app.http import asgi_app as a
        from internal.schema.admin_storage_schema import StorageConfigItemSchema
        from internal.service.storage.storage_config_service import (
            SUPPORTED_BACKENDS,
            StorageConfigService,
        )

        payload = await request.get_json(force=True, silent=True) or {}
        backend = str(payload.get("backend") or "").strip()
        if backend not in SUPPORTED_BACKENDS:
            return a._json_resp(
                code="validate_error",
                message=f"必须为 {'/'.join(SUPPORTED_BACKENDS)} 之一",
                data={"backend": [f"必须为 {'/'.join(SUPPORTED_BACKENDS)} 之一"]},
                status=400,
            )
        config = await a._to_thread(a._get_service(StorageConfigService).set_active_backend, backend)
        resp = StorageConfigItemSchema()
        return a._ok(resp.dump(config))

    # ------------------------------------------------------------------
    # admin_sandbox_handler -> SandboxConfigService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/sandbox/overview")
    async def admin_sandbox_overview():
        from app.http import asgi_app as a
        from internal.service.sandbox.sandbox_config_service import SandboxConfigService

        items = await a._to_thread(a._get_service(SandboxConfigService).overview)
        return a._ok({"items": items})

    @quart_app.get("/admin/sandbox/configs")
    async def admin_sandbox_list_configs():
        from app.http import asgi_app as a
        from internal.service.sandbox.sandbox_config_service import SandboxConfigService

        capability = (request.args.get("capability") or "").strip() or None
        items = await a._to_thread(
            a._get_service(SandboxConfigService).list_configs_view, capability
        )
        return a._ok({"items": items})

    @quart_app.post("/admin/sandbox/configs/<string:capability>/<string:backend>")
    async def admin_sandbox_upsert_config(capability, backend):
        from app.http import asgi_app as a
        from internal.exception import ValidateErrorException
        from internal.service.sandbox.sandbox_config_service import SandboxConfigService

        payload = await request.get_json(force=True, silent=True) or {}
        configs = payload.get("configs") or {}
        if isinstance(configs, str):
            try:
                configs = _json.loads(configs)
            except (ValueError, TypeError):
                configs = {}
        # 凭证（键=env 名）；值加密入库，空值表示清除。未传该字段则保持既有凭证不变。
        credentials = payload.get("credentials") or {}
        if isinstance(credentials, str):
            try:
                credentials = _json.loads(credentials)
            except (ValueError, TypeError):
                credentials = {}
        try:
            config = await a._to_thread(
                a._get_service(SandboxConfigService).upsert_config,
                capability,
                backend,
                configs,
                credentials,
            )
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data=None, status=400)
        return a._ok({"item": SandboxConfigService.serialize_config(config)})

    @quart_app.post("/admin/sandbox/activate")
    async def admin_sandbox_activate():
        from app.http import asgi_app as a
        from internal.exception import ValidateErrorException
        from internal.service.sandbox.sandbox_config_service import SandboxConfigService

        payload = await request.get_json(force=True, silent=True) or {}
        capability = str(payload.get("capability") or "").strip()
        backend = str(payload.get("backend") or "").strip()
        if not capability or not backend:
            return a._json_resp(
                code="validate_error",
                message="capability 与 backend 均为必填",
                data={"capability": ["必填"], "backend": ["必填"]},
                status=400,
            )
        try:
            config = await a._to_thread(
                a._get_service(SandboxConfigService).set_active_backend, capability, backend
            )
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data=None, status=400)
        return a._ok({"item": SandboxConfigService.serialize_config(config)})

    @quart_app.post("/admin/sandbox/probe")
    async def admin_sandbox_probe():
        from app.http import asgi_app as a
        from internal.exception import ValidateErrorException
        from internal.service.sandbox.sandbox_config_service import SandboxConfigService

        payload = await request.get_json(force=True, silent=True) or {}
        capability = str(payload.get("capability") or "").strip()
        if not capability:
            return a._json_resp(
                code="validate_error",
                message="capability 为必填",
                data={"capability": ["必填"]},
                status=400,
            )
        try:
            result = await a._to_thread(
                a._get_service(SandboxConfigService).probe, capability
            )
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data=None, status=400)
        return a._ok(result)

    @quart_app.get("/admin/storage/migration/files")
    async def admin_storage_migration_files():
        from app.http import asgi_app as a
        from internal.schema.admin_storage_schema import StorageMigrationListSchema
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy
        from internal.service.storage.storage_config_service import StorageConfigService
        from internal.service.storage.storage_migration_service import StorageMigrationService

        source_backend = (
            (request.args.get("source_backend") or "").strip()
            or await a._to_thread(a._get_service(StorageConfigService).get_active_backend)
        )
        migration_service = a._get_service(StorageMigrationService)
        result = await a._to_thread(
            migration_service.list_files,
            source_backend=source_backend,
            page=_int_arg("page", 1),
            page_size=_int_arg("page_size", 20),
            extension=(request.args.get("extension") or "").strip() or None,
            search_word=(request.args.get("search_word") or "").strip(),
        )
        extensions = await a._to_thread(
            migration_service.list_extensions, source_backend
        )
        file_ids = [str(item.id) for item in result["items"]]
        resolve_sources = getattr(migration_service, "resolve_file_sources", None)
        list_valid_ids = getattr(migration_service, "list_valid_file_ids", None)
        sources = (
            await a._to_thread(resolve_sources, file_ids)
            if resolve_sources is not None
            else {}
        )
        valid_ids = (
            await a._to_thread(list_valid_ids, result["items"])
            if list_valid_ids is not None
            else set()
        )
        items = _build_file_items(
            result["items"],
            a._get_service(RuntimeStorageProxy),
            dedupe_groups=result.get("dedupe_groups") or {},
            sources=sources,
            valid_ids=valid_ids,
        )
        payload = {
            "items": items,
            "total": result["total"],
            "page": result["page"],
            "page_size": result["page_size"],
            "total_pages": result["total_pages"],
            "total_record": result["total_record"],
            "extensions": extensions,
            "summary": result.get("summary") or {},
        }
        resp = StorageMigrationListSchema()
        return a._ok(resp.dump(payload))

    @quart_app.post("/admin/storage/migration/run")
    async def admin_storage_migration_run():
        from app.http import asgi_app as a
        from internal.schema.admin_storage_schema import StorageMigrationResultSchema
        from internal.service.storage.storage_migration_service import StorageMigrationService

        payload = await request.get_json(force=True, silent=True) or {}
        file_ids = payload.get("file_ids") or []
        if not isinstance(file_ids, list):
            file_ids = []
        file_ids = [fid for fid in file_ids if str(fid).strip()]
        result = await a._to_thread(
            a._get_service(StorageMigrationService).migrate,
            source_backend=(payload.get("source_backend") or "").strip(),
            target_backend=(payload.get("target_backend") or "").strip(),
            file_ids=file_ids or None,
            extension=(payload.get("extension") or "").strip() or None,
            search_word=(payload.get("search_word") or "").strip(),
            delete_source=bool(payload.get("delete_source", False)),
        )
        resp = StorageMigrationResultSchema()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/storage/files/delete")
    async def admin_storage_files_delete():
        from app.http import asgi_app as a
        from internal.service.audit_log_service import AuditLogService
        from internal.service.storage.storage_migration_service import StorageMigrationService

        payload = await request.get_json(force=True, silent=True) or {}
        file_ids = payload.get("file_ids") or []
        if not isinstance(file_ids, list):
            file_ids = []
        file_ids = [fid for fid in file_ids if str(fid).strip()]
        if not file_ids:
            return a._json_resp(
                code="validate_error",
                message="file_ids 不能为空",
                data={"file_ids": ["file_ids 不能为空"]},
                status=400,
            )
        from app.http.admin_routes_6 import _get_operator_context
        operator_id, ip, user_agent = await _get_operator_context()
        result = await a._to_thread(
            a._get_service(StorageMigrationService).delete_files,
            file_ids=file_ids,
            force=bool(payload.get("force", False)),
            deleted_by=operator_id,
            retention_days=payload.get("retention_days"),
        )
        if operator_id:
            try:
                await a._to_thread(
                    a._get_service(AuditLogService).record,
                    admin_user_id=operator_id,
                    action="storage.file_delete",
                    resource_type="storage_file",
                    resource_id=",".join(str(fid) for fid in file_ids),
                    ip=ip,
                    user_agent=user_agent,
                    after_data=result,
                )
            except Exception:
                pass
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin_agent_pool_handler -> AdminAgentPoolService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/agent-pool")
    async def admin_agent_pool_list():
        from app.http import asgi_app as a
        from internal.schema.admin_agent_pool_schema import AdminAgentPoolConfigPageResp
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        result = await a._to_thread(
            a._get_service(AdminAgentPoolService).list_configs,
            page=_int_arg("current_page", 1),
            per_page=_int_arg("page_size", 20),
            enabled=request.args.get("enabled") or "",
            keyword=request.args.get("keyword") or "",
        )
        resp = AdminAgentPoolConfigPageResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/agent-pool")
    async def admin_agent_pool_create():
        from app.http import asgi_app as a
        from internal.schema.admin_agent_pool_schema import AdminAgentPoolConfigResp
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(a._get_service(AdminAgentPoolService).create_config, payload)
        resp = AdminAgentPoolConfigResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/agent-pool/stats")
    async def admin_agent_pool_list_stats():
        from app.http import asgi_app as a
        from internal.schema.admin_agent_pool_schema import AdminAgentPoolStatsResp
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        result = await a._to_thread(a._get_service(AdminAgentPoolService).list_pool_stats)
        resp = AdminAgentPoolStatsResp()
        return a._ok(resp.dump(result))

    @quart_app.get("/admin/agent-pool/<uuid:config_id>")
    async def admin_agent_pool_get(config_id):
        from app.http import asgi_app as a
        from internal.schema.admin_agent_pool_schema import AdminAgentPoolConfigResp
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        result = await a._to_thread(a._get_service(AdminAgentPoolService).get_config, config_id)
        resp = AdminAgentPoolConfigResp()
        return a._ok(resp.dump(result))

    @quart_app.patch("/admin/agent-pool/<uuid:config_id>")
    async def admin_agent_pool_update(config_id):
        from app.http import asgi_app as a
        from internal.schema.admin_agent_pool_schema import AdminAgentPoolConfigResp
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(
            a._get_service(AdminAgentPoolService).update_config, config_id, payload
        )
        resp = AdminAgentPoolConfigResp()
        return a._ok(resp.dump(result))

    @quart_app.delete("/admin/agent-pool/<uuid:config_id>")
    async def admin_agent_pool_delete(config_id):
        from app.http import asgi_app as a
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        await a._to_thread(a._get_service(AdminAgentPoolService).delete_config, config_id)
        return a._ok_msg("删除Agent池配置成功")

    @quart_app.post("/admin/agent-pool/<uuid:config_id>/status")
    async def admin_agent_pool_set_status(config_id):
        from app.http import asgi_app as a
        from internal.schema.admin_agent_pool_schema import AdminAgentPoolConfigResp
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        enabled_raw = payload.get("enabled")
        if enabled_raw is None or str(enabled_raw).strip() == "":
            return a._json_resp(
                code="validate_error",
                message="enabled不能为空",
                data={"enabled": ["enabled不能为空"]},
                status=400,
            )
        enabled = str(enabled_raw).lower() == "true"
        result = await a._to_thread(
            a._get_service(AdminAgentPoolService).set_enabled, config_id, enabled
        )
        resp = AdminAgentPoolConfigResp()
        return a._ok(resp.dump(result))

    @quart_app.post("/admin/agent-pool/<uuid:config_id>/health")
    async def admin_agent_pool_check_health(config_id):
        from app.http import asgi_app as a
        from internal.schema.admin_agent_pool_schema import AdminAgentPoolConfigResp
        from internal.service.admin_agent_pool_service import AdminAgentPoolService

        result = await a._to_thread(a._get_service(AdminAgentPoolService).check_health, config_id)
        resp = AdminAgentPoolConfigResp()
        return a._ok(resp.dump(result))

    # ------------------------------------------------------------------
    # admin_sub_pool_handler -> AdminSubPoolService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/sub-pool-definitions")
    async def admin_sub_pool_list():
        from app.http import asgi_app as a
        from internal.service.admin_sub_pool_service import AdminSubPoolService

        result = await a._to_thread(
            a._get_service(AdminSubPoolService).list_definitions,
            page=_int_arg("current_page", 1),
            per_page=_int_arg("page_size", 20),
            pool_type=request.args.get("pool_type") or "",
            enabled=request.args.get("enabled") or "",
            keyword=request.args.get("keyword") or "",
        )
        return a._ok(result)

    @quart_app.post("/admin/sub-pool-definitions")
    async def admin_sub_pool_create():
        from app.http import asgi_app as a
        from internal.service.admin_sub_pool_service import AdminSubPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(a._get_service(AdminSubPoolService).create_definition, payload)
        return a._ok(result)

    @quart_app.get("/admin/sub-pool-definitions/<uuid:def_id>")
    async def admin_sub_pool_get(def_id):
        from app.http import asgi_app as a
        from internal.service.admin_sub_pool_service import AdminSubPoolService

        result = await a._to_thread(a._get_service(AdminSubPoolService).get_definition, def_id)
        return a._ok(result)

    @quart_app.patch("/admin/sub-pool-definitions/<uuid:def_id>")
    async def admin_sub_pool_update(def_id):
        from app.http import asgi_app as a
        from internal.service.admin_sub_pool_service import AdminSubPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        result = await a._to_thread(
            a._get_service(AdminSubPoolService).update_definition, def_id, payload
        )
        return a._ok(result)

    @quart_app.delete("/admin/sub-pool-definitions/<uuid:def_id>")
    async def admin_sub_pool_delete(def_id):
        from app.http import asgi_app as a
        from internal.service.admin_sub_pool_service import AdminSubPoolService

        await a._to_thread(a._get_service(AdminSubPoolService).delete_definition, def_id)
        return a._ok_msg("删除子池定义成功")

    @quart_app.post("/admin/sub-pool-definitions/<uuid:def_id>/status")
    async def admin_sub_pool_set_status(def_id):
        from app.http import asgi_app as a
        from internal.service.admin_sub_pool_service import AdminSubPoolService

        payload = await request.get_json(force=True, silent=True) or {}
        enabled = str(payload.get("enabled", "true")).lower() == "true"
        result = await a._to_thread(
            a._get_service(AdminSubPoolService).set_enabled, def_id, enabled
        )
        return a._ok(result)

    # ------------------------------------------------------------------
    # admin_billing_reconciliation -> AdminBillingReconciliationService
    # ------------------------------------------------------------------
    @quart_app.get("/admin/billing-reconciliations")
    async def admin_billing_reconciliations_list():
        from app.http import asgi_app as a
        from internal.schema.admin_billing_reconciliation_schema import AdminReconciliationResp
        from internal.service.admin_billing_reconciliation_service import (
            AdminBillingReconciliationService,
        )

        current_page = max(int(request.args.get("current_page", 1) or 1), 1)
        page_size = max(int(request.args.get("page_size", 20) or 20), 1)
        alert = request.args.get("alert") or None
        result = await a._to_thread(
            a._get_service(AdminBillingReconciliationService).list_reconciliations,
            alert=alert,
            current_page=current_page,
            page_size=page_size,
        )
        resp = AdminReconciliationResp(many=True)
        return a._ok({"list": resp.dump(result["list"]), "paginator": result["paginator"]})

    @quart_app.get("/admin/billing-reconciliations/margin")
    async def admin_billing_reconciliations_margin():
        from app.http import asgi_app as a
        from internal.service.admin_billing_reconciliation_service import (
            AdminBillingReconciliationService,
        )

        result = await a._to_thread(
            a._get_service(AdminBillingReconciliationService).model_margin_summary
        )
        return a._ok(result)
