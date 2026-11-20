"""系统资源回收站服务。

所有 admin 可管理的系统资源删除时先进入回收站：
- 删除 = 写入 recycle_bin（完整快照 + 留存期） + 物理删除原表记录
- 恢复 = 按快照重建原表记录（固定原主键，同名自动加后缀由调用方处理）
- 到期销毁 = celery 定时任务扫描 expire_at 到期记录，标记 expired
- 回收站不可手动清空；admin 回收站仅管理员可查看/恢复，
  用户回收站（含 agent 代删）仅归属账号可查看/恢复

删除来源（deleted_by_type）：
- ``admin``：管理员删除（前端选择留存天数，默认 7 天）
- ``user``：用户侧删除（前端选择留存天数，默认 7 天，用户端回收站可见/恢复）
- ``agent``：agent 代理删除（默认留存 30 天，到期自动销毁，期间用户可随时恢复）

留存期策略：**人工手动删除（admin/user）默认 7 天；agent 代理删除默认 30 天**。
"""
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from injector import inject
from sqlalchemy import func
from sqlalchemy.orm import defer

from internal.exception import FailException, ForbiddenException, NotFoundException, ValidateErrorException
from internal.model import Account, AdminUser, AuditLog, KnowledgeDocument, RecycleBin
from internal.service.recycle_bin_handlers import (
    physical_delete_resource,
    purge_resource,
    restore_resource,
    snapshot_resource,
)
from internal.extension.database_extension import db

logger = logging.getLogger(__name__)

# agent 代理删除的固定留存天数（用户侧与 admin 侧 agent 删的内容一律 30 天）
AGENT_RETENTION_DAYS = 30


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# 到期销毁的「可延后」错误特征：本机/设备侧未授权或离线时，物理销毁不可能成功，
# 保持 pending 等设备上线即可，不应每轮 sweep 都打 ERROR 栈（日志噪音掩盖真错误）。
_DEFERRED_PURGE_HINTS = (
    "unauthorized",
    "offline",
    "not connected",
    "device_unavailable",
    "device offline",
)


def _is_deferred_purge_error(error: Exception) -> bool:
    """是否为「等设备上线再重试」类错误（不视为永久失败）。"""
    text = str(error or "").lower()
    return any(hint in text for hint in _DEFERRED_PURGE_HINTS)


@dataclass
class RecycleDeleteResult:
    """一次删除的完整结果。

    ``bool(result)`` 只表示“删除动作成功”（资源存在且已物理删除），与是否真正
    进入回收站无关——单条超过账号回收站上限时资源会被直接物理删除，
    ``entered=False, oversize_purged=True``，调用方据此提示用户“不可恢复”。
    既有的 ``if not deleted:`` 调用方无需改动。
    """

    ok: bool
    entered: bool = False
    size_bytes: int = 0
    oversize_purged: bool = False
    purged_item_ids: list[int] = field(default_factory=list)
    auto_purged_bytes: int = 0

    def __bool__(self) -> bool:
        return bool(self.ok)


