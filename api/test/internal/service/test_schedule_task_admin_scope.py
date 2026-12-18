"""管理端定时任务全局管理（scope=all / owner_type=any）的 service 层约束测试。"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from internal.exception import FailException, NotFoundException
from internal.model import ScheduleTask
from internal.service.schedule_task_service import ScheduleTaskService


class TestGetTaskAnyOwner:
    def _svc(self, task):
        svc = ScheduleTaskService.__new__(ScheduleTaskService)
        svc.get = lambda model, task_id: task if model is ScheduleTask else None
        return svc

    def test_any_scope_allows_user_task(self):
        account_id = uuid4()
        task = SimpleNamespace(id=uuid4(), account_id=account_id, owner_type="user")
        assert self._svc(task).get_task(task.id, None, owner_type="any") is task

    def test_admin_scope_still_rejects_user_task(self):
        task = SimpleNamespace(id=uuid4(), account_id=uuid4(), owner_type="user")
        with pytest.raises(NotFoundException):
            self._svc(task).get_task(task.id, None, owner_type="admin")

    def test_user_scope_rejects_foreign_account(self):
        task = SimpleNamespace(id=uuid4(), account_id=uuid4(), owner_type="user")
        with pytest.raises(NotFoundException):
            self._svc(task).get_task(task.id, SimpleNamespace(id=uuid4()), owner_type="user")

    def test_user_scope_allows_own_task(self):
        owner = SimpleNamespace(id=uuid4())
        task = SimpleNamespace(id=owner.id, account_id=owner.id, owner_type="user")
        assert self._svc(task).get_task(task.id, owner, owner_type="user") is task


class TestListTasksAllScope:
    def _svc(self):
        db = MagicMock()
        query = db.session.query.return_value
        query.filter.return_value = query
        query.order_by.return_value = query
        query.offset.return_value = query
        query.limit.return_value = query
        query.count.return_value = 0
        query.all.return_value = []
        svc = ScheduleTaskService(db=db)
        return svc, query

    def test_all_scope_does_not_filter_owner_type(self):
        svc, query = self._svc()
        svc.list_tasks(None, 1, 20, owner_type="all")
        assert query.filter.call_count == 0

    def test_all_scope_with_agent_id_filters_only_agent(self):
        svc, query = self._svc()
        agent_id = uuid4()
        svc.list_tasks(None, 1, 20, owner_type="all", agent_id=agent_id)
        assert query.filter.call_count == 1
        cond = query.filter.call_args.args[0]
        assert getattr(getattr(cond, "left", None), "name", None) == "admin_agent_id"

    def test_admin_scope_keeps_owner_filter(self):
        svc, query = self._svc()
        svc.list_tasks(None, 1, 20, owner_type="admin")
        assert query.filter.call_count == 1
        cond = query.filter.call_args.args[0]
        assert getattr(getattr(cond, "left", None), "name", None) == "owner_type"

    def test_all_scope_with_enabled_true_filters_enabled_column(self):
        svc, query = self._svc()
        svc.list_tasks(None, 1, 20, owner_type="all", enabled=True)
        assert query.filter.call_count == 1
        cond = query.filter.call_args.args[0]
        assert getattr(getattr(cond, "left", None), "name", None) == "enabled"

    def test_enabled_false_filters_disabled_tasks(self):
        svc, query = self._svc()
        svc.list_tasks(None, 1, 20, owner_type="user", enabled=False)
        assert query.filter.call_count == 2
        cond = query.filter.call_args_list[-1].args[0]
        assert getattr(getattr(cond, "left", None), "name", None) == "enabled"

    def test_user_keyword_filters_user_tasks_by_matching_accounts(self):
        """user_keyword：平台任务排除，按 user_no/username/name/email/账号ID 子查询匹配用户任务。"""
        from unittest.mock import MagicMock
        from internal.model import Account
        from internal.service.schedule_task_service import ScheduleTaskService

        db = MagicMock()
        main = MagicMock()
        for name in ("filter", "order_by", "offset", "limit"):
            getattr(main, name).return_value = main
        main.count.return_value = 0
        main.all.return_value = []
        account_query = MagicMock()
        account_query.filter.return_value = account_query
        db.session.query.side_effect = lambda *args: account_query if len(args) == 1 and args[0] is Account.id else main
        svc = ScheduleTaskService(db=db)
        svc.list_tasks(None, 1, 20, owner_type="all", user_keyword="43113740")

        # 账号匹配子查询条件包含用户ID/用户名/姓名/邮箱/账号ID 五类字段
        assert account_query.filter.call_count == 1
        account_cond = account_query.filter.call_args.args[0]
        assert len(getattr(account_cond, "clauses", [])) == 5
        # 主查询追加：owner_type='user' + account_id IN (匹配账号子查询)
        assert main.filter.call_count == 1
        main_args = main.filter.call_args.args
        assert len(main_args) == 2
        targets = [getattr(getattr(arg, "left", None), "name", None) for arg in main_args]
        assert targets == ["owner_type", "account_id"]

    def test_blank_user_keyword_does_not_filter(self):
        svc, query = self._svc()
        svc.list_tasks(None, 1, 20, owner_type="all", user_keyword="   ")
        assert query.filter.call_count == 0

    def test_user_enabled_only_keeps_all_platform_tasks_and_enabled_user_tasks(self):
        """管理端显示策略：过滤条件为 (owner_type == admin) OR (enabled == True)。"""
        svc, query = self._svc()
        svc.list_tasks(None, 1, 20, owner_type="all", user_enabled_only=True)
        assert query.filter.call_count == 1
        cond = query.filter.call_args.args[0]
        clauses = getattr(cond, "clauses", [])
        assert len(clauses) == 2
        targets = [getattr(getattr(c, "left", None), "name", None) for c in clauses]
        assert targets == ["owner_type", "enabled"]


class TestResolveOwnerLabels:
    def test_maps_account_id_to_display_name(self):
        db = MagicMock()
        account_id = uuid4()
        other_id = uuid4()
        rows = [(account_id, "林小满", "xiaobai"), (other_id, "", "fallback_user")]
        db.session.query.return_value.filter.return_value.all.return_value = rows
        svc = ScheduleTaskService(db=db)
        tasks = [SimpleNamespace(account_id=account_id), SimpleNamespace(account_id=None)]
        labels = svc.resolve_owner_labels(tasks)
        assert labels[str(account_id)] == "林小满"
        assert labels[str(other_id)] == "fallback_user"

    def test_no_accounts_returns_empty(self):
        svc = ScheduleTaskService(db=MagicMock())
        assert svc.resolve_owner_labels([SimpleNamespace(account_id=None)]) == {}


class TestUpdateTaskWithAnyScope:
    def _svc(self, task):
        svc = ScheduleTaskService.__new__(ScheduleTaskService)
        svc.get_task = lambda task_id, account, owner_type="user": task
        return svc

    def test_user_task_rejects_admin_agent_binding(self):
        task = SimpleNamespace(
            id=uuid4(), account_id=uuid4(), owner_type="user",
            trigger_type="cron", cron_expression="0 8 * * *",
        )
        svc = self._svc(task)
        svc._validate_admin_agent_binding = lambda agent_id, admin_user_id: agent_id
        with pytest.raises(FailException, match="仅平台级"):
            svc.update_task(
                task.id, None, owner_type="any",
                admin_agent_id=uuid4(), admin_user_id=uuid4(),
            )

    def test_user_task_app_validation_uses_real_owner_type(self):
        task = SimpleNamespace(
            id=uuid4(), account_id=uuid4(), owner_type="user",
            trigger_type="cron", cron_expression="0 8 * * *",
        )
        svc = self._svc(task)
        seen = {}

        def fake_validate(app_id, account_id, owner_type):
            seen["owner_type"] = owner_type
            seen["account_id"] = account_id
            return app_id

        svc._validate_bound_app = fake_validate
        svc.update = lambda item, **updates: item
        app_id = uuid4()
        svc.update_task(task.id, None, owner_type="any", app_id=app_id)
        assert seen["owner_type"] == "user"
        assert seen["account_id"] == task.account_id
