"""目标列表必须带 ID：否则 update_goal_progress 无法定位目标（2026-11-03 实测）。"""

from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import app.http.app as app_module
import internal.core.tools.builtin_tools.providers.goal_tool.goal as goal_module
from internal.core.tools.builtin_tools.providers.goal_tool.goal import ListGoalsTool


def test_list_goals_includes_goal_id(monkeypatch):
    goal_id = uuid4()
    goal = SimpleNamespace(
        id=goal_id,
        title="把小红书做到 1 万粉",
        status="active",
        last_progress_at=datetime(2026, 10, 11),
        created_at=datetime(2026, 10, 1),
    )
    service = SimpleNamespace(list_goals=lambda account_id, status=None: [goal])

    monkeypatch.setattr(goal_module, "app_session_scope", lambda: nullcontext())
    monkeypatch.setattr(app_module.injector, "get", lambda cls: service, raising=False)

    output = ListGoalsTool(account_id="acc-1")._run()

    assert f"ID: {goal_id}" in output
    assert "最后进展 2026-10-11" in output
