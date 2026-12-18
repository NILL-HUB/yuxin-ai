"""TurnContext 新来源装配（方案 B，2026-12-18）。

把「未完成工作项、临近日程、后台任务/定时任务最近结果、主动式动态、当前会话
工作台草稿」加载为 TurnContext section 候选。本模块只读既有权威服务/模型，
不写业务数据；最终可见性、顺序、截断与丢弃仍由 `TurnContext.build()` 统一决定。

设计约束：
- 所有个人来源仅对 `ConversationProfile.memory_scope == USER_ACCOUNT` 入口开放；
  非用户入口在服务层直接短路，避免无意义的 DB 查询与隐私泄漏；
- 每个来源独立开关、独立字符上限；全局总字符预算按固定顺序消费；
- 单源失败 fail-open，记录 dropped metadata（不含正文）；
- 相关性闸门集中在本模块 `TurnContextSourcePolicy`，禁止在各入口散落
  `if query contains ...`。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import desc

from internal.core.agent.business_time import format_business_datetime
from internal.core.agent.conversation_profiles import (
    MemoryScope,
    get_conversation_profile,
)
from internal.core.agent.turn_context import (
    TURN_CONTEXT_SECTION_TAGS,
    turn_context_section_payload,
)
from internal.model import Conversation, ScheduleTask, TaskSession
from internal.service.global_control_config_service import GlobalControlConfigService
from internal.service.proactive_feed_service import ProactiveFeedService
from internal.service.schedule_task_service import ScheduleTaskService
from internal.service.video_draft_service import VideoDraftService
from internal.service.work_item_service import (
    KIND_CHAT_RUN,
    KIND_SCHEDULE_RUN,
    KIND_TASK_SESSION,
    KIND_TOOL_CONFIRMATION,
    STATE_BLOCKED,
    STATE_FAILED,
    STATE_IDLE,
    STATE_QUEUED,
    STATE_REVIEW,
    STATE_RUNNING,
    STATE_WAITING_PERSON,
    TERMINAL_STATES,
    WORK_ITEM_STATES,
    WorkItemService,
)

logger = logging.getLogger(__name__)

_TRUNCATION_MARKER = "…"

WORK_ITEM_KIND_LABELS = {
    KIND_CHAT_RUN: "对话任务",
    KIND_SCHEDULE_RUN: "定时执行",
    KIND_TASK_SESSION: "子任务",
    KIND_TOOL_CONFIRMATION: "待确认",
}
WORK_ITEM_STATE_LABELS = {
    STATE_QUEUED: "排队中",
    STATE_RUNNING: "进行中",
    STATE_IDLE: "已暂停待继续",
    STATE_WAITING_PERSON: "等待你处理",
    STATE_REVIEW: "待确认",
    STATE_BLOCKED: "受阻",
    STATE_FAILED: "失败待处理",
}
PROACTIVE_KIND_LABELS = {
    "schedule_result": "定时任务结果",
    "task_failed": "任务失败",
    "goal_stalled": "目标停滞",
    "insight": "发现",
    "system": "系统提醒",
}
DRAFT_STATUS_LABELS = {
    "draft": "草稿",
    "rendering": "渲染中",
    "failed": "渲染失败",
    "rendered": "已出片",
}


class TurnContextSourcePolicy:
    """来源相关性策略（集中式，默认宁缺勿滥）。"""

    STOP_TERMS = frozenset(
        {"什么", "怎么", "一下", "我的", "这个", "那个", "可以", "帮我", "请问", "有没有", "怎么样", "多少"}
    )
    _WORD_RE = re.compile(r"[a-z0-9]{2,}|[\u4e00-\u9fff]+")

    @classmethod
    def hints(cls) -> dict[str, tuple[str, ...]]:
        return {
            "work_items": (
                "待办", "工作项", "未完成", "没做完", "待处理", "审批", "跟进", "卡住", "进度", "在忙", "忙什么",
            ),
            "schedules": ("日程", "安排", "定时任务", "提醒", "计划", "下次"),
            "background_tasks": (
                "后台任务",
                "后台进程",
                "子任务",
                "正在跑",
                "跑完",
                "任务失败",
                "执行结果",
                "定时任务",
                "进度",
            ),
            "proactive_feed": ("小钰动态", "主动动态", "动态", "提醒", "消息", "最近发现", "进展"),
            "workbench": ("工作台", "草稿", "剪辑", "成片", "视频草稿", "渲染"),
        }

    @classmethod
    def terms(cls, text: str) -> set[str]:
        lowered = str(text or "").lower()
        terms: set[str] = set()
        for segment in cls._WORD_RE.findall(lowered):
            if segment.isascii():
                if segment not in cls.STOP_TERMS:
                    terms.add(segment)
                continue
            if segment in cls.STOP_TERMS:
                continue
            if len(segment) == 1:
                continue
            for index in range(len(segment) - 1):
                bigram = segment[index : index + 2]
                if bigram not in cls.STOP_TERMS:
                    terms.add(bigram)
        return terms

    @classmethod
    def is_relevant(
        cls,
        *,
        query: str,
        text: str,
        source_kind: str,
        min_overlap: int = 1,
    ) -> bool:
        query_text = str(query or "").strip().lower()
        if not query_text:
            return False
        hints = cls.hints().get(source_kind, ())
        if any(hint in query_text for hint in hints):
            return True
        query_terms = cls.terms(query_text)
        if not query_terms:
            return False
        item_terms = cls.terms(str(text or ""))
        overlap = len(query_terms & item_terms)
        return overlap >= max(1, int(min_overlap or 1))


def _field(row: Any, name: str, default: Any = "") -> Any:
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def _to_uuid(value: Any) -> UUID | None:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _to_naive_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value
    return None


def _one_line(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _clip(text: str, max_chars: int) -> tuple[str, bool]:
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False
    if max_chars <= len(_TRUNCATION_MARKER):
        return _TRUNCATION_MARKER[:max_chars], True
    return text[: max_chars - len(_TRUNCATION_MARKER)].rstrip() + _TRUNCATION_MARKER, True


@dataclass
class TurnContextSourceService:
    """本轮新来源候选装配服务（只读、fail-open）。"""

    db: Any = None
    redis_client: Any = None

    # ------------------------------------------------------------------
    # 公开入口
    # ------------------------------------------------------------------
    def load_sources(
        self,
        *,
        account_id: Any,
        conversation_id: Any = "",
        query: str = "",
        entry_kind: str = "assistant_agent",
        now: datetime | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """返回 (section payloads, dropped metadata)（未过滤前；最终由 TurnContext 裁定）。"""
        profile = get_conversation_profile(entry_kind)
        if profile is None or profile.memory_scope is not MemoryScope.USER_ACCOUNT:
            return [], []

        account_uuid = _to_uuid(account_id)
        if account_uuid is None:
            return [], []

        cfg = GlobalControlConfigService.get_turn_context()
        if not bool(cfg.get("enabled", True)):
            dropped = [
                {
                    "kind": kind,
                    "tag": TURN_CONTEXT_SECTION_TAGS.get(kind, ""),
                    "source": source,
                    "chars": 0,
                    "reason": "disabled",
                }
                for kind, source in (
                    ("work_items", "work_item_service"),
                    ("schedules", "schedule_task_service"),
                    ("background_tasks", "task_session_service"),
                    ("proactive_feed", "proactive_feed_service"),
                    ("workbench", "video_draft_service"),
                )
            ]
            return [], dropped

        conversation_uuid = _to_uuid(conversation_id)
        now_utc = now or datetime.now(UTC).replace(tzinfo=None)
        max_items = max(1, int(cfg.get("max_items", 3) or 3))
        window_hours = max(0, int(cfg.get("window_hours", 24) or 0))
        min_overlap = max(1, int(cfg.get("relevance_min_overlap", 1) or 1))
        total_max_chars = max(0, int(cfg.get("total_max_chars", 1200) or 0))

        sections: list[dict[str, Any]] = []
        dropped: list[dict[str, Any]] = []
        total_chars = 0

        specs = (
            ("work_items", "work_items_enabled", "work_items_max_chars", "work_item_service", "source_disabled"),
            ("schedules", "schedules_enabled", "schedules_max_chars", "schedule_task_service", "source_disabled"),
            ("background_tasks", "background_tasks_enabled", "background_tasks_max_chars", "task_session_service", "source_disabled"),
            ("proactive_feed", "proactive_feed_enabled", "proactive_feed_max_chars", "proactive_feed_service", "source_disabled"),
            ("workbench", "workbench_enabled", "workbench_max_chars", "video_draft_service", "source_disabled"),
        )
        loaders = {
            "work_items": self._load_work_items_text,
            "schedules": self._load_schedules_text,
            "background_tasks": self._load_background_tasks_text,
            "proactive_feed": self._load_proactive_feed_text,
            "workbench": self._load_workbench_text,
        }
        for kind, enabled_key, max_chars_key, source, disabled_reason in specs:
            tag = TURN_CONTEXT_SECTION_TAGS.get(kind, "")
            enabled = bool(cfg.get(enabled_key, True))
            max_chars = max(0, int(cfg.get(max_chars_key, 0) or 0))
            if not enabled:
                dropped.append(
                    {
                        "kind": kind,
                        "tag": tag,
                        "source": source,
                        "chars": 0,
                        "reason": disabled_reason,
                    }
                )
                continue
            try:
                raw_text, skip_reason = loaders[kind](
                    account_uuid=account_uuid,
                    conversation_uuid=conversation_uuid,
                    query=query,
                    max_items=max_items,
                    window_hours=window_hours,
                    min_overlap=min_overlap,
                    now_utc=now_utc,
                )
            except Exception:
                logger.warning(
                    "TurnContext 来源加载失败 kind=%s account=%s",
                    kind,
                    account_uuid,
                    exc_info=True,
                )
                dropped.append(
                    {
                        "kind": kind,
                        "tag": tag,
                        "source": source,
                        "chars": 0,
                        "reason": "load_error",
                    }
                )
                continue
            text = str(raw_text or "").strip()
            if not text:
                if skip_reason:
                    dropped.append(
                        {
                            "kind": kind,
                            "tag": tag,
                            "source": source,
                            "chars": 0,
                            "reason": skip_reason,
                        }
                    )
                continue
            chars = len(text)
            truncated = False
            clipped, was_truncated = _clip(text, max_chars)
            if was_truncated:
                text = clipped
                truncated = True
            if total_max_chars > 0:
                remaining = total_max_chars - total_chars
                if remaining <= 0:
                    dropped.append(
                        {
                            "kind": kind,
                            "tag": tag,
                            "source": source,
                            "chars": chars,
                            "reason": "total_budget",
                        }
                    )
                    continue
                clipped_total, was_clipped_total = _clip(text, remaining)
                if was_clipped_total:
                    text = clipped_total
                    truncated = True
            if not text:
                continue
            sections.append(
                turn_context_section_payload(
                    kind,
                    text=text,
                    source=source,
                    max_chars=max_chars,
                    truncated=truncated,
                )
            )
            total_chars += len(text)

        logger.debug(
            "turn_context sources entry_kind=%s sections=%s dropped=%s",
            entry_kind,
            [
                {
                    "kind": section["kind"],
                    "chars": len(section["text"]),
                    "truncated": bool(section.get("truncated")),
                }
                for section in sections
            ],
            dropped,
        )
        return sections, dropped

    # ------------------------------------------------------------------
    # 各来源读取（只读既有权威；单测可替换 fetch 帮助函数）
    # ------------------------------------------------------------------
    def _load_work_items_text(
        self,
        *,
        account_uuid: UUID,
        conversation_uuid: UUID | None = None,
        query: str,
        max_items: int,
        window_hours: int,
        min_overlap: int,
        now_utc: datetime,
        **_kwargs: Any,
    ) -> tuple[str, str]:
        states = tuple(state for state in WORK_ITEM_STATES if state not in TERMINAL_STATES)
        rows, _ = self._fetch_work_items(account_uuid, states, max_items=max_items)
        lines: list[str] = []
        window_start = now_utc - timedelta(hours=window_hours) if window_hours > 0 else None
        for row in list(rows or []):
            updated_at = _to_naive_utc(_field(row, "updated_at", None))
            if window_start is not None and updated_at is not None and updated_at < window_start:
                continue
            title = _one_line(_field(row, "title", "")) or "未命名工作项"
            state = str(_field(row, "state", "") or "")
            kind = str(_field(row, "kind", "") or "")
            # 排除本轮自己刚创建的 chat_run 工作项（title=当前 query），否则会把
            # 用户这句提问当成一条「待办」自我复述，污染上下文。
            row_conversation = _to_uuid(_field(row, "conversation_id", None))
            if (
                kind == KIND_CHAT_RUN
                and state in (STATE_QUEUED, STATE_RUNNING)
                and conversation_uuid is not None
                and row_conversation == conversation_uuid
            ):
                continue
            summary = _one_line(_field(row, "summary", "") or _field(row, "state_reason", ""))
            state_label = WORK_ITEM_STATE_LABELS.get(state, state or "进行中")
            kind_label = WORK_ITEM_KIND_LABELS.get(kind, kind)
            suffix = f"：{summary}" if summary and summary != title else ""
            meta = f"{state_label}·{kind_label}" if kind_label else state_label
            lines.append(f"- {title}（{meta}）{suffix}")
        return _filter_lines(
            query=query,
            source_kind="work_items",
            lines=lines,
            max_items=max_items,
            min_overlap=min_overlap,
        )

    def _load_schedules_text(
        self,
        *,
        account_uuid: UUID,
        query: str,
        max_items: int,
        window_hours: int,
        min_overlap: int,
        now_utc: datetime,
        **_kwargs: Any,
    ) -> tuple[str, str]:
        rows, _ = self._fetch_schedule_tasks(account_uuid, max_items=max_items)
        upper = now_utc + timedelta(hours=window_hours)
        lower = now_utc - timedelta(hours=1)
        kept_rows: list[tuple[datetime, Any]] = []
        for row in list(rows or []):
            if not bool(_field(row, "enabled", True)):
                continue
            status = str(_field(row, "status", "active") or "")
            if status and status != "active":
                continue
            next_run = _to_naive_utc(_field(row, "next_run_at", None))
            if next_run is None or next_run < lower or next_run > upper:
                continue
            kept_rows.append((next_run, row))
        kept_rows.sort(key=lambda pair: pair[0])
        lines: list[str] = []
        for next_run, row in kept_rows:
            name = _one_line(_field(row, "name", "")) or _one_line(_field(row, "cron_humanized", "")) or "未命名日程"
            when = format_business_datetime(next_run)
            lines.append(f"- {name}（{when}）")
        return _filter_lines(
            query=query,
            source_kind="schedules",
            lines=lines,
            max_items=max_items,
            min_overlap=min_overlap,
        )

    def _load_background_tasks_text(
        self,
        *,
        account_uuid: UUID,
        query: str,
        max_items: int,
        window_hours: int,
        min_overlap: int,
        now_utc: datetime,
        **_kwargs: Any,
    ) -> tuple[str, str]:
        since = now_utc - timedelta(hours=window_hours) if window_hours > 0 else None
        active_rows = self._fetch_active_task_sessions(account_uuid, max_items=max_items)
        failed_rows = self._fetch_recent_failed_task_sessions(account_uuid, since=since, max_items=max_items)
        failed_schedule_rows = self._fetch_recent_failed_schedule_tasks(
            account_uuid, since=since, max_items=max_items
        )
        lines: list[str] = []
        for row in list(active_rows or []):
            title = _one_line(_field(row, "agent_name", "") or _field(row, "summary", "") or _field(row, "task_id", "")) or "子任务"
            status = str(_field(row, "status", "") or "")
            label = "等待执行" if status == "pending" else "运行中"
            lines.append(f"- 子任务「{title}」{label}")
        for row in list(failed_rows or []):
            title = _one_line(_field(row, "agent_name", "") or _field(row, "summary", "") or _field(row, "task_id", "")) or "子任务"
            summary = _one_line(_field(row, "summary", ""))
            detail = f"：{summary}" if summary and summary != title else ""
            lines.append(f"- 子任务「{title}」最近失败{detail}")
        for row in list(failed_schedule_rows or []):
            name = _one_line(_field(row, "name", "")) or "定时任务"
            result = _one_line(_field(row, "last_result", ""))
            detail = f"：{result}" if result else ""
            lines.append(f"- 定时任务「{name}」最近运行失败{detail}")
        return _filter_lines(
            query=query,
            source_kind="background_tasks",
            lines=lines,
            max_items=max_items,
            min_overlap=min_overlap,
        )

    def _load_proactive_feed_text(
        self,
        *,
        account_uuid: UUID,
        query: str,
        max_items: int,
        window_hours: int,
        min_overlap: int,
        now_utc: datetime,
        **_kwargs: Any,
    ) -> tuple[str, str]:
        rows, _ = self._fetch_unread_proactive_items(account_uuid, max_items=max_items)
        window_start = now_utc - timedelta(hours=window_hours) if window_hours > 0 else None
        lines: list[str] = []
        for row in list(rows or []):
            created_at = _to_naive_utc(_field(row, "created_at", None))
            if window_start is not None and created_at is not None and created_at < window_start:
                continue
            kind = str(_field(row, "kind", "") or "")
            kind_label = PROACTIVE_KIND_LABELS.get(kind, kind or "动态")
            title = _one_line(_field(row, "title", ""))
            summary = _one_line(_field(row, "summary", ""))
            if not title and not summary:
                continue
            body = f"{title}：{summary}" if title and summary and summary != title else (title or summary)
            lines.append(f"- [{kind_label}] {body}")
        return _filter_lines(
            query=query,
            source_kind="proactive_feed",
            lines=lines,
            max_items=max_items,
            min_overlap=min_overlap,
        )

    def _load_workbench_text(
        self,
        *,
        account_uuid: UUID,
        conversation_uuid: UUID | None,
        query: str,
        max_items: int,
        min_overlap: int,
        **_kwargs: Any,
    ) -> tuple[str, str]:
        if conversation_uuid is None:
            return "", ""
        rows = self._fetch_conversation_drafts(account_uuid, conversation_uuid, max_items=max_items)
        lines: list[str] = []
        for payload in list(rows or []):
            status = str(_field(payload, "status", "draft") or "draft")
            if status not in ("draft", "rendering", "failed"):
                continue
            title = _one_line(_field(payload, "title", "")) or "未命名草稿"
            label = DRAFT_STATUS_LABELS.get(status, status)
            version = int(_field(payload, "version", 1) or 1)
            summary = _one_line(_field(payload, "summary", ""))
            detail = f"：{summary}" if summary else ""
            lines.append(f"- 「{title}」{label}（v{version}）{detail}")
        return _filter_lines(
            query=query,
            source_kind="workbench",
            lines=lines,
            max_items=max_items,
            min_overlap=min_overlap,
        )

    # ------------------------------------------------------------------
    # 只读 fetch 帮助函数（集中一处查询，测试可替换）
    # ------------------------------------------------------------------
    def _fetch_work_items(self, account_uuid: UUID, states: tuple[str, ...], *, max_items: int):
        service = WorkItemService(db=self.db, redis_client=self.redis_client)
        return service.list_for_account(
            account_uuid,
            states=states,
            page=1,
            page_size=max(max_items * 2, 6),
        )

    def _fetch_schedule_tasks(self, account_uuid: UUID, *, max_items: int):
        from types import SimpleNamespace

        service = ScheduleTaskService(db=self.db)
        return service.list_tasks(
            SimpleNamespace(id=account_uuid),
            page=1,
            page_size=max(max_items * 3, 12),
            owner_type="user",
        )

    def _fetch_active_task_sessions(self, account_uuid: UUID, *, max_items: int):
        query = (
            self.db.session.query(TaskSession)
            .join(Conversation, TaskSession.root_conversation_id == Conversation.id)
            .filter(
                Conversation.created_by == account_uuid,
                TaskSession.status.in_(("pending", "running")),
            )
            .order_by(desc(TaskSession.created_at))
            .limit(max(1, max_items))
        )
        return query.all()

    def _fetch_recent_failed_task_sessions(
        self, account_uuid: UUID, *, since: datetime | None, max_items: int
    ):
        query = (
            self.db.session.query(TaskSession)
            .join(Conversation, TaskSession.root_conversation_id == Conversation.id)
            .filter(
                Conversation.created_by == account_uuid,
                TaskSession.status == "failed",
            )
        )
        if since is not None:
            query = query.filter(TaskSession.created_at >= since)
        return query.order_by(desc(TaskSession.created_at)).limit(max(1, max_items)).all()

    def _fetch_recent_failed_schedule_tasks(
        self, account_uuid: UUID, *, since: datetime | None, max_items: int
    ):
        query = self.db.session.query(ScheduleTask).filter(
            ScheduleTask.owner_type == "user",
            ScheduleTask.account_id == account_uuid,
            ScheduleTask.last_run_status == "failed",
        )
        if since is not None:
            query = query.filter(ScheduleTask.last_run_at >= since)
        return query.order_by(desc(ScheduleTask.last_run_at)).limit(max(1, max_items)).all()

    def _fetch_unread_proactive_items(self, account_uuid: UUID, *, max_items: int):
        service = ProactiveFeedService(db=self.db)
        return service.list_items(
            account_uuid,
            page=1,
            page_size=max(max_items * 3, 12),
            status="unread",
        )

    def _fetch_conversation_drafts(
        self, account_uuid: UUID, conversation_uuid: UUID, *, max_items: int
    ):
        service = VideoDraftService(db=self.db)
        return service.list_payloads(
            account_id=account_uuid,
            limit=max(max_items * 2, 6),
            conversation_id=conversation_uuid,
        )


def _filter_lines(
    *,
    query: str,
    source_kind: str,
    lines: list[str],
    max_items: int,
    min_overlap: int,
) -> tuple[str, str]:
    if not lines:
        return "", ""
    kept = [
        line
        for line in lines
        if TurnContextSourcePolicy.is_relevant(
            query=query,
            text=line,
            source_kind=source_kind,
            min_overlap=min_overlap,
        )
    ]
    if not kept:
        return "", "not_relevant"
    return "\n".join(kept[: max(1, max_items)]), ""
