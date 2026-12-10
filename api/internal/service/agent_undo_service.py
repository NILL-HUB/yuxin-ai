"""单槽撤销（B-7）。

语义（产品口径）：
    - 只保留**最近一次可逆动作**；
    - 在用户发出下一条指令或小钰执行下一次写操作之前，它一直可撤销；
    - 一旦发生下一步，上一条被覆盖（status=superseded，保留审计、不可再撤销）。

状态机：active → superseded / undone / invalid / irreversible。
作用域：account_id + conversation_id（不同会话互不覆盖）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional
from uuid import UUID

from injector import inject

from internal.exception import NotFoundException, ValidateErrorException
from internal.model.agent_action import AgentUndoEntry
from internal.service.base_service import BaseService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

UNDO_ACTIVE = "active"
UNDO_SUPERSEDED = "superseded"
UNDO_UNDONE = "undone"
UNDO_INVALID = "invalid"
UNDO_IRREVERSIBLE = "irreversible"


class InvalidParamException(ValidateErrorException):
    """请求参数非法（如 UUID 格式错误）：HTTP 400 + code=invalid_param。

    既有 CustomException 契约固定 HTTP 200（前端按业务码判定），不适用于
    "参数本身不合法、请求未被处理"的场景。该异常由 HTTP 层专用 errorhandler
    映射为 400，避免把非法输入拖成数据库异常 → 500。
    """

    code = "invalid_param"


def _normalize_conversation_id(conversation_id) -> Optional[UUID]:
    """把外部传入的 conversation_id 归一化为 UUID（单一校验入口）。

    `None` / 空串表示"无会话上下文"；其余值必须是可解析的 UUID，否则抛
    `InvalidParamException`（400），绝不把原始字符串直接送进 UUID 列查询。
    """
    if conversation_id is None or str(conversation_id).strip() == "":
        return None
    try:
        return UUID(str(conversation_id))
    except (ValueError, TypeError, AttributeError):
        raise InvalidParamException("conversation_id 参数无效")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def register_best_effort(
    account_id,
    *,
    action_type: str,
    summary: str,
    target_type: str = "",
    target_id: str = "",
    before_snapshot: Optional[dict[str, Any]] = None,
    compensation: Optional[dict[str, Any]] = None,
    conversation_id=None,
    reversible: bool = True,
) -> None:
    """给动作执行方用的登记入口：撤销是旁路，登记失败绝不影响主流程。"""
    try:
        from internal.extension.database_extension import db

        AgentUndoService(db=db).register(
            account_id,
            action_type=action_type,
            summary=summary,
            target_type=target_type,
            target_id=target_id,
            before_snapshot=before_snapshot,
            compensation=compensation,
            conversation_id=conversation_id,
            reversible=reversible,
        )
    except Exception:
        logger.warning("撤销槽位登记失败（不影响主流程）", exc_info=True)


@inject
@dataclass
class AgentUndoService(BaseService):
    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 查询 / 覆盖
    # ------------------------------------------------------------------

    def get_current(self, account_id, conversation_id=None) -> Optional[AgentUndoEntry]:
        """读取可撤销项。

        - 传 conversation_id：只看该会话的槽位；
        - 不传：返回账号下**最近一条** active（审批页等无会话上下文的入口使用）。
        """
        conversation_id = _normalize_conversation_id(conversation_id)
        query = self.db.session.query(AgentUndoEntry).filter(
            AgentUndoEntry.account_id == account_id,
            AgentUndoEntry.status == UNDO_ACTIVE,
        )
        if conversation_id:
            query = query.filter(AgentUndoEntry.conversation_id == conversation_id)
        return query.order_by(AgentUndoEntry.created_at.desc()).first()

    def supersede_current(self, account_id, conversation_id=None) -> int:
        """下一步操作发生时，关闭当前可撤销槽位。"""
        updated = (
            self._scope(account_id, conversation_id)
            .filter(AgentUndoEntry.status == UNDO_ACTIVE)
            .update(
                {AgentUndoEntry.status: UNDO_SUPERSEDED, AgentUndoEntry.superseded_at: _now()},
                synchronize_session=False,
            )
        )
        if updated:
            self.db.session.commit()
        return int(updated or 0)

    def _scope(self, account_id, conversation_id=None):
        conversation_id = _normalize_conversation_id(conversation_id)
        query = self.db.session.query(AgentUndoEntry).filter(
            AgentUndoEntry.account_id == account_id
        )
        if conversation_id:
            query = query.filter(AgentUndoEntry.conversation_id == conversation_id)
        else:
            query = query.filter(AgentUndoEntry.conversation_id.is_(None))
        return query

    # ------------------------------------------------------------------
    # 登记
    # ------------------------------------------------------------------

    def register(
        self,
        account_id,
        *,
        action_type: str,
        summary: str,
        conversation_id=None,
        target_type: str = "",
        target_id: str = "",
        before_snapshot: Optional[dict[str, Any]] = None,
        compensation: Optional[dict[str, Any]] = None,
        reversible: bool = True,
    ) -> AgentUndoEntry:
        """登记一步动作；可逆动作会覆盖当前槽位，不可逆动作只留审计。"""

        def _uuid_or_none(value):
            try:
                return UUID(str(value)) if value else None
            except (ValueError, TypeError):
                return None

        conversation_uuid = _uuid_or_none(conversation_id)

        def _build() -> AgentUndoEntry:
            return AgentUndoEntry(
                account_id=account_id,
                conversation_id=conversation_uuid,
                action_type=str(action_type or "")[:64],
                target_type=str(target_type or "")[:64],
                target_id=str(target_id or "")[:128],
                summary=str(summary or "")[:2000],
                before_snapshot=before_snapshot or {},
                compensation=compensation or {},
                reversible=bool(reversible),
                status=UNDO_ACTIVE if reversible else UNDO_IRREVERSIBLE,
            )

        if not reversible:
            # 不可逆动作只留审计，不占槽位
            audit_entry = _build()
            self.db.session.add(audit_entry)
            self.db.session.commit()
            return audit_entry

        # 单槽语义靠**唯一索引**兜底（并发登记时两个 supersede 会都跑在对方
        # insert 之前 → 各插一条 active，用户点一次撤销只撤一条）。
        # 冲突即说明另一个请求抢占了槽位：关掉它再重试。
        from sqlalchemy.exc import IntegrityError

        last_error: Exception | None = None
        for _ in range(4):
            self.supersede_current(account_id, conversation_uuid)
            entry = _build()
            self.db.session.add(entry)
            try:
                self.db.session.commit()
                return entry
            except IntegrityError as exc:  # 并发插入同一槽位的 active
                self.db.session.rollback()
                last_error = exc
        logger.warning(
            "单槽撤销登记连续冲突（极端并发），本步不提供撤销 account=%s",
            str(account_id)[:8],
        )
        raise last_error or RuntimeError("单槽撤销登记失败")

    # ------------------------------------------------------------------
    # 撤销
    # ------------------------------------------------------------------

    def undo(self, account_id, conversation_id=None) -> dict:
        entry = self.get_current(account_id, conversation_id)
        if entry is None:
            raise NotFoundException("没有可撤销的操作")

        handler = self._HANDLERS.get(entry.action_type)
        if handler is None:
            self.update(entry, status=UNDO_INVALID, undone_at=_now())
            return {
                "ok": False,
                "reason": "这类操作暂不支持自动撤销",
                "entry": self._serialize(entry),
            }

        try:
            ok, reason = handler(self, entry)
        except Exception as exc:
            logger.warning("撤销执行失败 action=%s", entry.action_type, exc_info=True)
            ok, reason = False, f"撤销失败：{exc}"

        if ok:
            self.update(entry, status=UNDO_UNDONE, undone_at=_now())
        else:
            self.update(entry, status=UNDO_INVALID, undone_at=_now())
        return {
            "ok": ok,
            "reason": reason,
            "entry": self._serialize(entry),
        }

    @staticmethod
    def _serialize(entry: AgentUndoEntry) -> dict:
        return {
            "id": str(entry.id),
            "action_type": entry.action_type,
            "target_type": entry.target_type,
            "target_id": entry.target_id,
            "summary": entry.summary,
            "status": entry.status,
            "created_at": entry.created_at.isoformat() if entry.created_at else None,
        }

    # ------------------------------------------------------------------
    # 补偿处理器（按 action_type 注册；新增动作必须在此登记）
    # ------------------------------------------------------------------

    def _undo_schedule_reenable(self, entry: AgentUndoEntry):
        from internal.entity.schedule_task_entity import ScheduleTaskStatus
        from internal.model.schedule_task import ScheduleTask

        task = (
            self.db.session.query(ScheduleTask)
            .filter(
                ScheduleTask.id == entry.target_id,
                ScheduleTask.account_id == entry.account_id,
            )
            .first()
        )
        if task is None:
            return False, "任务已不存在，无法恢复"
        snapshot = entry.before_snapshot or {}
        was_enabled = bool(snapshot.get("enabled", False))
        if was_enabled:
            return True, "任务原本就是启用状态，无需改动"
        previous_status = str(snapshot.get("status") or ScheduleTaskStatus.PAUSED.value)
        if previous_status not in {
            ScheduleTaskStatus.ACTIVE.value,
            ScheduleTaskStatus.PAUSED.value,
            ScheduleTaskStatus.FAILED.value,
        }:
            previous_status = ScheduleTaskStatus.PAUSED.value
        self.update(task, enabled=False, status=previous_status)
        return True, f"已恢复定时任务「{task.name}」到启用前的状态"

    def _undo_recycle_delete(self, entry: AgentUndoEntry):
        return self._restore_recycle_items([str(entry.target_id)], entry.account_id)

    def _undo_recycle_delete_batch(self, entry: AgentUndoEntry):
        ids = list((entry.compensation or {}).get("ids") or [])
        if not ids:
            return False, "缺少回收站条目信息"
        return self._restore_recycle_items([str(item_id) for item_id in ids], entry.account_id)

    @staticmethod
    def _restore_recycle_items(item_ids: list[str], account_id):
        """逐项走用户端回收站恢复（含归属校验；os_file 恢复需删除设备在线）。"""
        from internal.exception import (
            DeviceMismatchException,
            ForbiddenException,
            ValidateErrorException,
        )
        from internal.service.recycle_bin_service import RecycleBinService

        service = RecycleBinService()
        restored = 0
        failures: list[str] = []
        for item_id in item_ids:
            try:
                service.restore_user_item(int(item_id), account_id)
                restored += 1
            except DeviceMismatchException as exc:
                # 设备不一致需要用户在回收站里显式确认，自动撤销不能替用户做这个决定
                return False, f"删除时的设备与当前设备不一致：{getattr(exc, 'message', '') or exc}"
            except (ForbiddenException, ValidateErrorException) as exc:
                failures.append(f"条目 {item_id}：{getattr(exc, 'message', '') or exc}")
            except Exception as exc:
                logger.warning("回收站恢复异常 item=%s", item_id, exc_info=True)
                failures.append(f"条目 {item_id}：恢复异常")
        if restored and not failures:
            return True, f"已恢复 {restored} 项到原位置"
        if restored:
            return False, f"部分恢复：成功 {restored} 项，失败 {len(failures)} 项（{'；'.join(failures[:2])}）"
        return False, "；".join(failures[:2]) or "恢复失败，请到回收站手动处理"

    # ------------------------------------------------------------------
    # 修改类补偿（改前快照 + 白名单字段回写）
    # ------------------------------------------------------------------

    # 定时任务可恢复字段：与 UpdateScheduledTaskTool 的改前快照对齐
    _SCHEDULE_RESTORABLE_FIELDS = (
        "name",
        "prompt",
        "cron_expression",
        "cron_humanized",
        "enabled",
        "next_run_at",
    )

    def _undo_schedule_task_update(self, entry: AgentUndoEntry):
        from internal.model.schedule_task import ScheduleTask

        task = (
            self.db.session.query(ScheduleTask)
            .filter(
                ScheduleTask.id == entry.target_id,
                ScheduleTask.account_id == entry.account_id,
            )
            .first()
        )
        if task is None:
            return False, "任务已不存在，无法恢复"
        updates = {
            key: value
            for key, value in (entry.before_snapshot or {}).items()
            if key in self._SCHEDULE_RESTORABLE_FIELDS
        }
        if "next_run_at" in updates:
            raw = str(updates["next_run_at"] or "").strip()
            try:
                updates["next_run_at"] = datetime.fromisoformat(raw) if raw else None
            except ValueError:
                updates["next_run_at"] = None
        if not updates:
            return True, "没有需要恢复的字段"
        self.update(task, **updates)
        return True, f"已恢复定时任务「{getattr(task, 'name', '')}」的修改前设置"

    def _undo_account_update(self, entry: AgentUndoEntry):
        """账号侧修改的恢复：主题（account_setting）与昵称/头像（account）。"""
        snapshot = entry.before_snapshot or {}
        if entry.target_type == "account_setting":
            from internal.model.account_setting import AccountSetting

            row = (
                self.db.session.query(AccountSetting)
                .filter(AccountSetting.account_id == entry.account_id)
                .first()
            )
            if row is None:
                return False, "账号设置不存在，无法恢复"
            updates = {
                key: value for key, value in snapshot.items() if key in ("theme",)
            }
            if not updates:
                return True, "没有需要恢复的字段"
            self.update(row, **updates)
            return True, "已恢复主题设置"
        if entry.target_type == "account_profile":
            from internal.model.account import Account

            account = (
                self.db.session.query(Account)
                .filter(Account.id == entry.account_id)
                .first()
            )
            if account is None:
                return False, "账号不存在，无法恢复"
            updates = {
                key: value
                for key, value in snapshot.items()
                if key in ("name", "avatar")
            }
            if not updates:
                return True, "没有需要恢复的字段"
            self.update(account, **updates)
            return True, "已恢复昵称/头像"
        return False, "未知的修改目标，无法恢复"

    _HANDLERS = {
        "schedule_reenable": _undo_schedule_reenable,
        "schedule_retry": _undo_schedule_reenable,
        "recycle_delete": _undo_recycle_delete,
        "recycle_delete_batch": _undo_recycle_delete_batch,
        "schedule_task_update": _undo_schedule_task_update,
        "account_update": _undo_account_update,
    }
