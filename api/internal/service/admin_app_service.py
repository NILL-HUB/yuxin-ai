import logging
import math
from uuid import UUID

from internal.entity.agent_entity import normalize_agent_metadata
from internal.exception import FailException, NotFoundException
from internal.extension.database_extension import db
from internal.lib.helper import datetime_to_timestamp, escape_like_pattern
from internal.model.account import Account
from internal.model.admin import AdminUser, AuditLog
from internal.model.agent_creation_proposal import AgentCreationProposal
from internal.model.app import App
from internal.lib.asset_url_resolver import refresh_asset_url

logger = logging.getLogger(__name__)

# 系统内置应用保护提示：解除路径是 API + 超管 + 必填原因 + 审计，
# 刻意不做成界面按钮，避免「一键解除」降低误操作门槛。
_SYSTEM_APP_GUARD_MESSAGE = (
    "系统内置应用，禁止修改或删除；如确需调整，请由超级管理员调用 "
    "PUT /admin/apps/<id>/system-protection 解除保护（需填写原因，操作会写入审计日志）"
)


class AdminAppService:
    def __init__(self, session=None):
        self.session = session or db.session

    @staticmethod
    def _ensure_not_system(app: App, *, action: str = "修改") -> None:
        if getattr(app, "is_system", False):
            raise FailException(f"系统内置应用禁止{action}：{app.name}")

    def list_apps(self, *, search: str = "", status: str = "all", current_page: int = 1, page_size: int = 20) -> dict[str, object]:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = self.session.query(App)
        if search:
            query = query.filter(App.name.ilike(f"%{escape_like_pattern(search)}%"))
        if status and status != "all":
            query = query.filter(App.status == status)
        total = query.count()
        apps = query.order_by(App.created_at.desc()).offset((current_page - 1) * page_size).limit(page_size).all()
        creator_maps = self._build_creator_maps(apps)
        return {
            "list": [self._serialize_app(app, creator_maps) for app in apps],
            "paginator": {
                "total_record": total,
                "total_page": math.ceil(total / page_size) if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def get_app(self, app_id: UUID) -> dict[str, object]:
        app = self.session.query(App).filter(App.id == app_id).one_or_none()
        if app is None:
            raise NotFoundException("应用不存在")
        return self._serialize_app(app, self._build_creator_maps([app]))

    def update_app(
        self,
        app_id: UUID,
        *,
        status: str | None = None,
        is_public: bool | None = None,
        agent_metadata: dict | None = None,
    ) -> dict[str, object]:
        app = self.session.query(App).filter(App.id == app_id).one_or_none()
        if app is None:
            raise NotFoundException("应用不存在")
        self._ensure_not_system(app, action="修改")
        if status is not None:
            normalized = str(status).strip()
            # 发布必须走专用接口：直接改 status 不会创建 AppConfig/app_config_id，
            # 会产出「状态已发布但无运行时配置」的应用（历史缺陷：可被分享到广场）。
            if normalized == "published" and str(app.status or "") != "published":
                raise FailException(
                    "应用发布必须走发布接口（POST /admin/apps/<id>/publish），不能直接修改状态"
                )
            app.status = status
        if is_public is not None:
            app.is_public = is_public
        if agent_metadata is not None:
            app.agent_metadata = normalize_agent_metadata(agent_metadata)
        self.session.commit()
        return self._serialize_app(app, self._build_creator_maps([app]))

    def offline_app(self, app_id: UUID) -> None:
        app = self.session.query(App).filter(App.id == app_id).one_or_none()
        if app is None:
            raise NotFoundException("应用不存在")
        self._ensure_not_system(app, action="下架")
        app.status = "offline"
        app.is_public = False
        self.session.commit()

    def batch_offline_apps(self, app_ids: list[UUID]) -> dict[str, object]:
        """批量下架应用，返回成功/失败统计"""
        succeeded: list[str] = []
        failed: list[dict[str, str]] = []
        for app_id in app_ids:
            try:
                app = self.session.query(App).filter(App.id == app_id).one_or_none()
                if app is None:
                    failed.append({"id": str(app_id), "reason": "应用不存在"})
                    continue
                if getattr(app, "is_system", False):
                    failed.append({"id": str(app_id), "reason": "系统内置应用，禁止下架"})
                    continue
                app.status = "offline"
                app.is_public = False
                succeeded.append(str(app_id))
            except Exception as e:
                logger.warning("批量下架应用失败: app_id=%s, error=%s", app_id, e)
                failed.append({"id": str(app_id), "reason": str(e)})
        self.session.commit()
        return {"succeeded": succeeded, "failed": failed}

    def batch_delete_apps(self, app_ids: list[UUID], *, retention_days: int | None = None, deleted_by=None) -> dict[str, object]:
        """批量删除应用（逐个进入回收站），返回成功/失败统计"""
        from internal.service.recycle_bin_service import RecycleBinService
        succeeded: list[str] = []
        failed: list[dict[str, str]] = []
        for app_id in app_ids:
            try:
                app = self.session.query(App).filter(App.id == app_id).one_or_none()
                if app is None:
                    failed.append({"id": str(app_id), "reason": "应用不存在"})
                    continue
                if getattr(app, "is_system", False):
                    failed.append({"id": str(app_id), "reason": "系统内置应用，禁止删除"})
                    continue
                deleted = RecycleBinService().delete_resource(
                    resource_type="app",
                    resource_id=app.id,
                    resource_key=str(app.id),
                    resource_name=app.name,
                    deleted_by=deleted_by,
                    retention_days=retention_days,
                )
                if not deleted:
                    failed.append({"id": str(app_id), "reason": "应用不存在"})
                    continue
                succeeded.append(str(app_id))
            except Exception as e:
                logger.warning("批量删除应用失败: app_id=%s, error=%s", app_id, e)
                failed.append({"id": str(app_id), "reason": str(e)})
        return {"succeeded": succeeded, "failed": failed}

    def set_system_protection(
        self,
        app_id: UUID,
        enabled: bool,
        *,
        admin_user_id,
        reason: str,
    ) -> dict[str, object]:
        """解除/恢复系统内置保护（唯一的绕行口，必须写审计）。

        设计取舍：这个入口**不做成界面按钮**——解除保护本身是高风险动作，
        要求「超级管理员 + API 调用 + 必填原因」三重门槛，并落审计日志，
        保证真要做的时候是深思熟虑的操作而不是顺手一点。
        """
        normalized_reason = str(reason or "").strip()
        if not normalized_reason:
            raise FailException("解除/恢复系统保护必须填写原因（将写入审计日志）")
        app = self.session.query(App).filter(App.id == app_id).one_or_none()
        if app is None:
            raise NotFoundException("应用不存在")
        before = bool(getattr(app, "is_system", False))
        after = bool(enabled)
        if before == after:
            return self._serialize_app(app, self._build_creator_maps([app]))

        app.is_system = after
        self.session.add(AuditLog(
            admin_user_id=admin_user_id,
            action="app.system_protection.disable" if not after else "app.system_protection.enable",
            resource_type="app",
            resource_id=str(app.id),
            before_data={"is_system": before},
            after_data={"is_system": after, "reason": normalized_reason, "app_name": app.name},
        ))
        self.session.commit()
        logger.info(
            "系统内置保护变更 app=%s(%s) %s->%s by=%s reason=%s",
            app.id, app.name, before, after, admin_user_id, normalized_reason,
        )
        return self._serialize_app(app, self._build_creator_maps([app]))

    def _build_creator_maps(self, apps: list[App]) -> dict:
        """批量解析创建者展示信息，避免列表逐行查库（N+1）。

        返回 {admin_names, account_names, approvers}：
        - admin_names: 管理员 id → 名字
        - account_names: 用户账号 id → 展示名
        - approvers: app_id → 提案审批人 id（指挥官/平台提案由谁批准）
        """
        app_ids = [app.id for app in apps if getattr(app, "id", None)]
        admin_ids = {app.created_by_admin for app in apps if getattr(app, "created_by_admin", None)}
        account_ids = {app.account_id for app in apps if getattr(app, "account_id", None)}

        admin_names: dict[str, str] = {}
        if admin_ids:
            rows = (
                self.session.query(AdminUser.id, AdminUser.name)
                .filter(AdminUser.id.in_(admin_ids))
                .all()
            )
            admin_names = {str(row[0]): (row[1] or "") for row in rows}

        account_names: dict[str, str] = {}
        if account_ids:
            rows = (
                self.session.query(Account.id, Account.name, Account.username)
                .filter(Account.id.in_(account_ids))
                .all()
            )
            account_names = {
                str(row[0]): (row[1] or row[2] or "") for row in rows
            }

        approvers: dict[str, object] = {}
        if app_ids:
            rows = (
                self.session.query(
                    AgentCreationProposal.created_app_id,
                    AgentCreationProposal.reviewed_by,
                )
                .filter(
                    AgentCreationProposal.created_app_id.in_(app_ids),
                    AgentCreationProposal.reviewed_by.isnot(None),
                )
                .all()
            )
            approvers = {str(row[0]): row[1] for row in rows}

        return {
            "admin_names": admin_names,
            "account_names": account_names,
            "approvers": approvers,
        }

    def _resolve_creator(self, app: App, maps: dict | None = None) -> tuple[str, str]:
        """解析 (创建者展示名, 来源类型)。

        规则（2026-10-28 产品口径）：
        - 指挥官/平台提案创建的 Agent → 显示审批通过的管理员名字（approver）；
        - 管理员手动创建 → 显示管理员名字（admin）；
        - 用户创建/复制的应用 → 显示用户名字（user）；
        - 无任何创建者信息（系统/脚本自动创建）→ 「系统自动创建」。
        """
        maps = maps or {}
        admin_names = maps.get("admin_names") or {}
        account_names = maps.get("account_names") or {}
        approvers = maps.get("approvers") or {}

        approver_id = approvers.get(str(getattr(app, "id", "") or ""))
        if approver_id:
            return admin_names.get(str(approver_id)) or "未知审批人", "approver"
        if getattr(app, "created_by_admin", None):
            return (
                admin_names.get(str(app.created_by_admin)) or "未知管理员",
                "admin",
            )
        if getattr(app, "account_id", None):
            return account_names.get(str(app.account_id)) or "未知用户", "user"
        return "系统自动创建", "system"

    def _serialize_app(self, app: App, maps: dict | None = None) -> dict[str, object]:
        creator_name, creator_type = self._resolve_creator(app, maps)
        return {
            "id": str(app.id),
            "name": app.name,
            "icon": refresh_asset_url(app.icon),
            "description": app.description,
            "status": app.status,
            "app_type": app.app_type,
            "is_public": app.is_public,
            "is_system": bool(getattr(app, "is_system", False)),
            "agent_metadata": app.normalized_agent_metadata,
            "debug_conversation_id": str(app.debug_conversation_id) if app.debug_conversation_id else None,
            "creator_name": creator_name,
            "creator_type": creator_type,
            "created_at": datetime_to_timestamp(app.created_at),
            "updated_at": datetime_to_timestamp(app.updated_at),
        }
