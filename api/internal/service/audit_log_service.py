import math
import uuid as uuid_lib
from importlib import import_module

from internal.extension.database_extension import db
from internal.lib.helper import naive_utc_epoch
from internal.model.admin import AuditLog
from internal.service.audit_labels import (
    TOOL_NAME_LABELS,
    action_label,
    resource_label,
)


# 资源类型 -> （模型所在模块, 模型类名, 用于匹配 resource_id 的列, 名称列按优先级）
# 快照只在 create/update/delete 类操作里写入名称，像 disable/enable/set_status
# 这类状态变更只记录状态字段，因此需要回源表按 resource_id 补全可读名称。
_RESOURCE_NAME_LOOKUPS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "admin_user": ("internal.model.admin", "AdminUser", "id", ("name", "username", "email")),
    "role": ("internal.model.admin", "Role", "id", ("name", "code")),
    "customer_user": ("internal.model.account", "Account", "id", ("name", "username", "email")),
    "account": ("internal.model.account", "Account", "id", ("name", "username", "email")),
    "plan": ("internal.model.billing", "Plan", "id", ("name", "code")),
    "redeem_code_batch": ("internal.model.billing", "RedeemCodeBatch", "id", ("name", "description")),
    "redeem_code": ("internal.model.billing", "RedeemCode", "id", ("code_mask",)),
    "billing_config": ("internal.model.billing", "BillingConfig", "code", ("code", "description")),
    "skill": ("internal.model.skill", "SkillPackage", "id", ("label", "name")),
    "mcp": ("internal.model.mcp", "McpProvider", "id", ("label", "name")),
    "tool": ("internal.model.api_tool", "ApiTool", "id", ("name",)),
    "api_tool": ("internal.model.api_tool", "ApiToolProvider", "id", ("name",)),
    "storage_file": ("internal.model.upload_file", "UploadFile", "id", ("name", "key")),
    "upload_file": ("internal.model.upload_file", "UploadFile", "id", ("name", "key")),
    "system_knowledge": ("internal.model.knowledge", "KnowledgeBase", "id", ("name", "description")),
    "knowledge_base": ("internal.model.knowledge", "KnowledgeBase", "id", ("name", "description")),
    "knowledge_document": ("internal.model.knowledge", "KnowledgeDocument", "id", ("name",)),
    "external_data_source": ("internal.model.knowledge", "ExternalDataSource", "id", ("source_name",)),
    "app": ("internal.model.app", "App", "id", ("name",)),
    "workflow": ("internal.model.workflow", "Workflow", "id", ("name",)),
    "schedule_task": ("internal.model.schedule_task", "ScheduleTask", "id", ("name",)),
    "conversation": ("internal.model.conversation", "Conversation", "id", ("name",)),
    "purchase_order": ("internal.model.distribution", "PurchaseOrder", "id", ("order_no",)),
    "return_request": ("internal.model.distribution", "ReturnRequest", "id", ("reason",)),
    "payment_provider_config": (
        "internal.model.distribution",
        "PaymentProviderConfig",
        "provider",
        ("name", "provider"),
    ),
    "model": ("internal.model.resource_pool_entity", "ResourcePoolConfig", "id", ("display_name", "model_name")),
    "model_provider": ("internal.model.model_provider_entity", "ModelProviderConfig", "id", ("label", "name")),
    "orchestration_flag": (
        "internal.model.orchestration_feature_flag",
        "OrchestrationFeatureFlagModel",
        "id",
        ("name", "code"),
    ),
    "prompt_template": ("internal.model.prompt_template", "PromptTemplate", "prompt_key", ("name", "prompt_key")),
    # distribution_relation 的 resource_id 记录的是被绑定的邀请账户（invitee account）id
    "distribution_relation": (
        "internal.model.account",
        "Account",
        "id",
        ("name", "username", "email"),
    ),
}


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid_lib.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


