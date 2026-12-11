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

# 终端任务「陈旧」判定：设备不可达且满足任一条件即自动收口，避免任务坞永久
# 显示「运行中」却既查不到也停不掉（2026-12-10 用户实测：worker 挂掉后
# robocopy 终端卡一直挂在任务坞，点终止报 ECONNREFUSED，没有任何办法清掉）。
TERMINAL_STALE_SECONDS = 15 * 60
# 本地收口的去重锁（同一 task_id 60s 内只补写一次终态，避免轮询反复写库）
TERMINAL_CLOSE_LOCK_PREFIX = "assistant:terminal:closed:"
TERMINAL_CLOSE_LOCK_TTL = 120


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


def _duration_seconds(started_at: Any, ended_at: Any) -> int:
    """任务耗时（终态取 ended_at，运行中按当前时间）；解析失败返回 0。"""
    start = _timestamp(started_at)
    if not start:
        return 0
    end = _timestamp(ended_at) or int(datetime.now(UTC).timestamp())
    return max(0, end - start)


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
        items.extend(self._subagent_agents(conversation_id))
        items.extend(self._terminals(account, conversation_id))
        items.extend(self._confirmations(account, conversation_id))
        items.sort(key=lambda item: (item.get("started_at") or 0), reverse=True)
        return {"items": items}

    def _chat_runs(self, account, conversation_id: str) -> list[dict]:
        return self._active_runs(account, conversation_id=conversation_id)

    def _message_finished(self, message_id: str) -> bool:
        """消息是否已终态（答案已落库 / 用户停止）。

        streaming 的 partial 不落库（见 user_progress 约定），所以 answer 非空
        等价于本轮已收口；任何异常一律按「未结束」处理，宁可多显示一个任务，
        也不误停正在执行的长任务。
        """
        try:
            from internal.model import Message

            row = (
                self.db.session.query(Message.status, Message.answer, Message.latency)
                .filter(Message.id == UUID(message_id))
                .one_or_none()
            )
        except Exception:
            return False
        if row is None:
            return False
        status, answer, latency = row
        if str(status or "") == "stop":
            return True
        try:
            return bool(str(answer or "").strip()) or float(latency or 0) > 0
        except (TypeError, ValueError):
            return bool(str(answer or "").strip())

    def _active_runs(self, account, *, conversation_id: str | None = None) -> list[dict]:
        """账号的活跃 run；传 conversation_id 时只取该会话（跨会话聚合共用）。"""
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
            run_conversation_id = str(status.get("conversation_id") or "")
            if conversation_id is not None and run_conversation_id != conversation_id:
                continue
            run_status = str(status.get("status") or "")
            if run_status in TERMINAL_STATUSES:
                continue
            message_id = str(status.get("message_id") or "")
            # 自愈：worker 被重启/杀死后 run 会停在 running（只能等 30 分钟僵尸清理），
            # 表现为组件一直显示「忙碌」。消息已终态（答案已落库或标记 stop）即说明
            # 本轮已结束：顺手收口，不再把它算作运行中任务。
            if message_id and self._message_finished(message_id):
                try:
                    finish = getattr(self.chat_run_service, "finish", None)
                    if callable(finish):
                        finish(run_id, "completed", error="")
                except Exception:
                    logger.debug(
                        "收口僵尸 run 失败 run_id=%s", run_id, exc_info=True
                    )
                continue
            paused = self.is_paused(message_id) if message_id else False
            stalled = bool(status.get("stalled")) and not paused
            items.append(
                {
                    "id": run_id,
                    "kind": KIND_CHAT_RUN,
                    "title": str(status.get("answer_preview") or "").strip()
                    or "主任务",
                    "status": (
                        "stalled"
                        if stalled
                        else ("suspended" if paused else run_status or "running")
                    ),
                    "started_at": _timestamp(status.get("started_at"))
                    or _timestamp(status.get("created_at")),
                    "conversation_id": run_conversation_id,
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

    def list_for_account(self, account) -> dict:
        """账号级运行任务聚合（桌面组件收起态状态栏 / 悬停列表）。

        与 `list_for_conversation` 同一数据源（活动 run + 子任务），但**跨会话**
        汇总：每个会话取最新一条任务作为「当前在跑什么」，并带上会话名与任务数。
        只读，不写任何状态；终端/待审批不参与（它们不是「会话在跑的任务」）。
        """
        runs = self._active_runs(account)
        by_conversation: dict[str, list[dict]] = {}
        for item in runs:
            conversation_id = str(item.get("conversation_id") or "")
            # 兼容「任务在 agent_start 之前卡住」：run 状态里 conversation_id 为空
            # （queued 阶段还没解析会话），但 message_id 可能已有——用 message 反查。
            # 不补这一步，这类任务在收起态悬停列表里直接消失，用户点了也回不到会话
            # （2026-11-21 实测：17:05 的精剪任务正是此形态）。
            if not conversation_id:
                message_id = str(item.get("message_id") or "")
                if message_id:
                    try:
                        from internal.model import Message

                        row = (
                            self.db.session.query(Message.conversation_id)
                            .filter(Message.id == UUID(message_id))
                            .one_or_none()
                        )
                        if row is not None:
                            conversation_id = str(row[0] or "")
                            item["conversation_id"] = conversation_id
                    except (TypeError, ValueError):
                        conversation_id = ""
                    except Exception:
                        logger.debug(
                            "反查 message 会话失败 message_id=%s", message_id, exc_info=True
                        )
            if not conversation_id:
                continue
            by_conversation.setdefault(conversation_id, []).append(item)

        # 主代理工具派发的子代理：主 run 已结束、子代理仍在跑（或等人确认）时，
        # 收起态任务坞也必须能看到（否则用户以为没在干活）。
        try:
            from internal.service.subagent_control_service import SubagentControlService

            for snap in SubagentControlService().list_for_account(account.id):
                agent_conversation_id = str(
                    (snap.get("context") or {}).get("conversation_id") or ""
                )
                if not agent_conversation_id:
                    continue
                bucket = by_conversation.setdefault(agent_conversation_id, [])
                bucket.append(
                    {
                        "id": str(snap.get("id") or ""),
                        "kind": KIND_SUBTASK,
                        "title": str(snap.get("name") or "").strip() or "子代理",
                        "status": (
                            "suspended"
                            if str(snap.get("status") or "") == "needs_attention"
                            else "running"
                        ),
                        "started_at": snap.get("started_at") or 0,
                        "conversation_id": agent_conversation_id,
                        "detail": {
                            "source": "agent_control",
                            "subagent_id": str(snap.get("id") or ""),
                        },
                    }
                )
        except Exception:
            logger.debug("账号级子代理聚合失败", exc_info=True)

        titles: dict[str, str] = {}
        if by_conversation:
            try:
                from internal.model import Conversation

                # 脏 conversation_id（非 UUID）不应打挂整个状态栏：跳过即可。
                conversation_uuids = []
                for conversation_id in by_conversation:
                    try:
                        conversation_uuids.append(UUID(conversation_id))
                    except (TypeError, ValueError):
                        continue
                rows = (
                    self.db.session.query(Conversation.id, Conversation.name)
                    .filter(Conversation.id.in_(conversation_uuids))
                    .all()
                )
                titles = {str(row.id): str(row.name or "") for row in rows}
            except Exception:
                # 标题只是展示增强，读不到就让前端兜底「未命名会话」，不影响任务聚合。
                logger.debug("读取运行任务会话标题失败", exc_info=True)

        sessions: list[dict] = []
        for conversation_id, items in by_conversation.items():
            items.sort(key=lambda item: item.get("started_at") or 0, reverse=True)
            latest = items[0]
            subtasks = [
                task
                for task in self._subtasks(conversation_id)
                if str(task.get("status") or "") in ("pending", "running")
            ]
            task_count = len(items) + len(subtasks)
            sessions.append(
                {
                    "conversation_id": conversation_id,
                    "title": titles.get(conversation_id, ""),
                    "task": str(latest.get("title") or "").strip() or "主任务",
                    "status": str(latest.get("status") or "running"),
                    "started_at": int(latest.get("started_at") or 0),
                    "task_count": task_count,
                }
            )

        sessions.sort(key=lambda item: item["started_at"], reverse=True)
        return {
            "sessions": sessions,
            "running_conversation_count": len(sessions),
            "running_task_count": sum(int(item["task_count"]) for item in sessions),
        }

    def _subtasks(self, conversation_id: str) -> list[dict]:
        try:
            tasks = self.task_session_service.list_tasks(UUID(conversation_id))
        except Exception:
            logger.warning("读取子任务列表失败 conversation=%s", conversation_id, exc_info=True)
            return []
        if not tasks:
            return []

        # 只展示最近一轮主消息的子代理：历史轮次不占任务坞；本轮包含终态——
        # 子代理完成后不再从坞里凭空消失，可展开结果/进入子会话（ZCode 式胶囊）。
        latest_parent = ""
        for task in reversed(tasks):
            latest_parent = str(task.get("parent_message_id") or "")
            if latest_parent:
                break
        recent = [
            task
            for task in tasks
            if str(task.get("parent_message_id") or "") == latest_parent
        ][-10:]

        # 活跃度事实来自 SubtaskRegistry（执行态权威）：它记录最后一次真实进展
        # （模型请求/工具开始结束），比 DB 的 created_at 更能区分「在跑」与「卡住」。
        # 这里只用于**展示** stalled 提醒，绝不据此终止任务（ZCode 同语义：
        # 无进展只提醒主代理，停不停由主代理/用户决定）。
        live_snapshots: dict[str, dict] = {}
        if latest_parent:
            try:
                from internal.service.subtask_registry_service import SubtaskRegistryService

                snapshot = SubtaskRegistryService().snapshot(latest_parent)
                for item in (snapshot or {}).get("items") or []:
                    if isinstance(item, dict) and item.get("task_id"):
                        live_snapshots[str(item["task_id"])] = item
            except Exception:
                logger.debug("读取子任务活跃快照失败（仅影响停滞提示）", exc_info=True)

        items: list[dict] = []
        for task in recent:
            status = str(task.get("status") or "")
            active = status in ("pending", "running")
            task_id = str(task.get("id") or "")
            parent_id = str(task.get("parent_message_id") or "")  # 主任务 message_id
            paused = self.is_paused(f"{parent_id}:{task_id}") if parent_id and active else False
            payload = task.get("result_payload") or {}
            result_preview = ""
            if isinstance(payload, dict):
                result_preview = str(payload.get("answer") or "").strip()
            live = live_snapshots.get(str(task.get("task_id") or "")) or {}
            stalled = bool(active and live.get("stall_warning"))
            display_status = (
                "stalled" if stalled else ("suspended" if paused else status or "pending")
            )
            items.append(
                {
                    "id": task_id,
                    "kind": KIND_SUBTASK,
                    "title": str(task.get("agent_name") or "").strip()
                    or str(task.get("summary") or "").strip()
                    or "子代理",
                    "status": display_status,
                    "started_at": _timestamp(task.get("created_at")),
                    "conversation_id": conversation_id,
                    "message_id": parent_id,
                    "parent_id": parent_id,
                    "suspendable": bool(parent_id) and active and not paused,
                    "resumable": paused,
                    "cancellable": active,
                    "detail": {
                        "task_id": task.get("task_id"),
                        "agent_id": task.get("agent_id"),
                        "summary": task.get("summary"),
                        "result_preview": result_preview[:500],
                        "child_conversation_id": task.get("child_conversation_id"),
                        "ended_at": task.get("ended_at"),
                        "duration_seconds": _duration_seconds(
                            task.get("created_at"), task.get("ended_at")
                        ),
                        "last_activity_at": live.get("last_activity_at"),
                        "stall_warning": stalled,
                    },
                }
            )
        return items

    # -- 主代理工具派发的子代理 ------------------------------------------
    _SUBAGENT_STATUS_MAP = {
        "accepted": "pending",
        "queued": "pending",
        "running": "running",
        "idle": "running",
        "completed": "completed",
        "interrupted": "cancelled",
        "failed": "failed",
        "needs_attention": "suspended",
    }

    def _subagent_agents(self, conversation_id: str) -> list[dict]:
        """SubagentControlService 名册（spawn_subagent 派发的子代理）。

        与 multi_agent 的 `_subtasks` 并列：那是编排器按计划拆的子任务，
        这是主代理在对话中主动派单的子代理；两者对用户都是「子代理」，
        任务坞按 kind 区分图标/文案，不合并数据结构。
        """
        try:
            from internal.service.subagent_control_service import SubagentControlService

            rows = SubagentControlService().list(conversation_id)
        except Exception:
            # Redis 抖动时名册会静默消失（用户以为子代理没在跑）；升为 warning
            # 便于排查，但绝不因为读失败影响主任务条目。
            logger.warning(
                "读取子代理名册失败 conversation=%s", conversation_id, exc_info=True
            )
            return []
        if not rows:
            return []
        items: list[dict] = []
        for snap in rows[-10:]:
            raw_status = str(snap.get("status") or "")
            status = self._SUBAGENT_STATUS_MAP.get(raw_status, raw_status or "pending")
            # 无进展提醒：与编排器子任务的 stalled 语义一致，只是提示不终止；
            # 超过自愈阈值后 SubagentControlService 会转 interrupted，自然消失。
            stalled = bool(snap.get("stalled")) and status == "running"
            if stalled:
                status = "stalled"
            active = status in ("pending", "running", "stalled")
            attention = snap.get("attention") or {}
            items.append(
                {
                    "id": str(snap.get("id") or ""),
                    # 与编排器子任务共用 subtask 语义：用户眼里都是「子代理」，
                    # 前端任务坞的终态展开/终止/继续逻辑直接复用
                    "kind": KIND_SUBTASK,
                    "title": str(snap.get("name") or "").strip() or "子代理",
                    "status": status,
                    "started_at": snap.get("started_at") or 0,
                    "conversation_id": conversation_id,
                    "message_id": str((snap.get("context") or {}).get("message_id") or ""),
                    "parent_id": "",
                    "suspendable": False,
                    "resumable": status == "suspended",
                    "cancellable": active or status == "suspended",
                    "detail": {
                        "source": "agent_control",
                        "subagent_id": str(snap.get("id") or ""),
                        "summary": snap.get("summary") or "",
                        "error": snap.get("error") or "",
                        "attention": attention,
                        "confirmation_id": str(attention.get("confirmation_id") or ""),
                        "tool": str(attention.get("tool") or ""),
                        "last_activity_at": snap.get("last_activity_at") or 0,
                        "finished_at": snap.get("finished_at") or 0,
                        "revision": snap.get("revision") or 0,
                        "stall_warning": stalled,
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
                # position 作为 tiebreaker 是必须的：同一任务的多条进度常常
                # 落在同一秒（running 与终态 error 同秒写入），只按 created_at
                # 排序时选哪条**不确定**——实测会选中 running，导致任务坞永久
                # 显示「运行中」而其实早已失败（2026-12-10 用户实测）。
                .order_by(desc(MessageAgentThought.created_at), desc(MessageAgentThought.position))
                .limit(200)
                .all()
            )
        except Exception:
            logger.warning("扫描终端任务失败 conversation=%s", conversation_id, exc_info=True)
            return []

        latest: dict[str, dict] = {}
        message_by_task: dict[str, str] = {}
        for row in rows:
            payload = getattr(row, "tool_input", None) or {}
            progress = payload.get("progress") if isinstance(payload, dict) else None
            if not isinstance(progress, dict):
                continue
            task_id = str(progress.get("task_id") or "").strip()
            if not progress.get("background") or not task_id or task_id in latest:
                continue
            latest[task_id] = progress
            message_by_task[task_id] = str(getattr(row, "message_id", "") or "")

        items: list[dict] = []
        for task_id, progress in latest.items():
            status = str(progress.get("status") or "")
            if status not in ("running", "suspended", "killing"):
                continue
            live_unreachable = False
            live_missing = False
            try:
                live = AssistantAgentService.get_background_task_status(account, task_id)
                if isinstance(live, dict) and not live.get("ok"):
                    # worker 可达但明确说没有这个任务（已完成/已过期/被清理）：
                    # 终态已经无从取得，按结束处理，不留运行中残影。
                    live_missing = True
            except Exception:
                live = {}
                live_unreachable = True
            live_progress = (live or {}).get("progress") or {}
            effective = {**progress, **live_progress} if isinstance(live_progress, dict) else progress
            live_status = str(effective.get("status") or status)
            if live_status not in ("running", "suspended"):
                continue
            if live_missing or (live_unreachable and self._terminal_is_stale(conversation_id, progress)):
                # 设备不可达 + 无活跃 run（或任务本身远超陈旧阈值）：
                # 这个终端任务实际上已经无从查询/停止了。**不能继续显示运行中**，
                # 否则用户既看不到结果也点不动终止（2026-12-10 实测症状）。
                self._close_terminal_progress(
                    conversation_id,
                    task_id,
                    message_id=message_by_task.get(task_id, ""),
                    summary=(
                        "本机终端任务已不存在（可能已完成或被清理），已标记结束"
                        if live_missing
                        else "设备已断开，本机终端任务状态无法确认，已自动标记结束"
                    ),
                )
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
                    "message_id": message_by_task.get(task_id, ""),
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
            parent_id = str(task.get("parent_message_id") or "")
            if not parent_id:
                return {"ok": False, "error": "子任务缺少所属主任务，无法挂起"}
            if self._active_run_for_message(account, conversation_id, parent_id) is None:
                # owner 已结束：执行进程早已不在，挂起只会制造「假暂停」——
                # 直接把僵尸收敛为终态并明确告知（2026-11-15 实测诉求）。
                self._finish_subtask(
                    conversation_id,
                    parent_id,
                    task,
                    status="failed",
                    reason="所属主任务已结束，子任务未收尾（自动收敛）",
                )
                return {"ok": False, "error": "任务已结束，无法挂起（已自动收尾）"}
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
                return self._resume_control_subagent(task_id)
            parent_id = str(task.get("parent_message_id") or "")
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
                # 主代理工具派发的子代理（SubagentControlService 名册）
                return self._cancel_control_subagent(task_id)
            parent_id = str(task.get("parent_message_id") or "")
            if not parent_id:
                return {"ok": False, "error": "子任务缺少所属主任务，无法终止"}
            self.set_paused(f"{parent_id}:{task_id}", False)
            # 只取消该子任务（ZCode TaskStop 语义），不终止主 turn/其它子代理。
            # 跨进程：API 进程写 Redis 标记，执行进程在事件回调里带节流读取。
            try:
                from internal.service.subtask_registry_service import SubtaskRegistryService

                SubtaskRegistryService().request_task_cancel(
                    parent_id, str(task.get("task_id") or "")
                )
            except Exception:
                logger.warning("请求子任务取消失败 task=%s", task_id, exc_info=True)
            # 立即落终态：不等执行线程自然退出，任务坞下一次轮询即消失；
            # 执行侧读到标记后也会把该任务收为 cancelled（幂等）。
            self._finish_subtask(
                conversation_id,
                parent_id,
                task,
                status="cancelled",
                reason="用户终止子代理",
            )
            return {"ok": True, "status": "cancelled"}
        if kind == KIND_TERMINAL:
            result = self._worker_action(account, "/exec_kill", task_id)
            if result.get("ok"):
                return result
            # 设备不可达（worker 崩溃/离线）：这个任务已经没法真正 kill 了，
            # 但**必须让用户能把它清掉**——否则任务坞永久卡一条「运行中」，
            # 点终止只会反复报 ECONNREFUSED（2026-12-10 实测）。
            self._close_terminal_progress(
                conversation_id,
                task_id,
                message_id="",
                summary="设备未响应，无法确认终端任务状态；已在本地标记为已结束",
            )
            return {
                "ok": True,
                "status": "cancelled",
                "note": "设备未响应，已在本地结束该任务",
            }
        return {"ok": False, "error": f"不支持终止类型: {kind}"}

    def _cancel_control_subagent(self, task_id: str) -> dict:
        """终止主代理派发的子代理（不影响主 run 与其他子代理）。"""
        try:
            from internal.service.subagent_control_service import SubagentControlService

            result = SubagentControlService().cancel(task_id)
        except Exception:
            logger.warning("终止子代理失败 id=%s", task_id, exc_info=True)
            return {"ok": False, "error": "终止子代理失败"}
        if not result.get("ok"):
            return {"ok": False, "error": str(result.get("error") or "终止失败")}
        return {"ok": True, "status": str(result.get("status") or "cancelled")}

    def _resume_control_subagent(self, task_id: str) -> dict:
        """恢复等待确认的子代理（不带预授权：仍缺授权会重新挂起等用户确认）。"""
        try:
            from internal.service.subagent_control_service import SubagentControlService

            result = SubagentControlService().resume(task_id)
        except Exception:
            logger.warning("恢复子代理失败 id=%s", task_id, exc_info=True)
            return {"ok": False, "error": "恢复子代理失败"}
        if not result.get("ok"):
            return {"ok": False, "error": str(result.get("error") or "恢复失败")}
        return {"ok": True, "status": str(result.get("status") or "queued")}

    def _find_subtask(self, conversation_id: str, task_id: str) -> dict | None:
        try:
            tasks = self.task_session_service.list_tasks(UUID(conversation_id))
        except Exception:
            return None
        for task in tasks:
            if str(task.get("id") or "") == task_id:
                return task
        return None

    def _active_run_for_message(
        self, account, conversation_id: str, message_id: str
    ) -> dict | None:
        """该主消息是否仍有活跃 run（判断子任务是否还有执行者）。"""
        target = str(message_id or "").strip()
        if not target:
            return None
        for item in self._chat_runs(account, conversation_id):
            if str(item.get("message_id") or "") == target:
                return item
        return None

    def _finish_subtask(
        self,
        conversation_id: str,
        parent_message_id: str,
        task: dict,
        *,
        status: str,
        reason: str,
    ) -> None:
        """把一个子任务落为终态（失败只记日志，不影响接口返回）。"""
        try:
            root_id = UUID(conversation_id)
            parent_id = UUID(parent_message_id)
            task_key = str(task.get("task_id") or "")
            if not task_key:
                return
            if status == "failed":
                self.task_session_service.mark_failed(
                    root_id, parent_id, task_key, reason
                )
            else:
                self.task_session_service.mark_cancelled(
                    root_id, parent_id, task_key, reason
                )
        except Exception:
            logger.warning(
                "子任务终态写入失败 conversation=%s task=%s",
                conversation_id,
                task.get("id"),
                exc_info=True,
            )

    def _terminal_is_stale(self, conversation_id: str, progress: dict) -> bool:
        """设备不可达时，是否该把这条终端任务判定为「已失联」并收口。

        判据（任一成立）：
        - 该会话**已经没有活跃 run**：watcher 随本轮结束而退出，不可能再回投终态；
        - 任务已运行超过 `TERMINAL_STALE_SECONDS`：即便有活跃 run，也远超正常状态
          回投间隔（watcher 最长 15s 一轮），继续显示运行中只会误导。
        """
        try:
            active = self.chat_run_service.get_active_for_conversation(conversation_id)
        except Exception:
            logger.warning("查询活跃 run 失败（按无活跃处理） conv=%s", conversation_id, exc_info=True)
            active = None
        if active is None:
            return True
        started_at = _timestamp(progress.get("started_at"))
        if started_at:
            age = int(datetime.now(UTC).timestamp()) - started_at
            if age > TERMINAL_STALE_SECONDS:
                return True
        return False

    def _close_terminal_progress(
        self,
        conversation_id: str,
        task_id: str,
        *,
        message_id: str,
        summary: str,
    ) -> None:
        """给终端任务补写一条终态进度（幂等）。

        为什么必须补写：任务坞/消息里的终端卡都以「最后一条 agent_progress」为准。
        设备失联后没有执行方再发终态，只能由服务端收口；否则卡永久显示运行中。

        幂等：Redis 短锁 + 「最新一条已是终态」双重判定，轮询反复调用也只写一次。
        """
        task_id = str(task_id or "").strip()
        if not task_id:
            return
        lock_key = f"{TERMINAL_CLOSE_LOCK_PREFIX}{task_id}"
        try:
            if not self.redis_client.set(lock_key, "1", nx=True, ex=TERMINAL_CLOSE_LOCK_TTL):
                return
        except Exception:
            # Redis 不可用时不去重，靠下面的「已是终态」判定兜底
            logger.warning("终端收口锁写入失败 task=%s", task_id, exc_info=True)

        from sqlalchemy import desc

        from internal.model import MessageAgentThought

        try:
            rows = (
                self.db.session.query(MessageAgentThought)
                .filter(
                    MessageAgentThought.conversation_id == UUID(conversation_id),
                    MessageAgentThought.event == "agent_progress",
                )
                # 与 _terminals 同口径：同秒多行时用 position 取最后写入的那条
                .order_by(desc(MessageAgentThought.created_at), desc(MessageAgentThought.position))
                .limit(200)
                .all()
            )
        except Exception:
            logger.warning("终端收口扫描失败 task=%s", task_id, exc_info=True)
            return

        target = None
        for row in rows:
            payload = getattr(row, "tool_input", None) or {}
            progress = payload.get("progress") if isinstance(payload, dict) else None
            if not isinstance(progress, dict):
                continue
            if str(progress.get("task_id") or "").strip() != task_id:
                continue
            target = (row, progress)
            break
        if target is None:
            return

        row, progress = target
        if str(progress.get("status") or "") not in ("running", "suspended", "killing"):
            # 已经是终态：无需重复写
            return

        from sqlalchemy import func

        now_iso = datetime.now(UTC).isoformat()
        closed_progress = {
            **progress,
            "status": "error",
            "reason": "cancelled",
            "summary": summary,
            "finished_at": now_iso,
        }
        try:
            max_position = (
                self.db.session.query(func.max(MessageAgentThought.position))
                .filter(MessageAgentThought.message_id == row.message_id)
                .scalar()
            )
            self.db.session.add(
                MessageAgentThought(
                    app_id=row.app_id,
                    conversation_id=row.conversation_id,
                    message_id=row.message_id,
                    invoke_from=row.invoke_from,
                    created_by=row.created_by,
                    position=int(max_position or 0) + 1,
                    event="agent_progress",
                    thought="",
                    observation="",
                    tool=str(row.tool or ""),
                    tool_input={"progress": closed_progress},
                    message=[],
                    latency=0,
                )
            )
            self.db.session.commit()
            logger.info("终端任务已本地收口 task=%s conv=%s", task_id, conversation_id)
        except Exception:
            self.db.session.rollback()
            logger.warning("终端任务收口写入失败 task=%s", task_id, exc_info=True)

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
