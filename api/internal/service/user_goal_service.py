"""用户长期目标服务（P1-7）。"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Optional

from injector import inject
from sqlalchemy import desc, func

from internal.exception import FailException, NotFoundException
from internal.model.user_goal import UserGoal
from internal.service.base_service import BaseService
from pkg.sqlalchemy import SQLAlchemy

_PROGRESS_LINE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})\]\s*(.+)$")

GOAL_STATUSES = {"active", "paused", "completed", "archived"}


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@inject
@dataclass
class UserGoalService(BaseService):
    db: SQLAlchemy

    def create_goal(
        self,
        account_id,
        title: str,
        description: str = "",
        target_date: Optional[date] = None,
    ) -> UserGoal:
        normalized = str(title or "").strip()
        if not normalized:
            raise FailException("目标标题不能为空")
        # 去重：同一账号下标题相同的活跃目标只保留一条。
        # 实测缺陷：同一句「把小红书做到 1 万粉」在 9 分钟内建了两条，
        # 目标列表、画像与模型回答都会出现重复项。
        existing = (
            self.db.session.query(UserGoal)
            .filter(
                UserGoal.account_id == account_id,
                UserGoal.status == "active",
                func.lower(UserGoal.title) == normalized.lower(),
            )
            .first()
        )
        if existing is not None:
            return existing
        return self.create(
            UserGoal,
            account_id=account_id,
            title=normalized[:255],
            description=str(description or "")[:4000],
            status="active",
            target_date=target_date,
            last_progress_at=_utcnow_naive(),
        )

    def list_goals(
        self, account_id, status: Optional[str] = None, limit: int = 50
    ) -> list[UserGoal]:
        query = self.db.session.query(UserGoal).filter(
            UserGoal.account_id == account_id
        )
        if status:
            query = query.filter(UserGoal.status == status)
        return (
            query.order_by(desc(UserGoal.updated_at))
            .limit(min(max(int(limit or 50), 1), 100))
            .all()
        )

    def get_owned(self, account_id, goal_id) -> UserGoal:
        goal = (
            self.db.session.query(UserGoal)
            .filter(UserGoal.id == goal_id, UserGoal.account_id == account_id)
            .first()
        )
        if goal is None:
            raise NotFoundException("目标不存在")
        return goal

    def update_progress(self, account_id, goal_id, note: str = "") -> UserGoal:
        goal = self.get_owned(account_id, goal_id)
        now = _utcnow_naive()
        description = goal.description or ""
        note_text = str(note or "").strip()
        if note_text:
            description = (
                f"{description}\n[{date.today().isoformat()}] {note_text}"
            )[:4000]
        self.update(goal, description=description, last_progress_at=now)
        return goal

    def set_status(self, account_id, goal_id, status: str) -> UserGoal:
        normalized = str(status or "").strip()
        if normalized not in GOAL_STATUSES:
            raise FailException("不支持的目标状态")
        goal = self.get_owned(account_id, goal_id)
        updates: dict = {"status": normalized}
        if normalized == "completed":
            updates["last_progress_at"] = _utcnow_naive()
        self.update(goal, **updates)
        return goal

    def build_context(self, account_id, limit: int = 3) -> str:
        """把活跃长期目标渲染成可注入 prompt 的简短上下文。"""
        goals = self.list_goals(account_id, status="active", limit=limit)
        if not goals:
            return ""
        lines = []
        for goal in goals:
            last = goal.last_progress_at or goal.created_at
            lines.append(
                f"- {goal.title}（最后进展 {last.strftime('%Y-%m-%d') if last else '未知'}）"
            )
        return "## 用户长期目标\n" + "\n".join(lines)

    def parse_progress(self, goal) -> list[dict]:
        """把 description 里追加的「[日期] 进展」解析成时间线。"""
        entries: list[dict] = []
        for line in (goal.description or "").splitlines():
            match = _PROGRESS_LINE.match(line.strip())
            if match:
                entries.append({"date": match.group(1), "note": match.group(2)})
        return entries

    def get_detail(self, account_id, goal_id) -> dict:
        goal = self.get_owned(account_id, goal_id)
        return {"goal": goal, "progress": self.parse_progress(goal)}

    def find_stalled(
        self, account_id, days: int = 7, limit: int = 5
    ) -> list[UserGoal]:
        """active 且「最后进展时间（无则创建时间）」早于阈值的长期目标。"""
        cutoff = _utcnow_naive() - timedelta(days=max(int(days or 7), 1))
        return (
            self.db.session.query(UserGoal)
            .filter(
                UserGoal.account_id == account_id,
                UserGoal.status == "active",
                func.coalesce(UserGoal.last_progress_at, UserGoal.created_at) < cutoff,
            )
            .order_by(func.coalesce(UserGoal.last_progress_at, UserGoal.created_at))
            .limit(max(int(limit or 5), 1))
            .all()
        )
