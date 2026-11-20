"""管理端 Agent 的板块级聚合工具与执行闸门（设计 §7.1）。

设计要点：
- **一个板块一个工具**，内部按 ``action`` 分支。admin 有上百个端点，
  端点级工具会让工具数远超 selected_tools 上限、拉低 LLM 选择准确率；
  且"板块被授权"的语义天然对应板块级工具。
- **每 action 显式声明所需权限点**，未声明即拒绝（fail closed），
  声明表在 ``internal/core/admin_agent_boards.py``。
- 执行四步（设计 §7.1）：① 校验权限 ② 解析自动化级别 ③ 调 service
  ④ 写审计。本模块负责第 1、3 步与第 2 步的判定；第 2 步的分流落地与
  第 4 步的审计由 ``AdminAgentExecutionService`` 统一负责，避免这些逻辑
  散落在各板块。

service 层不感知 Agent（保持纯粹）：板块工具只是"带边界校验的薄转发"。
"""
from __future__ import annotations

import logging
from typing import Any

from internal.core.admin_agent_boards import boards as _boards
from internal.core.admin_agent_boards import resolve_action
from internal.entity.admin_agent_entity import AdminAgentPrincipal, AutomationLevel
from internal.exception import FailException

logger = logging.getLogger(__name__)


class BoardToolExecutor:
    """板块动作的统一执行闸门与分发器。

    刻意**不用** ``@inject @dataclass``：它不持有状态，且需要能被测试直接
    构造（``BoardToolExecutor()``）。
    """

    def assert_allowed(
        self,
        principal: AdminAgentPrincipal,
        *,
        board: str,
        action: str,
    ):
        """执行四步中第 1、2 步的前置校验。

        Args:
            principal: 已算好三重交集的执行身份。

        Returns:
            已解析的 ``BoardAction``。

        Raises:
            ValueError: (board, action) 未登记（fail closed）。
            PermissionError: 权限不足，或板块处于 blocked 档。
        """
        declared = resolve_action(board, action)

        if not principal.has_permission(declared.permission_code):
            raise PermissionError(
                f"Agent 无权限执行 {board}.{action}"
                f"（需要 {declared.permission_code}）"
            )

        level = principal.automation_level_for(board)
        if level is AutomationLevel.BLOCKED:
            raise PermissionError(f"板块 {board} 已熔断（blocked），拒绝执行")

        return declared

    @staticmethod
    def requires_draft(principal: AdminAgentPrincipal, board: str) -> bool:
        """该板块的写操作是否需要走变更草稿（supervised 档）。

        fail closed：未配置的板块由 ``automation_level_for`` 返回 SUPERVISED，
        因此返回 True ——"忘记配置"不会变成"全自动"。
        """
        return principal.automation_level_for(board) is AutomationLevel.SUPERVISED

    # ------------------------------------------------------------------
    # 板块动作实现
    # ------------------------------------------------------------------

    def execute(
        self,
        principal: AdminAgentPrincipal,
        *,
        board: str,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """执行一个板块动作（**只读或已获批准的写**）。

        写操作的分流（supervised → 草稿 / autonomous → 直接执行）由调用方
        ``AdminAgentExecutionService`` 决定；本方法只负责"权限已通过后真正干活"。

        Raises:
            PermissionError: 权限不足或板块熔断。
            ValueError: (board, action) 未登记。
            FailException: 入参非法，或板块已登记但缺实现体。
        """
        self.assert_allowed(principal, board=board, action=action)
        handler = getattr(self, f"_do_{board}", None)
        if handler is None:
            raise FailException(f"板块 {board} 尚未实现（已登记动作但无实现体）")
        return handler(principal, action=action, payload=payload or {})

    # ------------------------------------------------------------------
    # builtin_tool（P1b 端到端样板板块）
    # ------------------------------------------------------------------

    def _resolve_builtin_tool_ref(self, payload: dict) -> str:
        """把工具引用解析成 builtin_tool.id：接受 id，或按 name(+provider) 唯一定位。

        为什么需要：Agent 的写动作 payload 常只有 name/provider（它按工具名思考），
        而 `set_tool_enabled` 只认 id；不解析会让 supervised 草稿在「应用」时失败。
        """
        raw_id = str(payload.get("tool_id") or "").strip()
        if raw_id:
            return raw_id
        name = str(payload.get("name") or "").strip()
        provider = str(payload.get("provider") or "").strip()
        if not name:
            return ""
        try:
            from internal.extension.database_extension import db
            from internal.model.builtin_tool import BuiltinTool, BuiltinToolProvider

            query = db.session.query(BuiltinTool).filter(BuiltinTool.name == name)
            if provider:
                query = query.join(
                    BuiltinToolProvider, BuiltinTool.provider_id == BuiltinToolProvider.id
                ).filter(BuiltinToolProvider.name == provider)
            rows = query.limit(5).all()
        except Exception:
            logger.warning("按名称解析内置工具失败 name=%s", name, exc_info=True)
            return ""
        if not rows:
            raise FailException(f"找不到内置工具：{name}" + (f"（provider={provider}）" if provider else ""))
        if len(rows) > 1:
            # 同名多 provider：要求补 provider，避免误改
            raise FailException(
                f"工具名 {name} 对应多个 provider，请补充 provider 字段后再试"
            )
        return str(rows[0].id)

    def _do_builtin_tool(
        self, principal: AdminAgentPrincipal, *, action: str, payload: dict
    ) -> dict:
        """内置工具板块的 action 分发。

        复用既有 ``BuiltinToolService``，不重写查询/写入逻辑。
        """
        if action == "list":
            service = self._builtin_tool_service()
            # get_builtin_tools() 返回的是**按 provider 分组**的结构（provider 下嵌套 tools），
            # 且凭证状态挂在 provider 级（credential_status/credential_missing）。
            # 历史缺陷：此处按「扁平工具」读取（item.get("id")/enabled/source），
            # 于是 id/enabled/source 全为 null、凭证状态整体丢失——Agent 拿到的是一份
            # 无标识、无状态、无法据以决策的清单（用户实测：Agent 明确回复"字段全为 null，
            # 我不能凭工具名猜哪些未配置"）。现按真实结构展开为「一工具一行」并带上
            # provider 级凭证状态，让 Agent 能如实回答「哪些工具未配置凭证」。
            providers = service.get_builtin_tools()
            items: list[dict] = []
            for provider in providers or []:
                provider_name = str(provider.get("name") or "")
                for tool in provider.get("tools") or []:
                    items.append(
                        {
                            "provider": provider_name,
                            "provider_label": provider.get("label") or provider_name,
                            "name": tool.get("name"),
                            "label": tool.get("label"),
                            "description": tool.get("description") or "",
                            "enabled": tool.get("enabled", True),
                            "source": tool.get("source") or provider.get("source") or "",
                            "credential_status": provider.get("credential_status") or "ready",
                            "credential_missing": provider.get("credential_missing") or [],
                            "has_credential_requirements": bool(
                                provider.get("has_credential_requirements")
                            ),
                        }
                    )
            not_configured = sorted(
                {
                    item["provider"]
                    for item in items
                    if item["credential_status"] == "not_configured"
                }
            )
            return {
                "board": "builtin_tool",
                "action": "list",
                "total": len(items),
                "provider_count": len(providers or []),
                "not_configured_providers": not_configured,
                "items": items,
            }

        if action == "update_enabled":
            enabled = payload.get("enabled")
            # 入参校验必须**先于**任何有副作用的调用
            if not isinstance(enabled, bool):
                raise FailException("update_enabled 需要布尔 enabled")
            # 工具引用支持 id **或名称**：模型/管理员天然按名称说话（"停用短链接生成"），
            # 而草稿里的 after_config 记的就是它当时给的 payload——只认 tool_id 会让
            # 「Agent 提议 → 管理员点应用」在应用那一刻才因缺 tool_id 失败（实测草稿
            # after_config={name, enabled, provider} 无 tool_id，应用必失败）。
            tool_id = self._resolve_builtin_tool_ref(payload)
            if not tool_id:
                raise FailException(
                    "update_enabled 需要 tool_id（工具 UUID）或可唯一定位的 name/provider"
                )
            tool = self._builtin_tool_service().set_tool_enabled(
                tool_id, enabled, set_custom_source=True
            )
            return {
                "board": "builtin_tool",
                "action": "update_enabled",
                "tool_id": str(getattr(tool, "id", tool_id)),
                "enabled": bool(tool.enabled),
                "source": tool.source,
            }

        if action == "update_metadata":
            tool_id = payload.get("tool_id")
            if not tool_id:
                raise FailException("update_metadata 需要 tool_id")
            data = {
                k: v
                for k, v in payload.items()
                if k in {"label", "description", "task_keywords"}
            }
            if not data:
                raise FailException(
                    "update_metadata 至少需要 label/description/task_keywords 之一"
                )
            from app.http.admin_routes_8 import _builtin_tool_update

            result = _builtin_tool_update(tool_id, data)
            if isinstance(result, dict) and result.get("_errors"):
                raise FailException(f"参数校验失败: {result['_errors']}")
            return {
                "board": "builtin_tool",
                "action": "update_metadata",
                "tool_id": str(tool_id),
                "result": result,
            }

        raise FailException(f"builtin_tool 未实现 action: {action}")

    @staticmethod
    def _builtin_tool_service():
        """取 BuiltinToolService（复用 injector 单例，避免每次重建全量 map）。

        ``BuiltinToolService`` 依赖 ``BuiltinProviderManager``（首次构造会加载
        全部 builtin provider 并 dynamic_import），因此复用单例而非直接实例化。
        """
        from app.http import asgi_app as a
        from internal.service.builtin_tool_service import BuiltinToolService

        return a._get_service(BuiltinToolService)

    # ------------------------------------------------------------------
    # schedule_task（L4：Agent 自治调度）
    # ------------------------------------------------------------------

    @staticmethod
    def validate_payload(*, board: str, action: str, payload: dict) -> None:
        """起草前的参数校验（单一权威，与执行体同一套必填规则）。

        为什么需要：supervised 档的写操作**只落草稿、不执行业务体**，此前草稿阶段
        不校验参数 → Agent 用错误字段名（如 `cron` 而非 `cron_expression`、缺 `prompt`）
        也能"成功"产草稿，人工点「应用」时才 400（2026-11-20 实测：Agent 回答
        「规矩已建好，点应用生效」→ apply 报 create 需要 name/prompt/cron_expression）。
        起草前校验可让 Agent 立刻拿到可读错误并自行修正。
        """
        if board == "schedule_task" and action == "create":
            missing = [
                field
                for field in ("name", "prompt", "cron_expression")
                if not str((payload or {}).get(field) or "").strip()
            ]
            if missing:
                raise ValueError(
                    "schedule_task.create 缺少必填字段："
                    + " / ".join(missing)
                    + "（cron_expression 需 6 段：秒 分 时 日 月 周，"
                      "例如 0 0 9 * * * 表示每天 9 点；prompt 是给 Agent 的执行指令）"
                )

    @staticmethod
    def _schedule_task_service():
        """取 ScheduleTaskService（复用 injector 单例）。"""
        from app.http import asgi_app as a
        from internal.service.schedule_task_service import ScheduleTaskService

        return a._get_service(ScheduleTaskService)

    def _do_schedule_task(
        self, principal: AdminAgentPrincipal, *, action: str, payload: dict
    ) -> dict:
        """定时任务板块：复用 ``ScheduleTaskService``，不重写增删逻辑。

        仅开放 list/create/delete——不开 update：回收站只快照「删除那一刻」，
        改错无回滚路径，「改任务」以 删旧的 + 建新的 表达，两步都在回收站
        覆盖内，安全模型自洽（设计 §7）。

        create 不传 ``admin_agent_chat``：保持默认 ``True``，使平台级任务走
        带记忆的 ``admin_agent_chat`` 链，符合 Agent 自治意图。
        """
        service = self._schedule_task_service()

        if action == "list":
            tasks, total = service.list_tasks(
                None, 1, 50, owner_type="admin", agent_id=principal.agent_id
            )
            return {
                "board": "schedule_task",
                "action": "list",
                "total": total,
                "items": [
                    {
                        "id": str(t.id),
                        "name": t.name,
                        "cron_expression": t.cron_expression,
                        "enabled": t.enabled,
                        "task_type": t.task_type,
                    }
                    for t in tasks
                ],
            }

        if action == "create":
            name = str(payload.get("name") or "").strip()
            prompt = str(payload.get("prompt") or "").strip()
            cron_expression = str(payload.get("cron_expression") or "").strip()
            # 入参校验必须**先于**任何有副作用的调用
            if not name or not prompt or not cron_expression:
                raise FailException("create 需要 name / prompt / cron_expression")
            task = service.create_task(
                None,
                name,
                prompt,
                cron_expression,
                owner_type="admin",
                admin_agent_id=principal.agent_id,
                admin_user_id=principal.admin_user_id,
            )
            return {
                "board": "schedule_task",
                "action": "create",
                "id": str(task.id),
                "name": task.name,
            }

        if action == "delete":
            task_id = payload.get("task_id")
            if not task_id:
                raise FailException("delete 需要 task_id")
            service.delete_task(
                task_id, None, owner_type="admin", agent_id=principal.agent_id
            )
            return {
                "board": "schedule_task",
                "action": "delete",
                "task_id": str(task_id),
            }

        raise FailException(f"schedule_task 未实现 action: {action}")

    # ------------------------------------------------------------------
    # app / workflow / audit / memory（只读巡检板块）
    # ------------------------------------------------------------------

    @staticmethod
    def _uuid_or_fail(value, field: str):
        from uuid import UUID

        try:
            return UUID(str(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise FailException(f"{field} 必须为合法 UUID") from exc

    def _do_app(self, principal: AdminAgentPrincipal, *, action: str, payload: dict) -> dict:
        """应用板块只读：复用 AdminAppService 的分页/详情。"""
        from internal.service.admin_app_service import AdminAppService

        service = AdminAppService()
        if action == "list":
            result = service.list_apps(
                search=str(payload.get("search") or ""),
                status=str(payload.get("status") or "all"),
                current_page=int(payload.get("page") or 1),
                page_size=int(payload.get("page_size") or 20),
            )
            return {"board": "app", "action": "list", **result}
        if action == "get":
            app_id = self._uuid_or_fail(payload.get("app_id"), "app_id")
            return {
                "board": "app",
                "action": "get",
                "item": service.get_app(app_id),
            }
        raise FailException(f"app 未实现 action: {action}")

    def _do_workflow(
        self, principal: AdminAgentPrincipal, *, action: str, payload: dict
    ) -> dict:
        """工作流板块只读：复用 AdminWorkflowService 的分页/详情。"""
        from internal.service.admin_workflow_service import AdminWorkflowService

        service = AdminWorkflowService()
        if action == "list":
            result = service.list_workflows(
                search=str(payload.get("search") or ""),
                status=str(payload.get("status") or "all"),
                current_page=int(payload.get("page") or 1),
                page_size=int(payload.get("page_size") or 20),
            )
            return {"board": "workflow", "action": "list", **result}
        if action == "get":
            workflow_id = self._uuid_or_fail(
                payload.get("workflow_id"), "workflow_id"
            )
            return {
                "board": "workflow",
                "action": "get",
                "item": service.get_workflow(workflow_id),
            }
        raise FailException(f"workflow 未实现 action: {action}")

    def _do_routing_log(
        self, principal: AdminAgentPrincipal, *, action: str, payload: dict
    ) -> dict:
        """路由日志只读：回答「模型/工具怎么选的、降级到哪一跳、为什么」。

        权限点 routing_log:read 早已存在但板块未登记，Agent 此前只能干瞪眼
        （2026-11-20 实测：Agent 主动报告「策略已放开、执行未接入」）。
        只返回摘要字段，不返回完整 payload（单条可达数十 KB）。
        """
        from app.http.module import injector
        from internal.service.routing_log_service import RoutingLogService

        if action != "list":
            raise FailException(f"routing_log 未实现 action: {action}")
        # RoutingLogService 是 @inject dataclass（构造需注入 db），不能用无参构造
        service = injector.get(RoutingLogService)
        raw_account_id = str(payload.get("account_id") or "").strip()
        account_uuid = None
        if raw_account_id:
            try:
                from uuid import UUID as _UUID

                account_uuid = _UUID(raw_account_id)
            except (TypeError, ValueError):
                account_uuid = None
        result = service.page(
            page=int(payload.get("page") or 1),
            page_size=min(int(payload.get("page_size") or 20), 50),
            account_id=account_uuid,
            status=payload.get("status") or None,
            agent_id=payload.get("agent_id") or None,
            agent_pool=payload.get("agent_pool") or None,
            tool_name=payload.get("tool_name") or None,
            tool_pool=payload.get("tool_pool") or None,
            model_id=payload.get("model_id") or None,
            key_id=payload.get("key_id") or None,
            invoke_from=payload.get("invoke_from") or None,
            start_at=payload.get("start_at") or None,
            end_at=payload.get("end_at") or None,
        )
        items = []
        for row in (result.get("list") or result.get("items") or [])[:50]:
            if isinstance(row, dict):
                items.append({
                    "id": row.get("id"),
                    "created_at": row.get("created_at"),
                    "status": row.get("status"),
                    "account_id": row.get("account_id"),
                    "model_selection": row.get("model_selection"),
                    "task_classification": row.get("task_classification"),
                    "user_query": str(row.get("user_query") or "")[:200],
                })
        return {
            "board": "routing_log",
            "action": "list",
            "total": result.get("total") or result.get("paginator", {}).get("total_record"),
            "items": items,
        }

    def _do_audit(self, principal: AdminAgentPrincipal, *, action: str, payload: dict) -> dict:
        """审计板块只读：Agent 巡检的事实来源（不提供写/删除）。"""
        from internal.service.audit_log_service import AuditLogService

        service = AuditLogService()
        if action == "list":
            # 入参别名归一：模型天然会传 `action`（工具动作同名），实现内部用
            # `action_filter` 避免与函数名冲突；此前不一致导致 Agent 传的过滤条件
            # 被静默忽略（2026-11-20 实测：Agent 自己报告"action:delete 被忽略"）。
            action_filter = str(
                payload.get("action_filter") or payload.get("action") or ""
            )
            result = service.list_audit_logs(
                action=action_filter,
                resource_type=str(payload.get("resource_type") or ""),
                admin_user_id=str(payload.get("admin_user_id") or ""),
                account_id=str(payload.get("account_id") or ""),
                start_time=payload.get("start_time"),
                end_time=payload.get("end_time"),
                current_page=int(payload.get("page") or 1),
                page_size=int(payload.get("page_size") or 20),
            )
            return {"board": "audit", "action": "list", **result}
        if action == "overview":
            return {
                "board": "audit",
                "action": "overview",
                **service.overview(
                    action=str(payload.get("action_filter") or ""),
                    resource_type=str(payload.get("resource_type") or ""),
                    start_time=payload.get("start_time"),
                    end_time=payload.get("end_time"),
                ),
            }
        raise FailException(f"audit 未实现 action: {action}")

    def _do_memory(
        self, principal: AdminAgentPrincipal, *, action: str, payload: dict
    ) -> dict:
        """记忆板块只读：主体固定为「当前管理员 + 当前 Agent」，不可越权查询他人。"""
        from internal.service.memory.admin_memory_read import AdminMemoryReadService

        service = AdminMemoryReadService()
        if action == "stats":
            return {
                "board": "memory",
                "action": "stats",
                **service.memory_stats(
                    admin_user_id=principal.admin_user_id,
                    agent_id=principal.agent_id,
                ),
            }
        if action == "list":
            return {
                "board": "memory",
                "action": "list",
                **service.list_memories(
                    admin_user_id=principal.admin_user_id,
                    agent_id=principal.agent_id,
                    page=int(payload.get("page") or 1),
                    page_size=int(payload.get("page_size") or 20),
                    memory_type=str(payload.get("memory_type") or "episode"),
                ),
            }
        raise FailException(f"memory 未实现 action: {action}")


def available_boards() -> tuple[str, ...]:
    """对 LLM 暴露的板块清单（工具 schema 用）。"""
    return _boards()