@inject
@dataclass
class RecycleBinService:
    """系统资源回收站服务。"""

    RESOURCE_TYPES = (
        "knowledge_base",
        "system_prompt",
        "app",
        "workflow",
        "skill",
        "mcp",
        "api_tool",
        "knowledge_document",
        "upload_file",
        "os_file",
        "schedule_task",
        "external_data_source",
        "conversation",
        "memory",
        "account",
    )
    # 用户端回收站可见类型：用户端（C 端）可删除/产生以下类型的条目——
    # 知识库/文档（用户删除）、本机文件（agent 代删）、定时任务/外部数据源/
    # 会话/个人记忆（用户删除）；app/workflow/skill/mcp/api_tool/system_prompt 等仅
    # admin 端管理，普通用户 JWT 已被拦截，回收站中不会出现这些条目。
    USER_VISIBLE_RESOURCE_TYPES = (
        "knowledge_base",
        "knowledge_document",
        "os_file",
        "schedule_task",
        "external_data_source",
        "conversation",
        "memory",
        # 文件中心删除走 upload_file 资源类型；用户端删除/恢复需要可见，
        # 否则文件中心 DELETE 会被 admin-only 拦截（2026-10-21 修复）。
        "upload_file",
    )
    # admin 专属资源类型 = RESOURCE_TYPES − USER_VISIBLE_RESOURCE_TYPES。
    # 写成显式字面量而非生成器派生：**类体内的生成器无法访问类作用域的名字**
    # （NameError），这是 Python 作用域的硬限制。一致性由
    # test_recycle_bin_admin_agent.py::test_admin_only_types_match_derivation 守护。
    ADMIN_ONLY_RESOURCE_TYPES = (
        "system_prompt",
        "app",
        "workflow",
        "skill",
        "mcp",
        "api_tool",
        "account",
    )
    # 人工手动删除（user/admin）的默认留存天数
    DEFAULT_RETENTION_DAYS = 7
    AGENT_RETENTION_DAYS = AGENT_RETENTION_DAYS
    # admin Agent 代删与用户侧 agent 同口径（均 30 天）：两者都是 agent 代理删除。
    ADMIN_AGENT_RETENTION_DAYS = AGENT_RETENTION_DAYS
    RETENTION_CHOICES = (7, 30, 90, 180)
    # 单轮到期销毁最多处理的条目数：避免一次加载全部到期快照（大知识库快照可达
    # 数十 MB，全量加载会让定时任务内存尖刺）。剩余条目下一轮继续处理。
    PURGE_BATCH_LIMIT = 200
    # 单次删除为腾空间最多清理的旧条目数：防止一次删除请求做过多 IO；
    # 剩余超出部分留给下一次删除/每小时维护任务继续收敛（软上限，不阻塞本次删除）。
    MAX_AUTO_PURGE_PER_DELETE = 20
    # 每小时维护任务单轮最多巡检的账号数（按待销毁占用降序），避免全表扫描。
    CAP_ENFORCE_ACCOUNT_LIMIT = 50

    def delete_resource(
        self,
        *,
        resource_type: str,
        resource_id,
        resource_key: str = "",
        resource_name: str = "",
        deleted_by=None,
        deleted_by_type: str = "admin",
        retention_days: int | None = None,
        agent_id=None,
    ) -> RecycleDeleteResult:
        """把资源放入回收站并物理删除原记录。

        Args:
            deleted_by_type: 删除来源。
                - ``admin``：管理员删除（调用方负责在前端提示并选择留存天数，默认 7 天）
                - ``user``：用户侧删除（前端选择留存天数，默认 7 天，用户端回收站可见/恢复）
                - ``agent``：agent 代理删除（固定留存 30 天，用户端回收站可见/恢复）
            agent_id: agent 代理删除时的 agent 应用 ID（写入快照，便于审计/展示）
            retention_days: 留存天数；agent 来源时固定使用 30 天，忽略该参数。

        Returns:
            ``RecycleDeleteResult``：``bool(result)`` 表示删除动作是否成功；
            ``entered`` 表示是否真正进入回收站（单条超过账号上限时为 False，
            资源已被直接物理删除，不可恢复）。
        """
        if resource_type not in self.RESOURCE_TYPES:
            raise ValidateErrorException(f"不支持的资源类型: {resource_type}")
        deleted_by_type = (deleted_by_type or "admin").strip().lower()
        if deleted_by_type not in ("admin", "user", "agent", "admin_agent"):
            deleted_by_type = "admin"
        if (
            deleted_by_type in ("user", "agent")
            and resource_type not in self.USER_VISIBLE_RESOURCE_TYPES
        ):
            raise ValidateErrorException(
                f"资源类型 {resource_type} 仅支持管理员删除，不能进入用户回收站"
            )
        if deleted_by_type == "admin_agent":
            # admin Agent 代删：与用户侧 agent 同口径，默认 30 天；可由调用方在允许档位内指定
            retention_days = int(retention_days or self.ADMIN_AGENT_RETENTION_DAYS)
            if retention_days not in self.RETENTION_CHOICES:
                retention_days = self.ADMIN_AGENT_RETENTION_DAYS
        elif deleted_by_type == "agent":
            retention_days = self.AGENT_RETENTION_DAYS
        else:
            # 人工手动删除（user/admin）：默认 7 天
            retention_days = int(retention_days or self.DEFAULT_RETENTION_DAYS)
            if retention_days not in self.RETENTION_CHOICES:
                retention_days = self.DEFAULT_RETENTION_DAYS

        snapshot = snapshot_resource(resource_type, resource_id, resource_key)
        if snapshot is None:
            return RecycleDeleteResult(ok=False)
        if deleted_by_type in ("agent", "admin_agent") and agent_id is not None:
            snapshot["_agent_id"] = str(agent_id)

        # 留存期占用的云端字节（主文件 + 帧，按 key 去重，排除 desktop_local）。
        # os_file 是本机文件，不占云端配额，_snapshot_cloud_bytes 天然返回 0。
        size_bytes = self._snapshot_cloud_bytes(snapshot)
        purged_item_ids: list[int] = []
        auto_purged_bytes = 0

        # 账号级回收站上限：仅 user/agent 来源、有真实账号、且条目占云端字节时生效。
        cap = None
        if (
            size_bytes > 0
            and deleted_by_type in ("user", "agent")
            and deleted_by
        ):
            cap = self._resolve_account_recycle_cap(deleted_by)
        # 单条就超过上限：仍走“入站→立即彻底销毁”的同一条安全路径。
        # 不能只 physical_delete：底层对象与配额释放必须经 purge 完成，否则
        # 文件被永久删除但 used_bytes 仍占着（配额泄漏）。
        oversize_purged = cap is not None and size_bytes > cap
        if cap is not None and size_bytes > 0 and not oversize_purged:
            purged_item_ids, auto_purged_bytes = self._make_room_for_recycle(
                account_id=deleted_by,
                incoming_bytes=size_bytes,
                cap=cap,
            )

        now = _utcnow_naive()
        item = RecycleBin(
            resource_type=resource_type,
            resource_id=str(resource_id),
            resource_key=resource_key or str(resource_id),
            resource_name=resource_name,
            snapshot=snapshot,
            size_bytes=size_bytes,
            deleted_by=str(deleted_by) if deleted_by else None,
            deleted_by_type=deleted_by_type,
            deleted_at=now,
            retention_days=retention_days,
            expire_at=now + timedelta(days=retention_days),
            status="pending",
        )
        db.session.add(item)
        db.session.flush()
        physical_delete_resource(resource_type, resource_id, resource_key)
        db.session.commit()
        logger.info(
            "资源进入回收站 type=%s id=%s key=%s retention=%s天 size=%s "
            "auto_purged=%s/%s",
            resource_type, resource_id, resource_key, retention_days, size_bytes,
            len(purged_item_ids), auto_purged_bytes,
        )
        if oversize_purged:
            self._purge_oversize_recycle_item(
                item=item,
                account_id=deleted_by,
                cap=int(cap),
            )
            return RecycleDeleteResult(
                ok=True,
                entered=False,
                size_bytes=size_bytes,
                oversize_purged=True,
            )
        # B-7 单槽撤销：用户侧 agent 删除登记撤销（补偿=回收站恢复）。
        # admin_agent 条目用户端不可恢复（_check_user_owned 只认 user/agent），不登记。
        if deleted_by_type == "agent" and deleted_by:
            try:
                from internal.service.agent_undo_service import AgentUndoService

                AgentUndoService(db=db).register(
                    deleted_by,
                    action_type="recycle_delete",
                    target_type="recycle_bin",
                    target_id=str(item.id),
                    summary=f"删除了「{resource_name or resource_key or resource_type}」",
                    before_snapshot={
                        "recycle_item_id": item.id,
                        "resource_type": resource_type,
                    },
                    compensation={"kind": "restore_recycle_item"},
                )
            except Exception:
                logger.warning("删除撤销槽位登记失败（不影响删除）", exc_info=True)
        return RecycleDeleteResult(
            ok=True,
            entered=True,
            size_bytes=size_bytes,
            purged_item_ids=purged_item_ids,
            auto_purged_bytes=auto_purged_bytes,
        )

    def _resolve_account_recycle_cap(self, account_id) -> int | None:
        """解析账号回收站上限（字节）；关闭自动清理或读取失败返回 None。

        上限 = clamp(总配额 × account_cap_percent, min_bytes, max_bytes)。
        总配额走既有 StorageQuotaService（会员权益 + 扩展包），不另算一套。
        """
        from internal.service.global_control_config_service import GlobalControlConfigService

        cfg = GlobalControlConfigService.get_recycle_bin()
        if not cfg.get("auto_purge_enabled", True):
            return None

        try:
            from uuid import UUID

            account_uuid = (
                account_id if isinstance(account_id, UUID) else UUID(str(account_id))
            )
            from internal.service.storage_quota_service import StorageQuotaService

            total = int(StorageQuotaService(db=db).resolve_total_quota_bytes(account_uuid))
        except Exception:
            logger.warning("回收站上限：读取账号总配额失败，跳过上限", exc_info=True)
            return None

        percent = max(int(cfg.get("account_cap_percent") or 0), 0)
        max_bytes = max(int(cfg.get("account_cap_max_bytes") or 0), 0)
        min_bytes = max(int(cfg.get("account_cap_min_bytes") or 0), 0)
        cap = total * percent // 100
        if max_bytes > 0:
            cap = min(cap, max_bytes)
        if min_bytes > 0:
            cap = max(cap, min_bytes)
        return cap

    @staticmethod
    def _pending_recycle_bytes(account_id) -> int:
        """该账号回收站待销毁条目占用的云端字节；读取失败降级为 0。"""
        try:
            value = (
                db.session.query(func.coalesce(func.sum(RecycleBin.size_bytes), 0))
                .filter(
                    RecycleBin.deleted_by == str(account_id),
                    RecycleBin.deleted_by_type.in_(("user", "agent")),
                    RecycleBin.status == "pending",
                )
                .scalar()
            )
            return int(value or 0)
        except Exception:
            logger.warning("读取账号回收站占用失败（降级为 0）", exc_info=True)
            return 0

    def _purge_oversize_recycle_item(self, *, item: RecycleBin, account_id, cap: int) -> None:
        """单条超过回收站上限：入站后立即彻底销毁（底层对象 + 配额释放）。

        走 purge 而不是只 physical_delete：否则对象与 used_bytes 都还在（配额泄漏）。
        销毁失败时保留 pending（可恢复）并记 remark，由下一次删除/巡检重试；
        删除接口本身仍返回成功，避免“资源已删但请求报错”。
        """
        item_id = item.id
        resource_type = item.resource_type
        resource_id = str(item.resource_id)
        size_bytes = int(item.size_bytes or 0)
        snapshot = dict(item.snapshot or {})
        try:
            purge_resource(resource_type, snapshot)
            self._persist_status(
                item_id,
                status="expired",
                remark=(
                    "超过回收站上限，已直接彻底销毁"
                    f"（{_utcnow_naive().isoformat()}）"
                ),
            )
            self._write_recycle_audit(
                account_id=account_id,
                action="recycle_oversize_purge",
                resource_type=resource_type,
                resource_id=resource_id,
                detail={
                    "reason": "exceeds_recycle_cap",
                    "size_bytes": size_bytes,
                    "cap_bytes": int(cap),
                },
            )
            db.session.commit()
            logger.warning(
                "回收站单条超过账号上限，已直接彻底销毁 type=%s id=%s size=%s cap=%s",
                resource_type, resource_id, size_bytes, cap,
            )
        except Exception:
            logger.warning(
                "回收站单条超过上限，立即销毁失败（保留 pending 待重试）id=%s type=%s",
                item_id, resource_type, exc_info=True,
            )
            try:
                self._persist_status(
                    item_id,
                    remark="超过回收站上限，自动清理失败，待下次重试",
                )
                db.session.commit()
            except Exception:
                logger.exception("记录超限销毁失败状态失败 id=%s", item_id)

    def enforce_account_caps(self) -> dict:
        """巡检超限账号并按最旧优先清理（每小时维护任务调用）。

        删除请求里的腾空间最多清 20 条，极端情况下（一次涌入大量删除）可能仍
        高于软上限；本方法按占用降序挑账号，每账号单轮再清最多
        ``MAX_AUTO_PURGE_PER_DELETE`` 条，随小时级任务收敛。
        ``auto_purge_enabled=false`` 时 `_resolve_account_recycle_cap` 返回 None，
        全部跳过（只记账不自动删）。
        """
        rows = (
            db.session.query(
                RecycleBin.deleted_by,
                func.sum(RecycleBin.size_bytes).label("total"),
            )
            .filter(
                RecycleBin.status == "pending",
                RecycleBin.deleted_by_type.in_(("user", "agent")),
                RecycleBin.size_bytes > 0,
                RecycleBin.deleted_by.isnot(None),
            )
            .group_by(RecycleBin.deleted_by)
            .order_by(func.sum(RecycleBin.size_bytes).desc())
            .limit(self.CAP_ENFORCE_ACCOUNT_LIMIT)
            .all()
        )
        accounts = 0
        purged_total = 0
        freed_total = 0
        for account_id, total in rows:
            cap = self._resolve_account_recycle_cap(account_id)
            if cap is None or int(total or 0) <= cap:
                continue
            purged_ids, freed = self._make_room_for_recycle(
                account_id=account_id,
                incoming_bytes=0,
                cap=cap,
            )
            if purged_ids:
                accounts += 1
                purged_total += len(purged_ids)
                freed_total += freed
                self._notify_recycle_auto_purged(
                    account_id=account_id,
                    purged_count=len(purged_ids),
                    freed_bytes=freed,
                    cap_bytes=cap,
                )
        if purged_total:
            logger.info(
                "回收站上限巡检完成 accounts=%s purged=%s freed=%s",
                accounts, purged_total, freed_total,
            )
        return {
            "accounts": accounts,
            "purged": purged_total,
            "freed_bytes": freed_total,
        }

    @staticmethod
    def _notify_recycle_auto_purged(
        *, account_id, purged_count: int, freed_bytes: int, cap_bytes: int
    ) -> None:
        """巡检自动清理后写一条主动动态（每小时任务内执行，best-effort）。"""
        try:
            from internal.extension.redis_extension import redis_client
            from internal.service.proactive_event_service import ProactiveEventService

            ProactiveEventService(db=db, redis_client=redis_client).run_source(
                "recycle_purged",
                account_id,
                purged_count=purged_count,
                freed_bytes=freed_bytes,
                cap_bytes=int(cap_bytes),
            )
        except Exception:
            logger.warning("回收站自动清理通知失败（不影响清理）", exc_info=True)

    def _make_room_for_recycle(
        self, *, account_id, incoming_bytes: int, cap: int
    ) -> tuple[list[int], int]:
        """按最旧优先彻底销毁旧条目，为新条目腾出回收站空间。

        软上限：单次最多清理 ``MAX_AUTO_PURGE_PER_DELETE`` 条；清理失败（如桌面
        离线导致本机文件删不掉）只记 warning 并停止，不阻塞本次删除。剩余超出
        部分由后续删除或每小时维护任务 ``enforce_account_caps`` 继续收敛
        （账号总配额仍是最终硬约束）。
        """
        pending = self._pending_recycle_bytes(account_id)
        purged_ids: list[int] = []
        freed_bytes = 0
        for _ in range(self.MAX_AUTO_PURGE_PER_DELETE):
            if pending + incoming_bytes <= cap:
                break
            item = (
                db.session.query(RecycleBin)
                .filter(
                    RecycleBin.deleted_by == str(account_id),
                    RecycleBin.deleted_by_type.in_(("user", "agent")),
                    RecycleBin.status == "pending",
                    # 只清理真正占云端字节的条目：会话/记忆/本机文件 size_bytes=0，
                    # 清掉它们不释放任何容量，反而会误删用户可恢复的内容。
                    RecycleBin.size_bytes > 0,
                )
                .order_by(RecycleBin.expire_at.asc(), RecycleBin.id.asc())
                .first()
            )
            if item is None:
                break
            item_id = item.id
            resource_type = item.resource_type
            resource_id = str(item.resource_id)
            item_bytes = int(item.size_bytes or 0)
            snapshot = dict(item.snapshot or {})
            try:
                purge_resource(resource_type, snapshot)
                self._persist_status(
                    item_id,
                    status="expired",
                    remark=(
                        "回收站容量上限，已自动彻底销毁"
                        f"（{_utcnow_naive().isoformat()}）"
                    ),
                )
                self._write_recycle_audit(
                    account_id=account_id,
                    action="recycle_auto_purge",
                    resource_type=resource_type,
                    resource_id=resource_id,
                    detail={
                        "reason": "recycle_cap",
                        "cap_bytes": int(cap),
                        "size_bytes": item_bytes,
                    },
                )
                purged_ids.append(item_id)
                freed_bytes += item_bytes
                pending = max(pending - item_bytes, 0)
            except Exception:
                logger.warning(
                    "回收站上限自动清理失败 id=%s type=%s（保持 pending 待重试）",
                    item_id, resource_type, exc_info=True,
                )
                break
        if pending + incoming_bytes > cap:
            logger.warning(
                "回收站上限仍未满足（软上限）：account=%s pending=%s incoming=%s cap=%s "
                "purged=%s",
                account_id, pending, incoming_bytes, cap, len(purged_ids),
            )
        return purged_ids, freed_bytes

    @staticmethod
    def _write_recycle_audit(
        *, account_id, action: str, resource_type: str, resource_id: str, detail: dict
    ) -> None:
        """写回收站自动清理审计（best-effort，失败不影响删除）。"""
        try:
            db.session.add(
                AuditLog(
                    account_id=account_id,
                    actor_type="human",
                    action=action,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    after_data=detail,
                )
            )
            # 自提交：审计必须在“旧条目已销毁/配额已释放”之后独立留存，
            # 不能被后续删除事务的回滚带走（与审计提交守卫的契约一致）。
            db.session.commit()
        except Exception:
            logger.warning("写回收站自动清理审计失败", exc_info=True)

    def list_items(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        resource_type: str | None = None,
        status: str = "pending",
        search_word: str = "",
        deleted_by_type: str | None = None,
    ) -> dict:
        """分页列出回收站条目。"""
        page = max(int(page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = db.session.query(RecycleBin)
        if resource_type:
            query = query.filter(RecycleBin.resource_type == resource_type)
        if deleted_by_type:
            query = self._apply_deleted_by_type_filter(query, deleted_by_type)
        if status:
            query = query.filter(RecycleBin.status == status)
        if search_word:
            query = query.filter(RecycleBin.resource_name.ilike(f"%{search_word}%"))
        total = query.count()
        items = (
            query.options(defer(RecycleBin.snapshot))
            .order_by(RecycleBin.deleted_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        self._attach_deleted_by_names(items)
        self._attach_device_info(items)
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_pages": math.ceil(total / page_size) if total else 0,
            "total_record": total,
        }

    def overview(
        self,
        *,
        resource_type: str | None = None,
        status: str | None = None,
        search_word: str = "",
        deleted_by_type: str | None = None,
    ) -> dict:
        """回收站观测概览：总量/状态分布/类型分布/来源分布（SQL 级聚合）。"""
        from sqlalchemy import func

        query = db.session.query(RecycleBin)
        if resource_type:
            query = query.filter(RecycleBin.resource_type == resource_type)
        if deleted_by_type:
            query = self._apply_deleted_by_type_filter(query, deleted_by_type)
        if status:
            query = query.filter(RecycleBin.status == status)
        if search_word:
            query = query.filter(RecycleBin.resource_name.ilike(f"%{search_word}%"))

        total = query.count()

        status_rows = (
            query.with_entities(RecycleBin.status, func.count().label("count"))
            .group_by(RecycleBin.status)
            .order_by(func.count().desc())
            .all()
        )
        type_rows = (
            query.with_entities(RecycleBin.resource_type, func.count().label("count"))
            .group_by(RecycleBin.resource_type)
            .order_by(func.count().desc())
            .limit(15)
            .all()
        )
        source_rows = (
            query.with_entities(RecycleBin.deleted_by_type, func.count().label("count"))
            .group_by(RecycleBin.deleted_by_type)
            .order_by(func.count().desc())
            .all()
        )
        pending_count = db.session.query(func.count()).select_from(RecycleBin).filter(
            RecycleBin.status == "pending"
        )
        if deleted_by_type:
            pending_count = self._apply_deleted_by_type_filter(
                pending_count, deleted_by_type
            )
        if resource_type:
            pending_count = pending_count.filter(
                RecycleBin.resource_type == resource_type
            )
        pending_total = pending_count.scalar() or 0
        try:
            pending_bytes = (
                db.session.query(func.coalesce(func.sum(RecycleBin.size_bytes), 0))
                .filter(RecycleBin.status == "pending")
                .scalar()
                or 0
            )
        except Exception:
            logger.warning("读取回收站总占用失败（降级为 0）", exc_info=True)
            pending_bytes = 0

        return {
            "total": total,
            "pending_total": int(pending_total),
            "pending_bytes": int(pending_bytes),
            "by_status": [
                {"name": row.status or "unknown", "count": int(row.count or 0)}
                for row in status_rows
            ],
            "by_resource_type": [
                {"name": row.resource_type or "unknown", "count": int(row.count or 0)}
                for row in type_rows
            ],
            "by_deleted_by_type": [
                {"name": row.deleted_by_type or "unknown", "count": int(row.count or 0)}
                for row in source_rows
            ],
        }

    def user_recycle_usage(self, account_id) -> dict:
        """账号回收站占用与上限（用户概览 / Agent 工具共用同一口径）。"""
        from internal.service.global_control_config_service import GlobalControlConfigService

        cfg = GlobalControlConfigService.get_recycle_bin()
        return {
            "pending_bytes": self._pending_recycle_bytes(account_id),
            "cap_bytes": int(self._resolve_account_recycle_cap(account_id) or 0),
            "cap_percent": int(cfg.get("account_cap_percent") or 0),
            "auto_purge_enabled": bool(cfg.get("auto_purge_enabled", True)),
        }

    def user_overview(
        self,
        *,
        account_id,
        resource_type: str | None = None,
        status: str | None = None,
        search_word: str = "",
        deleted_by_type: str | None = None,
    ) -> dict:
        """用户端回收站观测概览：总量/状态分布/类型分布/来源分布（SQL 级聚合）。

        过滤条件与 list_user_items 保持一致：仅当前账号、user/agent 来源、
        用户可见资源类型；admin 专属类型即使误标也不会出现在用户回收站概览。
        """
        from sqlalchemy import func

        query = db.session.query(RecycleBin).filter(
            RecycleBin.deleted_by == str(account_id),
            RecycleBin.deleted_by_type.in_(("user", "agent")),
            RecycleBin.resource_type.in_(self.USER_VISIBLE_RESOURCE_TYPES),
        )
        if deleted_by_type in ("user", "agent"):
            query = query.filter(RecycleBin.deleted_by_type == deleted_by_type)
        if resource_type in self.USER_VISIBLE_RESOURCE_TYPES:
            query = query.filter(RecycleBin.resource_type == resource_type)
        if status:
            query = query.filter(RecycleBin.status == status)
        if search_word:
            query = query.filter(RecycleBin.resource_name.ilike(f"%{search_word}%"))

        total = query.count()

        status_rows = (
            query.with_entities(RecycleBin.status, func.count().label("count"))
            .group_by(RecycleBin.status)
            .order_by(func.count().desc())
            .all()
        )
        type_rows = (
            query.with_entities(RecycleBin.resource_type, func.count().label("count"))
            .group_by(RecycleBin.resource_type)
            .order_by(func.count().desc())
            .limit(15)
            .all()
        )
        source_rows = (
            query.with_entities(RecycleBin.deleted_by_type, func.count().label("count"))
            .group_by(RecycleBin.deleted_by_type)
            .order_by(func.count().desc())
            .all()
        )
        pending_count = db.session.query(func.count()).select_from(RecycleBin).filter(
            RecycleBin.status == "pending",
            RecycleBin.deleted_by == str(account_id),
            RecycleBin.deleted_by_type.in_(("user", "agent")),
            RecycleBin.resource_type.in_(self.USER_VISIBLE_RESOURCE_TYPES),
        )
        if deleted_by_type in ("user", "agent"):
            pending_count = pending_count.filter(
                RecycleBin.deleted_by_type == deleted_by_type
            )
        if resource_type in self.USER_VISIBLE_RESOURCE_TYPES:
            pending_count = pending_count.filter(
                RecycleBin.resource_type == resource_type
            )
        pending_total = pending_count.scalar() or 0
        recycle_usage = self.user_recycle_usage(account_id)

        return {
            "total": total,
            "pending_total": int(pending_total),
            "pending_bytes": int(recycle_usage["pending_bytes"]),
            "cap_bytes": int(recycle_usage["cap_bytes"]),
            "cap_percent": int(recycle_usage["cap_percent"]),
            "auto_purge_enabled": bool(recycle_usage["auto_purge_enabled"]),
            "by_status": [
                {"name": row.status or "unknown", "count": int(row.count or 0)}
                for row in status_rows
            ],
            "by_resource_type": [
                {"name": row.resource_type or "unknown", "count": int(row.count or 0)}
                for row in type_rows
            ],
            "by_deleted_by_type": [
                {"name": row.deleted_by_type or "unknown", "count": int(row.count or 0)}
                for row in source_rows
            ],
        }

    def _attach_deleted_by_names(self, items: list[RecycleBin]) -> None:
        """把删除人 ID 批量解析为账号名（admin=管理员账号，user/agent=用户账号）。

        仅查询合法 UUID 的 ID，避免历史脏数据（非 UUID 的 deleted_by）导致列表接口报错。
        """
        import uuid as _uuid

        def _valid_uuid(value: str) -> bool:
            try:
                _uuid.UUID(value)
                return True
            except (ValueError, TypeError, AttributeError):
                return False

        admin_ids = {
            str(item.deleted_by)
            for item in items
            if item.deleted_by_type in ("admin", "admin_agent")
            and item.deleted_by
            and _valid_uuid(str(item.deleted_by))
        }
        user_ids = {
            str(item.deleted_by)
            for item in items
            if item.deleted_by_type in ("user", "agent")
            and item.deleted_by
            and _valid_uuid(str(item.deleted_by))
        }
        admin_names: dict[str, str] = {}
        if admin_ids:
            rows = (
                db.session.query(AdminUser.id, AdminUser.name, AdminUser.username)
                .filter(AdminUser.id.in_(list(admin_ids)))
                .all()
            )
            admin_names = {str(row.id): (row.name or row.username) for row in rows}
        user_names: dict[str, str] = {}
        if user_ids:
            rows = (
                db.session.query(Account.id, Account.name, Account.username)
                .filter(Account.id.in_(list(user_ids)))
                .all()
            )
            user_names = {str(row.id): (row.name or row.username) for row in rows}
        for item in items:
            if not item.deleted_by:
                item.deleted_by_name = None
                continue
            if item.deleted_by_type in ("admin", "admin_agent"):
                item.deleted_by_name = admin_names.get(str(item.deleted_by))
            elif item.deleted_by_type in ("user", "agent"):
                item.deleted_by_name = user_names.get(str(item.deleted_by))
            else:
                item.deleted_by_name = None

    def _attach_device_info(self, items: list[RecycleBin]) -> None:
        """为列表条目补充设备信息，但不加载完整快照。

        列表查询已 ``defer(snapshot)``：大知识库快照（含全部分段文本）若随列表
        一并加载，单页 20 条即可造成明显内存与延迟。设备信息只对 ``os_file``
        有意义（跨设备恢复提示），因此按 JSONB 路径单独取这一小块，其余条目
        保持 None。详情接口仍按需读取完整快照。
        """
        for item in items:
            item.device_info = None
        os_file_ids = [item.id for item in items if item.resource_type == "os_file"]
        if not os_file_ids:
            return
        rows = (
            db.session.query(RecycleBin.id, RecycleBin.snapshot["device_info"])
            .filter(RecycleBin.id.in_(os_file_ids))
            .all()
        )
        info_by_id = {row[0]: row[1] for row in rows}
        for item in items:
            if item.resource_type == "os_file":
                item.device_info = info_by_id.get(item.id)

    @staticmethod
    def _apply_deleted_by_type_filter(query, deleted_by_type: str):
        """按删除来源过滤。

        特例：``admin`` 视图需**同时覆盖** ``admin_agent``——两者都是"管理端删除"，
        若只按 ``== 'admin'`` 精确匹配，Agent 代删的系统资源在后台回收站里
        **看不见**、无法恢复。其余来源仍为精确匹配。
        """
        if deleted_by_type == "admin":
            return query.filter(
                RecycleBin.deleted_by_type.in_(("admin", "admin_agent"))
            )
        return query.filter(RecycleBin.deleted_by_type == deleted_by_type)

    def get_item(self, item_id: int) -> RecycleBin:
        item = db.session.query(RecycleBin).filter(RecycleBin.id == item_id).one_or_none()
        if item is None:
            raise NotFoundException("回收站条目不存在")
        # 详情/恢复按需读取完整快照；device_info 只从快照里取这一小块给序列化层，
        # 保持与列表接口同一字段语义（列表走 JSONB 路径单独取，不加载快照）。
        item.device_info = (item.snapshot or {}).get("device_info")
        return item

    def _check_user_owned(self, item: RecycleBin, account_id) -> None:
        """校验回收站条目归属当前账号（user/agent 来源才可被用户端操作）。"""
        if item.resource_type not in self.USER_VISIBLE_RESOURCE_TYPES:
            raise ForbiddenException("无权限操作该回收站条目")
        if item.deleted_by_type not in ("user", "agent"):
            raise ForbiddenException("无权限操作该回收站条目")
        if str(item.deleted_by) != str(account_id):
            raise ForbiddenException("无权限操作该回收站条目")

    def _owner_account_context(self, item: RecycleBin) -> str | None:
        """取出该条目的归属账号，用于按账号动态解析桌面 bridge。

        仅 user/agent 来源的条目有真实归属账号（`deleted_by` 即账号 ID）；
        admin 条目（`deleted_by_type=admin`）的 `deleted_by` 是管理员 ID，
        不能当账号用，必须返回 None 让其退回静态配置，避免拿错账号去解析设备。
        """
        if item.deleted_by_type not in ("user", "agent"):
            return None
        return str(item.deleted_by) if item.deleted_by else None

    def _check_expire_deadline(self, item: RecycleBin) -> None:
        """已到留存期截止（expire_at <= now）的 pending 条目禁止恢复。

        即使 celery 定时任务尚未将其标记为 expired，到期即视为不可恢复，
        避免"状态显示已到期但仍可恢复"的语义错位。
        """
        if item.status == "pending" and item.expire_at is not None:
            if item.expire_at <= _utcnow_naive():
                raise ValidateErrorException("该条目已到留存期，即将销毁，不能恢复")

    def _dispatch_restore_vector_reindex(self, item: RecycleBin) -> None:
        """恢复知识库/文档后异步重建向量索引。

        删除入回收站时向量已从维度分表移除，恢复只回填了分段记录；不重建则
        语义检索通道缺失（只剩全文分支）。派发失败只记 warning，不影响恢复本身。
        """
        doc_ids: list[str] = []
        if item.resource_type == "knowledge_document":
            doc_ids = [str(item.resource_id)]
        elif item.resource_type == "knowledge_base":
            rows = (
                db.session.query(KnowledgeDocument.id)
                .filter(KnowledgeDocument.knowledge_base_id == item.resource_id)
                .all()
            )
            doc_ids = [str(row[0]) for row in rows]
        elif item.resource_type == "system_prompt":
            doc_id = ((item.snapshot or {}).get("document") or {}).get("id")
            if doc_id:
                doc_ids = [str(doc_id)]
        if not doc_ids:
            return
        try:
            from internal.task.knowledge_indexing_tasks import (
                reindex_restored_document_vectors_task,
            )

            reindex_restored_document_vectors_task.delay(doc_ids)
            logger.info(
                "恢复后向量重建任务已派发 type=%s documents=%s",
                item.resource_type,
                len(doc_ids),
            )
        except Exception:
            logger.warning("恢复后向量重建任务派发失败（不影响恢复）", exc_info=True)

    def restore_item(self, item_id: int, admin_user_id=None, operator_type: str = "admin") -> RecycleBin:
        """恢复回收站条目（按快照重建原表记录）。

        Args:
            operator_type: 操作来源（admin=管理员恢复 / user=用户恢复）。
        """
        item = self.get_item(item_id)
        if item.status != "pending":
            raise ValidateErrorException("该条目已恢复或已销毁，不能重复恢复")
        self._check_expire_deadline(item)
        ok = restore_resource(
            item.resource_type,
            item.snapshot,
            account_id=self._owner_account_context(item),
        )
        if not ok:
            raise ValidateErrorException("恢复失败：目标资源已存在或系统提示词库不存在")
        remark = (
            f"已由用户恢复（{_utcnow_naive().isoformat()}）"
            if operator_type == "user"
            else f"已由管理员恢复（{_utcnow_naive().isoformat()}）"
        )
        self._persist_status(item_id, status="restored", remark=remark)
        db.session.commit()
        self._dispatch_restore_vector_reindex(item)
        # 直接 UPDATE 后 identity map 仍是旧状态；expire 让返回对象反映持久化结果
        db.session.expire_all()
        logger.info("回收站条目已恢复 id=%s type=%s by=%s", item_id, item.resource_type, operator_type)
        return self.get_item(item_id)

    def list_user_items(
        self,
        *,
        account_id,
        page: int = 1,
        page_size: int = 20,
        resource_type: str | None = None,
        status: str = "pending",
        search_word: str = "",
        deleted_by_type: str | None = None,
    ) -> dict:
        """分页列出当前账号可见的回收站条目（user/agent 来源且归属于该账号）。

        resource_type 仅支持用户端可见类型（知识库/文档/本机文件/定时任务等）；
        admin 专属类型（app/workflow/skill/mcp/api_tool/system_prompt 等）会被过滤，
        即使历史数据误标为 user/agent 来源也不会出现在用户回收站。
        """
        page = max(int(page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = db.session.query(RecycleBin).filter(
            RecycleBin.deleted_by == str(account_id),
            RecycleBin.deleted_by_type.in_(("user", "agent")),
            RecycleBin.resource_type.in_(self.USER_VISIBLE_RESOURCE_TYPES),
        )
        if deleted_by_type in ("user", "agent"):
            query = query.filter(RecycleBin.deleted_by_type == deleted_by_type)
        if resource_type in self.USER_VISIBLE_RESOURCE_TYPES:
            query = query.filter(RecycleBin.resource_type == resource_type)
        if status:
            query = query.filter(RecycleBin.status == status)
        if search_word:
            query = query.filter(RecycleBin.resource_name.ilike(f"%{search_word}%"))
        total = query.count()
        items = (
            query.options(defer(RecycleBin.snapshot))
            .order_by(RecycleBin.deleted_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        self._attach_deleted_by_names(items)
        self._attach_device_info(items)
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_pages": math.ceil(total / page_size) if total else 0,
            "total_record": total,
        }

    def restore_user_item(
        self,
        item_id: int,
        account_id,
        *,
        target_path: str = "",
        confirm_device_mismatch: bool = False,
    ) -> RecycleBin:
        """用户端恢复回收站条目（校验归属，agent 代删内容同样可恢复）。

        os_file 恢复时启用设备校验：删除设备与当前设备不一致且未确认时抛
        DeviceMismatchException，由路由转换为 device_mismatch 响应供前端提示；
        target_path 用于「自选路径恢复」。
        """
        item = self.get_item(item_id)
        self._check_user_owned(item, account_id)
        if item.status != "pending":
            raise ValidateErrorException("该条目已恢复或已销毁，不能重复恢复")
        self._check_expire_deadline(item)
        if item.resource_type == "os_file":
            ok = restore_resource(
                item.resource_type,
                item.snapshot,
                target_path=target_path,
                check_device=True,
                confirm_device_mismatch=confirm_device_mismatch,
                account_id=account_id,
            )
        else:
            ok = restore_resource(item.resource_type, item.snapshot)
        if not ok:
            raise ValidateErrorException("恢复失败：目标资源已存在或系统提示词库不存在")
        self._persist_status(
            item_id,
            status="restored",
            remark=f"已由用户恢复（{_utcnow_naive().isoformat()}）",
        )
        db.session.commit()
        self._dispatch_restore_vector_reindex(item)
        db.session.expire_all()
        logger.info(
            "用户端回收站条目已恢复 id=%s type=%s account=%s",
            item_id, item.resource_type, account_id,
        )
        return self.get_item(item_id)

    @staticmethod
    def _snapshot_cloud_bytes(snapshot: dict) -> int:
        """估算彻底删除可释放的云端字节（desktop_local 不计入，按 key 去重）。"""
        total = 0
        seen: set[str] = set()

        def _add(data) -> None:
            nonlocal total
            if not isinstance(data, dict):
                return
            if str(data.get("storage_backend") or "").strip() == "desktop_local":
                return
            key = str(data.get("key") or data.get("id") or "").strip()
            if key:
                if key in seen:
                    return
                seen.add(key)
            total += int(data.get("size") or 0)

        _add(snapshot.get("main") or {})
        _add(snapshot.get("upload_file") or {})
        for frame in snapshot.get("frames") or []:
            _add(frame)
        for document in snapshot.get("documents") or []:
            _add(document.get("_upload_file") or {})
            for frame in document.get("_frames") or []:
                _add(frame)
        return total

    @staticmethod
    def _persist_status(item_id: int, *, remark: str, status: str | None = None) -> None:
        """独立 SQL 更新回收站状态。

        `purge_resource` / `restore_resource` 内部可能调用 BaseService 的
        auto_commit → db.session.remove()，把先前查询的 ORM 实例变成脱管对象；
        此时给 item.status 赋值不会落库（历史缺陷：显示删除成功但刷新仍在）。
        这里按主键直接 UPDATE，不依赖原实例。
        """
        values: dict = {"remark": remark}
        if status:
            values["status"] = status
        db.session.query(RecycleBin).filter(RecycleBin.id == item_id).update(
            values, synchronize_session=False
        )

    def purge_user_item(self, item_id: int, account_id) -> dict:
        """用户主动彻底删除回收站条目（不可恢复），立即释放云端容量。

        与定时 ``purge_expired`` 共用同一 ``purge_resource`` 物理清尾实现；
        只有状态仍为 pending 的条目可操作，restored/expired 一律拒绝，避免
        「删除 → 恢复 → 再彻底删除」反复触发配额释放。
        """
        item = self.get_item(item_id)
        self._check_user_owned(item, account_id)
        if item.resource_type not in self.USER_VISIBLE_RESOURCE_TYPES:
            raise ForbiddenException("该资源类型不支持用户彻底删除")
        return self._purge_pending_item(
            item, operator_label="用户主动", account_id=account_id
        )

    def purge_admin_item(self, item_id: int, admin_user_id=None) -> dict:
        """管理员主动彻底删除回收站条目（含 admin-only 资源），立即释放云端容量。"""
        item = self.get_item(item_id)
        result = self._purge_pending_item(item, operator_label="管理员主动")
        result["admin_user_id"] = str(admin_user_id or "")
        return result

    def _purge_pending_item(
        self, item: RecycleBin, *, operator_label: str, account_id=None
    ) -> dict:
        if item.status != "pending":
            raise ValidateErrorException("该条目已恢复或已销毁，不能彻底删除")
        item_id = item.id
        resource_type = item.resource_type
        resource_name = item.resource_name
        released_bytes = self._snapshot_cloud_bytes(item.snapshot or {})
        now = _utcnow_naive()
        try:
            purge_resource(resource_type, item.snapshot)
        except Exception as exc:
            self._persist_status(
                item_id, remark=f"{operator_label}彻底删除失败（{now.isoformat()}）"
            )
            db.session.commit()
            logger.exception(
                "回收站彻底删除失败 id=%s type=%s", item_id, resource_type
            )
            raise FailException(f"彻底删除失败：{exc}") from exc

        self._persist_status(
            item_id,
            status="expired",
            remark=f"{operator_label}彻底删除（{now.isoformat()}）",
        )
        db.session.commit()
        logger.info(
            "回收站条目已彻底删除 id=%s type=%s operator=%s account=%s released=%s",
            item_id, resource_type, operator_label, account_id, released_bytes,
        )
        return {
            "id": item_id,
            "resource_type": resource_type,
            "resource_name": resource_name,
            "released_bytes": released_bytes,
        }

    def record_os_file_deletion(
        self,
        *,
        entries: list[dict],
        deleted_by,
        deleted_by_type: str = "agent",
        agent_id=None,
        task_id: str = "",
        reason: str = "",
    ) -> list[int]:
        """记录 agent 本机文件删除到平台回收站（resource_type=os_file）。

        本机文件已被 worker 移入宿主机回收站，此处仅记录快照（含 entry_id /
        original_path / moved_to / recycle_root），便于用户端统一查看与恢复。
        """
        if not entries:
            return []
        deleted_by_type = (deleted_by_type or "agent").strip().lower()
        if deleted_by_type not in ("user", "agent"):
            deleted_by_type = "agent"
        now = _utcnow_naive()
        created_ids: list[int] = []
        for entry in entries:
            if not entry or not entry.get("entry_id"):
                continue
            original_path = str(entry.get("original_path") or "")
            # 兼容 Windows(\\) 与 POSIX(/) 路径分隔符：宿主机 Windows 文件路径在
            # 容器/非 Windows 环境下 os.sep 为 "/"，直接 split 会返回完整路径，
            # 统一用正反斜杠都分割取最后一段作为展示名。
            _basename = original_path.rstrip("\\/").split("\\")[-1].split("/")[-1]
            item = RecycleBin(
                resource_type="os_file",
                resource_id=str(entry.get("entry_id") or ""),
                resource_key=str(entry.get("entry_id") or ""),
                resource_name=_basename or original_path,
                snapshot={
                    "os_entries": [entry],
                    "entry_id": entry.get("entry_id"),
                    "original_path": original_path,
                    "moved_to": entry.get("moved_to"),
                    "recycle_root": entry.get("recycle_root"),
                    "safe_root": entry.get("safe_root"),
                    "device_info": entry.get("device_info") or {},
                    "task_id": task_id,
                    "reason": reason,
                    "retention_days": entry.get("retention_days"),
                    "_agent_id": str(agent_id) if agent_id is not None else None,
                    "_deleted_by_type": deleted_by_type,
                },
                deleted_by=str(deleted_by) if deleted_by else None,
                deleted_by_type=deleted_by_type,
                deleted_at=now,
                retention_days=AGENT_RETENTION_DAYS,
                expire_at=now + timedelta(days=AGENT_RETENTION_DAYS),
                status="pending",
            )
            db.session.add(item)
            db.session.flush()
            created_ids.append(item.id)
        if created_ids:
            db.session.commit()
            logger.info(
                "本机文件删除已记录到平台回收站 count=%s by=%s type=%s",
                len(created_ids), deleted_by, deleted_by_type,
            )
            # B-7 单槽撤销：整批登记（补偿=逐项恢复）；恢复 os_file 需删除设备在线
            if deleted_by and deleted_by_type == "agent":
                try:
                    from internal.service.agent_undo_service import AgentUndoService

                    AgentUndoService(db=db).register(
                        deleted_by,
                        action_type="recycle_delete_batch",
                        target_type="recycle_bin",
                        target_id=str(created_ids[0]),
                        summary=f"删除了 {len(created_ids)} 个本机文件",
                        before_snapshot={"count": len(created_ids)},
                        compensation={
                            "kind": "restore_recycle_items",
                            "ids": [int(_id) for _id in created_ids if _id is not None],
                        },
                    )
                except Exception:
                    logger.warning("本机文件删除撤销登记失败（不影响删除）", exc_info=True)
        return created_ids

    def mark_os_file_restored(self, entry_ids: list[str], *, remark: str = "已由 agent 恢复") -> int:
        """把本机文件回收站记录标记为已恢复（agent 通过 os_recycle_bin restore 后调用）。"""
        if not entry_ids:
            return 0
        rows = (
            db.session.query(RecycleBin)
            .filter(
                RecycleBin.resource_type == "os_file",
                RecycleBin.resource_id.in_(list(entry_ids)),
                RecycleBin.status == "pending",
            )
            .all()
        )
        for row in rows:
            row.status = "restored"
            row.remark = f"{remark}（{_utcnow_naive().isoformat()}）"
        if rows:
            db.session.commit()
            logger.info("本机文件回收站记录已标记恢复 count=%s", len(rows))
        return len(rows)

    def cleanup_expired_records(
        self,
        *,
        account_id=None,
        resource_type: str | None = None,
        deleted_by_type: str | None = None,
    ) -> int:
        """物理移除已销毁（expired）的回收站记录，终止无限堆积。

        仅清理 ``status == "expired"`` 的记录行——对应底层文件/存储对象已在
        过期销毁阶段物理清除，删除记录不会造成数据丢失，也不影响可恢复条目。
        ``account_id`` 非空时仅清理该账号归属的条目（用户端回收站）。
        """
        query = db.session.query(RecycleBin).filter(RecycleBin.status == "expired")
        if account_id is not None:
            query = query.filter(
                RecycleBin.deleted_by == str(account_id),
                RecycleBin.deleted_by_type.in_(("user", "agent")),
                RecycleBin.resource_type.in_(self.USER_VISIBLE_RESOURCE_TYPES),
            )
        if resource_type:
            query = query.filter(RecycleBin.resource_type == resource_type)
        if deleted_by_type:
            types = (
                (deleted_by_type,)
                if isinstance(deleted_by_type, str)
                else tuple(deleted_by_type)
            )
            query = query.filter(RecycleBin.deleted_by_type.in_(types))
        count = query.delete(synchronize_session=False)
        if count:
            db.session.commit()
        logger.info("回收站已清理已销毁记录 count=%s account=%s", count, account_id)
        return count

    def purge_expired(
        self,
        *,
        account_id=None,
        deleted_by_type=None,
        limit: int | None = None,
    ) -> dict:
        """扫描到期条目并彻底销毁（celery 定时任务 / 一键清理调用）。

        逐个调用 ``purge_resource`` 做物理清尾（存储文件/向量/DB 残留）；
        成功才标记 ``expired``，失败保持 ``pending`` 并记录失败原因，待下次重试。
        状态写入走独立 SQL：purge/restore 内部可能 remove session，ORM 实例会脱管。

        ``limit`` 为单轮处理上限（按 ``expire_at`` 最早优先）。定时任务传
        ``PURGE_BATCH_LIMIT`` 防止一次加载全部到期快照；剩余条目下一轮继续。
        """
        now = _utcnow_naive()
        query = db.session.query(RecycleBin).filter(
            RecycleBin.status == "pending",
            RecycleBin.expire_at <= now,
        )
        if account_id is not None:
            query = query.filter(RecycleBin.deleted_by == str(account_id))
        if deleted_by_type:
            types = (
                (deleted_by_type,)
                if isinstance(deleted_by_type, str)
                else tuple(deleted_by_type)
            )
            query = query.filter(RecycleBin.deleted_by_type.in_(types))
        query = query.order_by(RecycleBin.expire_at.asc())
        if limit is not None and int(limit) > 0:
            query = query.limit(int(limit))
        expired = query.all()
        purged = 0
        failed = 0
        for item in expired:
            item_id = item.id
            resource_type = item.resource_type
            try:
                purge_resource(resource_type, item.snapshot)
                self._persist_status(
                    item_id,
                    status="expired",
                    remark=f"留存期已到，已彻底销毁（{now.isoformat()}）",
                )
                purged += 1
            except Exception as error:
                failed += 1
                deferred = _is_deferred_purge_error(error)
                try:
                    self._persist_status(
                        item_id,
                        remark="设备离线，待上线后重试" if deferred else "销毁失败",
                    )
                except Exception:
                    logger.exception("回收站销毁失败状态记录失败 id=%s", item_id)
                if deferred:
                    logger.warning(
                        "回收站到期销毁延后（设备离线/未授权） id=%s type=%s: %s",
                        item_id,
                        resource_type,
                        str(error)[:160],
                    )
                else:
                    logger.exception("回收站到期销毁失败 id=%s type=%s", item_id, resource_type)
        # 无论是否有到期条目都结束事务：空列表时 query 已开启只读事务，
        # 若不 commit，连接会以 idle in transaction 滞留（celery 长连接泄漏源之一）。
        db.session.commit()
        return {"purged": purged, "failed": failed, "total": len(expired)}

    def purge_and_cleanup_expired(
        self, *, account_id=None, deleted_by_type=None, limit: int | None = None
    ) -> dict:
        """一键清理：先销毁已到期 pending，再移除 expired 记录。

        定时任务与用户/管理员手动清理共用本方法：**销毁后必须清理 expired 行**，
        否则记录与 JSONB 快照会永久留在库里（历史断链：celery 只调 ``purge_expired``，
        从不删行，回收站表无界增长）。
        """
        result = self.purge_expired(
            account_id=account_id, deleted_by_type=deleted_by_type, limit=limit
        )
        result["cleaned"] = self.cleanup_expired_records(
            account_id=account_id, deleted_by_type=deleted_by_type
        )
        return result
