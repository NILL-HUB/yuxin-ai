"""长期目标工具（P1-7）。

与 todo_tool 的区别：todo 是会话内步骤清单（Redis，1 天），
goal 是跨会话长期目标（DB），供主动式提醒引用。
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Optional

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from internal.lib.runtime_context import app_session_scope

logger = logging.getLogger(__name__)


class CreateGoalInput(BaseModel):
    title: str = Field(..., description="目标标题，如「把小红书做到 1 万粉」")
    description: str = Field(default="", description="目标说明或衡量标准")
    target_date: Optional[str] = Field(default=None, description="目标日期，YYYY-MM-DD")


class CreateGoalTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "create_goal"
    display_label: str = "创建长期目标"
    description: str = (
        "创建一个跨会话的长期目标。适用于用户表达长期诉求（如坚持更新短视频、把账号做到多少粉、"
        "三个月内完成某个项目）。不要用于一次性任务。"
    )
    args_schema: type[BaseModel] = CreateGoalInput
    account_id: str = ""

    def _run(
        self,
        title: str,
        description: str = "",
        target_date: Optional[str] = None,
        **kwargs: Any,
    ) -> str:
        if not str(self.account_id or "").strip():
            return "无法创建目标：缺少账号信息"
        parsed: Optional[date] = None
        if target_date:
            try:
                parsed = date.fromisoformat(str(target_date))
            except ValueError:
                return "目标日期格式应为 YYYY-MM-DD"
        try:
            with app_session_scope():
                from app.http.app import injector
                from internal.service.user_goal_service import UserGoalService

                goal = injector.get(UserGoalService).create_goal(
                    self.account_id, title, description, parsed
                )
                return f"已创建目标「{goal.title}」（ID: {goal.id}）"
        except Exception:
            logger.warning("CreateGoalTool._run: 失败", exc_info=True)
            return "创建目标失败"

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        return self._run(*args, **kwargs)


class ListGoalsInput(BaseModel):
    status: Optional[str] = Field(
        default="active",
        description="过滤状态：active/paused/completed/archived；默认只看 active",
    )


class ListGoalsTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "list_goals"
    display_label: str = "查看长期目标"
    description: str = "列出用户的长期目标及其状态与最后进展时间。"
    args_schema: type[BaseModel] = ListGoalsInput
    account_id: str = ""

    def _run(self, status: Optional[str] = None, **kwargs: Any) -> str:
        try:
            with app_session_scope():
                from app.http.app import injector
                from internal.service.user_goal_service import UserGoalService

                goals = injector.get(UserGoalService).list_goals(
                    self.account_id, status=status
                )
                if not goals:
                    return "暂无长期目标"
                lines = [
                    f"- {goal.title}（ID: {goal.id}，{goal.status}，最后进展 "
                    f"{(goal.last_progress_at or goal.created_at).strftime('%Y-%m-%d')}）"
                    for goal in goals
                ]
                return "\n".join(lines)
        except Exception:
            logger.warning("ListGoalsTool._run: 失败", exc_info=True)
            return "读取目标失败"

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        return self._run(*args, **kwargs)


class UpdateGoalProgressInput(BaseModel):
    goal_id: str = Field(..., description="目标 ID")
    note: str = Field(default="", description="本次进展说明")


class UpdateGoalProgressTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = "update_goal_progress"
    display_label: str = "记录目标进展"
    description: str = "记录长期目标的最新进展（会刷新「最后进展时间」，避免被判定停滞）。goal_id 必须取自 list_goals 返回的目标 ID。"
    args_schema: type[BaseModel] = UpdateGoalProgressInput
    account_id: str = ""

    def _run(self, goal_id: str, note: str = "", **kwargs: Any) -> str:
        try:
            with app_session_scope():
                from app.http.app import injector
                from internal.service.user_goal_service import UserGoalService

                goal = injector.get(UserGoalService).update_progress(
                    self.account_id, goal_id, note
                )
                return f"已更新目标「{goal.title}」的进展"
        except Exception:
            logger.warning("UpdateGoalProgressTool._run: 失败", exc_info=True)
            return "更新目标进展失败"

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        return self._run(*args, **kwargs)


def create_goal_tools(*, account_id: str) -> list[BaseTool]:
    return [
        CreateGoalTool(account_id=str(account_id)),
        ListGoalsTool(account_id=str(account_id)),
        UpdateGoalProgressTool(account_id=str(account_id)),
    ]
