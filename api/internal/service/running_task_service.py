"""会话级运行任务聚合（右上角任务坞的唯一后端入口）。

数据源只读既有权威结构，不新建平行表：

- 主任务：``ChatRunService`` 的活动 run（Redis zset + status）
- 子代理：``TaskSessionService`` 的 task_session 持久投影
- 待审批：``ToolConfirmationService`` 的 pending 确认
- 终端后台任务：由前端从既有 ``agent_progress`` 载荷合并（worker 没有列表端点，
  后端不重复扫描消息；终止/挂起通过本服务代理到 worker）

挂起语义：
- 主任务/子代理是**协作式暂停**（Redis 标记，执行循环在检查点等待），不是冻结线程；
- 终端是**进程级暂停**（worker SIGSTOP/NtSuspendProcess），不支持时返回 unsupported。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from injector import inject
from redis import Redis

from internal.service.assistant_agent_service import AssistantAgentService
from internal.service.chat_run_service import (
    ACTIVE_RUNS_KEY,
    TERMINAL_STATUSES,
    ChatRunService,
)
from internal.service.task_session_service import TaskSessionService
from internal.service.tool_confirmation_service import ToolConfirmationService
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

PAUSE_KEY_PREFIX = "assistant:task:pause:"
PAUSE_TTL_SECONDS = 6 * 60 * 60

KIND_CHAT_RUN = "chat_run"
KIND_SUBTASK = "subtask"
KIND_TERMINAL = "terminal"
KIND_CONFIRMATION = "confirmation"


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    return str(value or "")


def _timestamp(value: Any) -> int:
    """把 ISO 时间串转成秒级时间戳；无法解析返回 0。"""
    raw = str(value or "").strip()
    if not raw:
        return 0
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp())
    except Exception:
        return 0


def is_scope_paused(scope: str) -> bool:
    """协作式暂停标记的唯一读取入口（Agent/协调器也走这里，禁止各读各的 key）。"""
    scope = str(scope or "").strip()
    if not scope:
        return False
    try:
        from internal.extension.redis_extension import redis_client

        return bool(redis_client.exists(f"{PAUSE_KEY_PREFIX}{scope}"))
    except Exception:
        return False


def set_scope_paused(scope: str, paused: bool) -> bool:
    """协作式暂停标记的唯一写入入口。"""
    scope = str(scope or "").strip()
    if not scope:
        return False
    key = f"{PAUSE_KEY_PREFIX}{scope}"
    try:
        from internal.extension.redis_extension import redis_client

        if paused:
            redis_client.setex(key, PAUSE_TTL_SECONDS, "1")
        else:
            redis_client.delete(key)
        return True
    except Exception:
        logger.warning("更新暂停标记失败 scope=%s", scope, exc_info=True)
        return False


@inject
@dataclass
class RunningTaskService(BaseService):
    """会话内主任务/子任务/待审批的聚合与挂起、终止操作。"""

    db: SQLAlchemy
    redis_client: Redis
    chat_run_service: ChatRunService
    task_session_service: TaskSessionService
    tool_confirmation_service: ToolConfirmationService

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def list_for_conversation(self, account, conversation_id: str) -> dict:
        conversation_id = str(conversation_id or "").strip()
        if not conversation_id:
            return {"items": []}

        items: list[dict] = []
        items.extend(self._chat_runs(account, conversation_id))
        items.extend(self._subtasks(conversation_id))
        items.extend(self._terminals(account, conversation_id))
        items.extend(self._confirmations(account, conversation_id))
        items.sort(key=lambda item: (item.get("started_at") or 0), reverse=True)
        return {"items": items}

    def _chat_runs(self, account, conversation_id: str) -> list[dict]:
        try:
            raw_ids = self.redis_client.zrange(ACTIVE_RUNS_KEY, 0, -1) or []
        except Exception:
            logger.warning("读取活动 run 列表失败", exc_info=True)
            return []

        items: list[dict] = []
        for raw in raw_ids:
            run_id = _text(raw)
            if not run_id:
                continue
            status = self.chat_run_service.get_for_account(run_id, account.id)
            if not status:
                continue
            if str(status.get("conversation_id") or "") != conversation_id:
                continue
            run_status = str(status.get("status") or "")
            if run_status in TERMINAL_STATUSES:
                continue
            message_id = str(status.get("message_id") or "")
            paused = self.is_paused(message_id) if message_id else False
            items.append(
                {
                    "id": run_id,
                    "kind": KIND_CHAT_RUN,
                    "title": str(status.get("answer_preview") or "").strip()
                    or "主任务",
                    "status": "suspended" if paused else run_status or "running",
                    "started_at": _timestamp(status.get("started_at"))
                    or _timestamp(status.get("created_at")),
                    "conversation_id": conversation_id,
                    "message_id": message_id,
                    "parent_id": "",
                    "suspendable": bool(message_id) and not paused,
                    "resumable": paused,
                    "cancellable": True,
                    "detail": {
                        "run_id": run_id,
                        "cancel_requested": bool(status.get("cancel_requested")),
                    },
                }
            )
        return items

    def _subtasks(self, conversation_id: str) -> list[dict]:
        try:
            tasks = self.task_session_service.list_tasks(UUID(conversation_id))
        except Exception:
            logger.warning("读取子任务列表失败 conversation=%s", conversation_id, exc_info=True)
            return []

        items: list[dict] = []
        for task in tasks:
            status = str(task.get("status") or "")
            if status not in ("pending", "running"):
                continue
            task_id = str(task.get("id") or "")
            parent_id = str(task.get("task_id") or "")  # 主任务 message_id
            paused = self.is_paused(f"{parent_id}:{task_id}") if parent_id else False
            items.append(
                {
                    "id": task_id,
                    "kind": KIND_SUBTASK,
                    "title": str(task.get("agent_name") or "").strip()
                    or str(task.get("summary") or "").strip()
                    or "子代理",
                    "status": "suspended" if paused else status,
                    "started_at": _timestamp(task.get("created_at")),
                    "conversation_id": conversation_id,
                    "message_id": parent_id,
                    "parent_id": parent_id,
                    "suspendable": bool(parent_id) and not paused,
                    "resumable": paused,
                    "cancellable": True,
                    "detail": {
                        "task_id": task.get("task_id"),
                        "agent_id": task.get("agent_id"),
                        "summary": task.get("summary"),
                    },
                }
            )
        return items

    def _terminals(self, account, conversation_id: str) -> list[dict]:
        """终端后台任务：扫描既有进度载荷，按 task_id 取最新一条并用 worker 刷新。

        worker 没有「列出全部后台任务」端点，这里只做会话内聚合；刷新失败（设备离线）
        时回退到消息里的最后已知状态，不伪造运行态。
        """
        from sqlalchemy import desc

        from internal.model import MessageAgentThought

        try:
            rows = (
                self.db.session.query(MessageAgentThought)
                .filter(
                    MessageAgentThought.conversation_id == UUID(conversation_id),
                    MessageAgentThought.event == "agent_progress",
                )
                .order_by(desc(MessageAgentThought.created_at))
                .limit(200)
                .all()
            )
        except Exception:
            logger.warning("扫描终端任务失败 conversation=%s", conversation_id, exc_info=True)
            return []

        latest: dict[str, dict] = {}
        for row in rows:
            payload = getattr(row, "tool_input", None) or {}
            progress = payload.get("progress") if isinstance(payload, dict) else None
            if not isinstance(progress, dict):
                continue
            task_id = str(progress.get("task_id") or "").strip()
            if not progress.get("background") or not task_id or task_id in latest:
                continue
            latest[task_id] = progress

        items: list[dict] = []
        for task_id, progress in latest.items():
            status = str(progress.get("status") or "")
            if status not in ("running", "suspended", "killing"):
                continue
            try:
                live = AssistantAgentService.get_background_task_status(account, task_id)
            except Exception:
                live = {}
            live_progress = (live or {}).get("progress") or {}
            effective = {**progress, **live_progress} if isinstance(live_progress, dict) else progress
            live_status = str(effective.get("status") or status)
            if live_status not in ("running", "suspended"):
                continue
            paused = live_status == "suspended"
            items.append(
                {
                    "id": task_id,
                    "kind": KIND_TERMINAL,
                    "title": str(effective.get("command") or "").strip() or "终端任务",
                    "status": live_status,
                    "started_at": _timestamp(effective.get("started_at")),
                    "conversation_id": conversation_id,
                    "message_id": "",
                    "parent_id": "",
                    "suspendable": not paused,
                    "resumable": paused,
                    "cancellable": True,
                    "detail": {
                        "task_id": task_id,
                        "cwd": str(effective.get("cwd") or ""),
                        "shell": str(effective.get("shell") or ""),
                        "output_preview": str(effective.get("output_preview") or ""),
                    },
                }
            )
        return items

    def _confirmations(self, account, conversation_id: str) -> list[dict]:
        try:
            rows, _ = self.tool_confirmation_service.list_confirmations(
                account, status="pending", current_page=1, page_size=50
            )
        except Exception:
            logger.warning("读取待审批任务失败", exc_info=True)
            return []

        items: list[dict] = []
        for row in rows:
            if str(getattr(row, "conversation_id", "") or "") != conversation_id:
                continue
            items.append(
                {
                    "id": str(getattr(row, "id", "") or ""),
                    "kind": KIND_CONFIRMATION,
                    "title": str(getattr(row, "tool_name", "") or "").strip() or "待审批",
                    "status": "waiting_person",
                    "started_at": _timestamp(getattr(row, "created_at", "")),
                    "conversation_id": conversation_id,
                    "message_id": str(getattr(row, "message_id", "") or ""),
                    "parent_id": "",
                    "suspendable": False,
                    "resumable": False,
                    "cancellable": False,
                    "detail": {
                        "confirmation_id": str(getattr(row, "id", "") or ""),
                        "risk_level": str(getattr(row, "risk_level", "") or ""),
                    },
                }
            )
        return items

    # ------------------------------------------------------------------
    # 挂起 / 恢复 / 终止
    # ------------------------------------------------------------------
    def is_paused(self, scope: str) -> bool:
        return is_scope_paused(scope)

    def set_paused(self, scope: str, paused: bool) -> bool:
        return set_scope_paused(scope, paused)

    def suspend(self, account, conversation_id: str, kind: str, task_id: str) -> dict:
        kind = str(kind or "").strip()
        task_id = str(task_id or "").strip()
        if kind == KIND_CHAT_RUN:
            status = self.chat_run_service.get_for_account(task_id, account.id)
            if not status:
                return {"ok": False, "error": "任务不存在或已结束"}
            message_id = str(status.get("message_id") or "")
            if not message_id:
                return {"ok": False, "error": "任务尚未开始，无法挂起"}
            self.set_paused(message_id, True)
            return {"ok": True, "status": "suspended"}
        if kind == KIND_SUBTASK:
            task = self._find_subtask(conversation_id, task_id)
            if not task:
                return {"ok": False, "error": "子任务不存在"}
            parent_id = str(task.get("task_id") or "")
            self.set_paused(f"{parent_id}:{task_id}", True)
            return {"ok": True, "status": "suspended"}
        if kind == KIND_TERMINAL:
            return self._worker_action(account, "/exec_pause", task_id)
        return {"ok": False, "error": f"不支持挂起类型: {kind}"}

    def resume(self, account, conversation_id: str, kind: str, task_id: str) -> dict:
        kind = str(kind or "").strip()
        task_id = str(task_id or "").strip()
        if kind == KIND_CHAT_RUN:
            status = self.chat_run_service.get_for_account(task_id, account.id)
            if not status:
                return {"ok": False, "error": "任务不存在或已结束"}
            message_id = str(status.get("message_id") or "")
            if not message_id:
                return {"ok": False, "error": "任务尚未开始"}
            self.set_paused(message_id, False)
            return {"ok": True, "status": "running"}
        if kind == KIND_SUBTASK:
            task = self._find_subtask(conversation_id, task_id)
            if not task:
                return {"ok": False, "error": "子任务不存在"}
            parent_id = str(task.get("task_id") or "")
            self.set_paused(f"{parent_id}:{task_id}", False)
            return {"ok": True, "status": "running"}
        if kind == KIND_TERMINAL:
            return self._worker_action(account, "/exec_resume", task_id)
        return {"ok": False, "error": f"不支持恢复类型: {kind}"}

    def cancel(self, account, conversation_id: str, kind: str, task_id: str) -> dict:
        kind = str(kind or "").strip()
        task_id = str(task_id or "").strip()
        if kind == KIND_CHAT_RUN:
            status = self.chat_run_service.get_for_account(task_id, account.id)
            if not status:
                return {"ok": False, "error": "任务不存在或已结束"}
            message_id = str(status.get("message_id") or "")
            self.chat_run_service.request_cancel(task_id)
            if message_id:
                try:
                    AssistantAgentService.stop_chat(UUID(message_id), account)
                except Exception:
                    logger.warning("停止主任务失败 message=%s", message_id, exc_info=True)
            return {"ok": True, "status": "cancelling"}
        if kind == KIND_SUBTASK:
            task = self._find_subtask(conversation_id, task_id)
            if not task:
                return {"ok": False, "error": "子任务不存在"}
            parent_id = str(task.get("task_id") or "")
            self.set_paused(f"{parent_id}:{task_id}", False)
            # 子任务没有独立执行句柄：取消整轮并在本波结束生效（与现有 /subtasks/cancel 一致）
            try:
                from internal.service.subtask_registry_service import SubtaskRegistryService

                registry = SubtaskRegistryService()
                cancelled = registry.cancel(parent_id) if parent_id else False
            except Exception:
                logger.warning("取消子任务失败 task=%s", task_id, exc_info=True)
                cancelled = False
            return {"ok": True, "status": "cancelling", "cancelled": bool(cancelled)}
        if kind == KIND_TERMINAL:
            return self._worker_action(account, "/exec_kill", task_id)
        return {"ok": False, "error": f"不支持终止类型: {kind}"}

    def _find_subtask(self, conversation_id: str, task_id: str) -> dict | None:
        try:
            tasks = self.task_session_service.list_tasks(UUID(conversation_id))
        except Exception:
            return None
        for task in tasks:
            if str(task.get("id") or "") == task_id:
                return task
        return None

    @staticmethod
    def _worker_action(account, purpose: str, task_id: str) -> dict:
        if not task_id:
            return {"ok": False, "error": "task_id 不能为空"}
        from internal.core.tools.builtin_tools.providers.worker_client import call_host_worker

        try:
            result = call_host_worker(
                {"task_id": task_id, "requester": str(account.id)},
                purpose=purpose,
                error_prefix="操作后台终端失败",
                timeout=30,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc) or "设备离线或后台终端不可用"}
        if not isinstance(result, dict):
            return {"ok": False, "error": "设备返回格式异常"}
        if not result.get("ok"):
            return {"ok": False, "error": str(result.get("error") or "操作失败")}
        return {"ok": True, "status": str(result.get("status") or "")}