# 审计载荷单字段上限（2026-11-20 实测事故）：Agent 巡检调用 audit.list 时，
# 工具结果被整段写入 after_data —— 单条审计达 25MB；下一次 audit.list 又把它读出来，
# 再被审计写入 → 指数级膨胀，最终 prompt 1,251,340 tokens / 进程 OOM。
# 审计只用于追溯"谁在何时改了什么"，不需要完整大结果；超限一律存摘要。
_AUDIT_PAYLOAD_MAX_CHARS = 8_000


def _clamp_audit_payload(data: dict | None) -> dict:
    """把审计载荷截断到上限，保留可读预览与原始大小。"""
    if not data:
        return {}
    import json

    try:
        text = json.dumps(data, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - 不可序列化时退化为类型摘要
        return {"_unserializable": True, "type": type(data).__name__}
    if len(text) <= _AUDIT_PAYLOAD_MAX_CHARS:
        return data
    return {
        "_truncated": True,
        "_original_chars": len(text),
        "_preview": text[:_AUDIT_PAYLOAD_MAX_CHARS],
    }


class AuditLogService:
    def __init__(self, session=None):
        self.session = session or db.session

    def overview(
        self,
        *,
        action: str = "",
        resource_type: str = "",
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> dict:
        """审计日志观测概览：总量/操作分布/资源分布/按日趋势（SQL 级聚合）。"""
        from datetime import UTC, datetime

        from sqlalchemy import func

        def apply_window(query):
            if start_time:
                try:
                    query = query.filter(
                        AuditLog.created_at
                        >= datetime.fromtimestamp(int(start_time), tz=UTC).replace(tzinfo=None)
                    )
                except (ValueError, TypeError):
                    pass
            if end_time:
                try:
                    query = query.filter(
                        AuditLog.created_at
                        <= datetime.fromtimestamp(int(end_time), tz=UTC).replace(tzinfo=None)
                    )
                except (ValueError, TypeError):
                    pass
            return query

        def base_query(extra_filters=True):
            query = self.session.query(AuditLog)
            if extra_filters:
                if action:
                    query = query.filter(AuditLog.action == action)
                if resource_type:
                    query = query.filter(AuditLog.resource_type == resource_type)
            return apply_window(query)

        total = base_query().count()

        action_rows = (
            base_query()
            .with_entities(AuditLog.action, func.count().label("count"))
            .group_by(AuditLog.action)
            .order_by(func.count().desc())
            .limit(15)
            .all()
        )
        resource_rows = (
            base_query()
            .with_entities(AuditLog.resource_type, func.count().label("count"))
            .group_by(AuditLog.resource_type)
            .order_by(func.count().desc())
            .limit(15)
            .all()
        )
        ts_col = func.date_trunc("day", AuditLog.created_at)
        trend_rows = (
            base_query(extra_filters=False)
            .with_entities(ts_col.label("ts"), func.count().label("count"))
            .group_by(ts_col)
            .order_by(ts_col)
            .all()
        )
        admin_rows = (
            base_query(extra_filters=False)
            .with_entities(
                AuditLog.admin_user_id,
                func.count().label("count"),
            )
            .filter(AuditLog.admin_user_id.isnot(None))
            .group_by(AuditLog.admin_user_id)
            .order_by(func.count().desc())
            .limit(10)
            .all()
        )

        tool_label_map = self._build_tool_label_map(
            [str(row.action or "") for row in action_rows]
        )

        admin_ids = [row.admin_user_id for row in admin_rows]
        admin_name_map = {}
        if admin_ids:
            from internal.model.admin import AdminUser

            name_rows = (
                self.session.query(AdminUser.id, AdminUser.username, AdminUser.name)
                .filter(AdminUser.id.in_(admin_ids))
                .all()
            )
            admin_name_map = {str(row[0]): (row[1] or row[2] or "") for row in name_rows}

        return {
            "total": total,
            "by_action": [
                {
                    "name": row.action or "unknown",
                    "count": int(row.count or 0),
                    # 标签由后端唯一权威生成：前端不再维护 action 枚举映射，
                    # 新增 action 只改 audit_labels.py 一处（2026-11-29）。
                    "label": action_label(
                        row.action,
                        tool_label_map.get(str(row.action or ""), ""),
                    ),
                }
                for row in action_rows
            ],
            "by_resource_type": [
                {
                    "name": row.resource_type or "unknown",
                    "count": int(row.count or 0),
                    "label": resource_label(row.resource_type),
                }
                for row in resource_rows
            ],
            "trend": [
                {
                    "timestamp": int(row.ts.replace(tzinfo=UTC).timestamp())
                    if row.ts and row.ts.tzinfo is None
                    else (int(row.ts.timestamp()) if row.ts else 0),
                    "count": int(row.count or 0),
                }
                for row in trend_rows
            ],
            "top_admins": [
                {
                    "name": admin_name_map.get(str(row.admin_user_id), str(row.admin_user_id)),
                    "count": int(row.count or 0),
                }
                for row in admin_rows
            ],
        }

    def record(
        self,
        *,
        admin_user_id,
        action: str,
        resource_type: str,
        resource_id: str = "",
        ip: str = "",
        user_agent: str = "",
        before_data: dict | None = None,
        after_data: dict | None = None,
        actor_type: str = "human",
        agent_id=None,
        commit: bool = True,
    ) -> AuditLog:
        audit_log = AuditLog(
            admin_user_id=admin_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            ip=ip,
            user_agent=user_agent,
            before_data=_clamp_audit_payload(before_data),
            after_data=_clamp_audit_payload(after_data),
            actor_type=actor_type,
            agent_id=agent_id,
        )
        self.session.add(audit_log)
        if commit:
            self.session.commit()
        return audit_log

    def record_for_write(
        self,
        *,
        admin_user_id,
        action: str,
        resource_type: str,
        resource_id: str = "",
        ip: str = "",
        user_agent: str = "",
        before_data: dict | None = None,
        after_data: dict | None = None,
        actor_type: str = "human",
        agent_id=None,
    ) -> AuditLog | None:
        if not admin_user_id:
            return None
        return self.record(
            admin_user_id=admin_user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            ip=ip,
            user_agent=user_agent,
            before_data=before_data,
            after_data=after_data,
            actor_type=actor_type,
            agent_id=agent_id,
            commit=False,
        )

    def record_for_tool_invocation(
        self,
        *,
        account_id,
        action: str,
        resource_type: str,
        resource_id: str = "",
        before_data: dict | None = None,
        after_data: dict | None = None,
        commit: bool = True,
    ) -> AuditLog:
        audit_log = AuditLog(
            account_id=account_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            before_data=before_data or {},
            after_data=after_data or {},
        )
        self.session.add(audit_log)
        if commit:
            self.session.commit()
        return audit_log

    def list_audit_logs(
        self,
        *,
        action: str = "",
        resource_type: str = "",
        admin_user_id: str = "",
        account_id: str = "",
        start_time: int | None = None,
        end_time: int | None = None,
        current_page: int = 1,
        page_size: int = 20,
    ) -> dict[str, object]:
        from datetime import datetime, timezone

        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 50), 1)
        query = self.session.query(AuditLog)
        if action:
            query = query.filter(AuditLog.action == action)
        if resource_type:
            query = query.filter(AuditLog.resource_type == resource_type)
        if admin_user_id:
            query = query.filter(AuditLog.admin_user_id == admin_user_id)
        if account_id:
            query = query.filter(AuditLog.account_id == account_id)
        if start_time:
            try:
                query = query.filter(AuditLog.created_at >= datetime.fromtimestamp(int(start_time), tz=timezone.utc).replace(tzinfo=None))
            except (ValueError, TypeError):
                pass
        if end_time:
            try:
                query = query.filter(AuditLog.created_at <= datetime.fromtimestamp(int(end_time), tz=timezone.utc).replace(tzinfo=None))
            except (ValueError, TypeError):
                pass
        total = query.count()
        audit_logs = query.order_by(AuditLog.created_at.desc()).offset((current_page - 1) * page_size).limit(page_size).all()

        # 批量查询关联的管理员和账号名称，避免依赖 relationship 加载，同时防止 N+1 查询
        admin_user_ids = {log.admin_user_id for log in audit_logs if log.admin_user_id}
        account_ids = {log.account_id for log in audit_logs if log.account_id}
        admin_user_map: dict = {}
        account_map: dict = {}
        if admin_user_ids:
            from internal.model.admin import AdminUser
            rows = self.session.query(AdminUser.id, AdminUser.username, AdminUser.name).filter(AdminUser.id.in_(admin_user_ids)).all()
            admin_user_map = {row[0]: (row[1] or row[2] or "") for row in rows}
        if account_ids:
            from internal.model.account import Account
            rows = self.session.query(Account.id, Account.name, Account.email).filter(Account.id.in_(account_ids)).all()
            account_map = {row[0]: (row[1] or row[2] or "") for row in rows}

        # 快照缺失名称时（如 disable/enable/set_status 类状态变更），批量回源表补全
        resource_name_map = self._build_resource_name_map(audit_logs)
        # actor_type=agent 的记录需要展示"哪个 Agent 干的"（agent_id 是 UUID，
        # 直接展示对管理员没有意义）
        agent_name_map = self._build_agent_name_map(audit_logs)
        tool_label_map = self._build_tool_label_map(
            [str(log.action or "") for log in audit_logs]
        )
        # tool_invocation 的 resource_id 形如 run:call:memory_add，末段是工具名；
        # 批量解析中文展示名，避免列表里出现 memory_add 这类裸标识符。
        tool_names = {
            str(log.resource_id or "").rsplit(":", 1)[-1]
            for log in audit_logs
            if str(log.action or "") == "tool_invocation"
            and str(log.resource_type or "") == "tool"
            and log.resource_id
        }
        tool_display_map = self._build_tool_display_map(tool_names)

        return {
            "list": [
                self._serialize_audit_log(
                    audit_log,
                    admin_user_map,
                    account_map,
                    resource_name_map,
                    agent_name_map,
                    tool_label_map,
                    tool_display_map,
                )
                for audit_log in audit_logs
            ],
            "paginator": {
                "total_record": total,
                "total_page": math.ceil(total / page_size) if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def _build_agent_name_map(self, audit_logs: list) -> dict[str, str]:
        """批量解析 agent_id → Agent 名称。

        与 `_build_resource_name_map` 同模式：按需回源、一次 IN 查询、失败静默
        降级为空 map（审计列表不应因关联表缺失/异常而整体 500）。
        """
        agent_ids = {
            str(log.agent_id) for log in audit_logs if getattr(log, "agent_id", None)
        }
        if not agent_ids:
            return {}
        try:
            from internal.model.admin_agent import AdminAgent

            rows = (
                self.session.query(AdminAgent.id, AdminAgent.name)
                .filter(AdminAgent.id.in_(list(agent_ids)))
                .all()
            )
        except Exception:
            return {}
        return {str(row[0]): (row[1] or "") for row in rows}

    def _build_tool_label_map(self, actions: list[str]) -> dict[str, str]:
        """批量解析 tool_invocation.<tool> → 工具展示名（一次 IN 查询）。

        返回 {完整 action: 工具中文名}；查不到/无工具动作时返回空 map，
        由 audit_labels 的常见工具兜底表接住，绝不裸奔英文。
        """
        tool_names = {
            action.split(".", 1)[1]
            for action in actions
            if str(action or "").startswith("tool_invocation.") and "." in str(action)
        }
        if not tool_names:
            return {}
        try:
            from internal.model.builtin_tool import BuiltinTool

            rows = (
                self.session.query(BuiltinTool.name, BuiltinTool.label)
                .filter(BuiltinTool.name.in_(list(tool_names)))
                .all()
            )
        except Exception:
            logger.debug("审计工具名解析失败（忽略）", exc_info=True)
            return {}
        by_name = {str(row[0]): str(row[1] or "").strip() for row in rows}
        return {
            action: by_name.get(action.split(".", 1)[1], "")
            for action in actions
            if str(action or "").startswith("tool_invocation.") and "." in str(action)
        }

    def _build_tool_display_map(self, tool_names: set[str]) -> dict[str, str]:
        """工具名 → 中文展示名（builtin_tool.label，缺失走常见工具兜底表）。"""
        if not tool_names:
            return {}
        rows = []
        try:
            from internal.model.builtin_tool import BuiltinTool

            rows = (
                self.session.query(BuiltinTool.name, BuiltinTool.label)
                .filter(BuiltinTool.name.in_(list(tool_names)))
                .all()
            )
        except Exception:
            logger.debug("审计工具展示名解析失败（忽略）", exc_info=True)
        by_name = {str(row[0]): str(row[1] or "").strip() for row in rows}
        return {
            name: (by_name.get(name) or TOOL_NAME_LABELS.get(name) or name)
            for name in tool_names
        }

    def _build_resource_name_map(self, audit_logs: list) -> dict[tuple[str, str], str]:
        """批量回源查询资源名称，补齐快照中缺失名称的审计记录。

        返回 {(resource_type, resource_id): name}，按 resource_type 分组后
        只对需要补全的记录各发一次 IN 查询，避免 N+1。
        """
        pending: dict[str, set[str]] = {}
        for log in audit_logs:
            if not log.resource_id or not log.resource_type:
                continue
            if AuditLogService._extract_resource_name(log.before_data, log.after_data):
                continue
            lookup = _RESOURCE_NAME_LOOKUPS.get(log.resource_type)
            if not lookup:
                continue
            pending.setdefault(log.resource_type, set()).add(str(log.resource_id))

        name_map: dict[tuple[str, str], str] = {}
        for resource_type, resource_ids in pending.items():
            module_path, class_name, match_column, name_columns = _RESOURCE_NAME_LOOKUPS[resource_type]
            try:
                model = getattr(import_module(module_path), class_name)
            except (ImportError, AttributeError):
                continue

            column = getattr(model, match_column, None)
            if column is None:
                continue

            if match_column == "id":
                keys = [uuid_lib.UUID(rid) for rid in resource_ids if _looks_like_uuid(rid)]
            else:
                keys = [rid for rid in resource_ids if rid]
            if not keys:
                continue

            value_columns = [getattr(model, name, None) for name in name_columns]
            value_columns = [col for col in value_columns if col is not None]
            if not value_columns:
                continue

            try:
                rows = self.session.query(column, *value_columns).filter(column.in_(keys)).all()
            except Exception:
                continue

            for row in rows:
                key = str(row[0])
                name = ""
                for value in row[1:]:
                    if isinstance(value, str) and value.strip():
                        name = value.strip()
                        break
                    if isinstance(value, int) and not isinstance(value, bool):
                        name = str(value)
                        break
                if name:
                    name_map[(resource_type, key)] = name
        return name_map

    @staticmethod
    def _extract_resource_name(
        before_data: dict | None,
        after_data: dict | None,
    ) -> str:
        """从变更前/后快照中提取可读的资源名称。

        审计写入时各资源会把自身名称字段放进 before_data/after_data
        （如 customer_user 的 name、plan 的 name、tool 的 tool_name），
        但字段名并不统一。这里按优先级扫描常见名称字段，
        让列表/详情能展示“删除了哪个用户/套餐”，而不是只显示 UUID。

        优先取 after_data（记录变更后的最终状态），为空时回退 before_data
        （删除类操作的名称只存在于变更前快照）。
        """
        name_keys = (
            "resource_name",
            "name",
            "username",
            "display_name",
            "title",
            "tool_name",
            "code",
            "order_no",
            "user_name",
            "email",
            "key",
        )
        sources = []
        if isinstance(after_data, dict):
            sources.append(after_data)
        if isinstance(before_data, dict):
            sources.append(before_data)

        for source in sources:
            for key in name_keys:
                value = source.get(key)
                if isinstance(value, str):
                    normalized = value.strip()
                    if normalized:
                        return normalized
                elif isinstance(value, int) and not isinstance(value, bool):
                    return str(value)
        return ""

    @staticmethod
    def _serialize_audit_log(
        audit_log: AuditLog,
        admin_user_map: dict | None = None,
        account_map: dict | None = None,
        resource_name_map: dict | None = None,
        agent_name_map: dict | None = None,
        tool_label_map: dict | None = None,
        tool_display_map: dict | None = None,
    ) -> dict[str, object]:
        admin_user_map = admin_user_map or {}
        account_map = account_map or {}
        resource_name_map = resource_name_map or {}
        agent_name_map = agent_name_map or {}
        tool_label_map = tool_label_map or {}
        tool_display_map = tool_display_map or {}
        admin_user_name = admin_user_map.get(audit_log.admin_user_id, "") if audit_log.admin_user_id else ""
        account_name = account_map.get(audit_log.account_id, "") if audit_log.account_id else ""
        # 优先用快照里的名称；快照没有时用回源补全的名称
        resource_name = AuditLogService._extract_resource_name(
            audit_log.before_data, audit_log.after_data
        )
        if not resource_name and audit_log.resource_id and audit_log.resource_type:
            resource_name = resource_name_map.get(
                (str(audit_log.resource_type), str(audit_log.resource_id)), ""
            )
        # actor_type / agent_id：历史对象（或测试替身）可能缺列，兜底 human / None
        # 而非抛错——审计序列化不应因列缺失让列表整体 500。
        actor_type = getattr(audit_log, "actor_type", "human") or "human"
        agent_id = getattr(audit_log, "agent_id", None)
        action_text = action_label(
            audit_log.action, tool_label_map.get(str(audit_log.action or ""), "")
        )
        if (
            str(audit_log.action or "") == "tool_invocation"
            and str(audit_log.resource_type or "") == "tool"
        ):
            tool_name = str(audit_log.resource_id or "").rsplit(":", 1)[-1]
            if tool_name:
                display = tool_display_map.get(tool_name) or tool_name
                action_text = f"工具调用 · {display}"
                # 快照里可能已填了英文工具名（tool_name=memory_add），
                # 工具调用一律用中文展示名覆盖，避免列表残留裸标识符。
                resource_name = display
        return {
            "id": str(audit_log.id),
            "admin_user_id": str(audit_log.admin_user_id) if audit_log.admin_user_id else None,
            "admin_user_name": admin_user_name,
            "account_id": str(audit_log.account_id) if audit_log.account_id else None,
            "account_name": account_name,
            "action": audit_log.action,
            # 语义标签（后端唯一权威）：前端直接展示，避免各页各写一套映射
            "action_label": action_text,
            "resource_type": audit_log.resource_type,
            "resource_label": resource_label(audit_log.resource_type),
            "resource_id": audit_log.resource_id,
            "resource_name": resource_name,
            "actor_type": actor_type,
            "agent_id": str(agent_id) if agent_id else None,
            "agent_name": agent_name_map.get(str(agent_id), "") if agent_id else "",
            "ip": audit_log.ip,
            "user_agent": audit_log.user_agent,
            # 读取层同样截断：历史脏数据（单条 25MB）若原样返回，列表一次
            # 拉 20 条可达数百 MB（实测 OOM）。截断后返回摘要预览。
            "before_data": _clamp_audit_payload(audit_log.before_data),
            "after_data": _clamp_audit_payload(audit_log.after_data),
            "created_at": naive_utc_epoch(audit_log.created_at),
        }