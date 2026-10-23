"""定时任务内置工具单测（对话内创建/查询定时任务）。

覆盖接线：assistant_agent_service._build_assistant_runtime_tools 挂载
→ schedule_tool provider（create_scheduled_task / list_scheduled_tasks）
→ ScheduleTaskService.create_task / list_tasks。
"""
import json
from types import SimpleNamespace
from uuid import uuid4

from internal.core.tools.builtin_tools.providers.schedule_tool import schedule_task as mod


def _tool(monkeypatch, *, account=True, service=None, capture=None):
    """构造带桩账号/桩服务的工具实例。"""
    account_obj = SimpleNamespace(id=uuid4()) if account else None
    monkeypatch.setattr(mod, "_load_account", lambda _account_id: account_obj)

    fake_service = service or SimpleNamespace()
    if capture is not None and service is None:
        def _create(account, name, prompt, cron_expression, **kwargs):
            capture.update(
                {
                    "account": account,
                    "name": name,
                    "prompt": prompt,
                    "cron_expression": cron_expression,
                    **kwargs,
                }
            )
            return SimpleNamespace(
                id="task-1",
                name=name,
                trigger_type=kwargs.get("trigger_type", "cron"),
                cron_expression=cron_expression,
                cron_humanized="每天 09:00",
                next_run_at="2026-10-12 01:00:00",
            )

        fake_service = SimpleNamespace(create_task=_create)
    monkeypatch.setattr(mod, "_load_schedule_task_service", lambda: fake_service)
    return mod.create_scheduled_task(account_id=str(account_obj.id) if account_obj else "")


def test_create_scheduled_task_requires_prompt(monkeypatch):
    tool = _tool(monkeypatch)
    payload = json.loads(tool._run(name="日报", prompt=""))
    assert payload["ok"] is False
    assert "prompt" in payload["error"]


def test_create_scheduled_task_cron_requires_expression(monkeypatch):
    tool = _tool(monkeypatch)
    payload = json.loads(tool._run(prompt="每天汇报新闻", trigger_type="cron"))
    assert payload["ok"] is False
    assert "cron_expression" in payload["error"]


def test_create_scheduled_task_interval_validates_unit(monkeypatch):
    tool = _tool(monkeypatch)
    payload = json.loads(
        tool._run(prompt="每两小时汇报", trigger_type="interval", interval_every=2, interval_unit="fortnight")
    )
    assert payload["ok"] is False
    assert "间隔单位" in payload["error"]


def test_create_scheduled_task_once_requires_run_at(monkeypatch):
    tool = _tool(monkeypatch)
    payload = json.loads(tool._run(prompt="明天提醒我交报告", trigger_type="once"))
    assert payload["ok"] is False
    assert "run_at" in payload["error"]


def test_create_scheduled_task_missing_account_is_rejected(monkeypatch):
    tool = _tool(monkeypatch, account=False)
    payload = json.loads(tool._run(prompt="每天汇报新闻", cron_expression="0 9 * * *"))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_create_scheduled_task_happy_path_cron(monkeypatch):
    capture: dict = {}
    tool = _tool(monkeypatch, capture=capture)
    payload = json.loads(
        tool._run(
            name="每日新闻",
            prompt="搜索今天的 AI 新闻并发给我",
            trigger_type="cron",
            cron_expression="0 0 9 * * *",
        )
    )
    assert payload["ok"] is True
    assert payload["task_id"] == "task-1"
    assert capture["owner_type"] == "user"
    assert capture["trigger_type"] == "cron"
    assert capture["cron_expression"] == "0 0 9 * * *"
    assert capture["interval_config"] is None


def test_create_scheduled_task_interval_maps_config(monkeypatch):
    capture: dict = {}
    tool = _tool(monkeypatch, capture=capture)
    payload = json.loads(
        tool._run(
            prompt="每天 18 点总结待办",
            trigger_type="interval",
            interval_every=1,
            interval_unit="day",
            interval_at_hour=18,
        )
    )
    assert payload["ok"] is True
    assert capture["interval_config"] == {"every": 1, "unit": "day", "hours": 18}


def test_create_scheduled_task_once_passes_run_at(monkeypatch):
    capture: dict = {}
    tool = _tool(monkeypatch, capture=capture)
    payload = json.loads(
        tool._run(
            prompt="提醒我交报告",
            trigger_type="once",
            run_at="2026-10-12T09:00:00",
        )
    )
    assert payload["ok"] is True
    assert capture["run_at"] == "2026-10-12T09:00:00"


def test_create_scheduled_task_service_error_is_reported(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("cron 表达式不合法")

    tool = _tool(monkeypatch, service=SimpleNamespace(create_task=_boom))
    payload = json.loads(tool._run(prompt="每天汇报", cron_expression="bad"))
    assert payload["ok"] is False
    assert "cron 表达式不合法" in payload["error"]


def test_list_scheduled_tasks_filters_status(monkeypatch):
    tasks = [
        SimpleNamespace(
            id="t1",
            name="启用中",
            prompt="p",
            trigger_type="cron",
            cron_humanized="每天 09:00",
            status="active",
            next_run_at="2026-10-12 01:00:00",
        ),
        SimpleNamespace(
            id="t2",
            name="已暂停",
            prompt="p",
            trigger_type="cron",
            cron_humanized="每天 10:00",
            status="paused",
            next_run_at=None,
        ),
    ]
    monkeypatch.setattr(mod, "_load_account", lambda _id: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        mod,
        "_load_schedule_task_service",
        lambda: SimpleNamespace(list_tasks=lambda *_a, **_k: (tasks, len(tasks))),
    )
    tool = mod.list_scheduled_tasks(account_id=str(uuid4()))

    active = json.loads(tool._run(status="active"))
    assert active["ok"] is True
    assert [item["task_id"] for item in active["tasks"]] == ["t1"]

    everything = json.loads(tool._run(status="all"))
    assert [item["task_id"] for item in everything["tasks"]] == ["t1", "t2"]


def test_create_scheduled_task_normalizes_five_field_cron(monkeypatch):
    """5 段 cron（分 时 日 月 周）自动补秒位，避免模型按业界习惯写 5 段直接失败。"""
    capture: dict = {}
    tool = _tool(monkeypatch, capture=capture)
    payload = json.loads(tool._run(prompt="每天汇报新闻", cron_expression="0 9 * * *"))
    assert payload["ok"] is True
    assert capture["cron_expression"] == "0 0 9 * * *"


def test_normalize_cron_expression_keeps_six_field_unchanged():
    assert mod._normalize_cron_expression("0 30 8 * * 1") == "0 30 8 * * 1"
    assert mod._normalize_cron_expression("bad expr") == "bad expr"


# ---------------------------------------------------------------------------
# 文档导出工具（document_tools/export_document）：与定时任务工具同一接线范式
# ---------------------------------------------------------------------------
def _export_tool(monkeypatch, *, result=None, capture=None):
    """构造文档导出工具替身：桩掉服务层，验证工具自身的校验与透传。"""
    # 注意用 importlib 取**模块**：provider 包的 __init__ 里 export_document 是工厂函数，
    # `import ... as x` 会拿到函数而非模块（同名遮蔽），与 test_create_knowledge_base_tool 同范式
    import importlib

    exp_module = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.document_tools.export_document"
    )
    from internal.service.document_export_service import DocumentExportResult

    account_id = str(uuid4())
    default_result = DocumentExportResult(
        ok=True,
        file_id="file-1",
        name="季度报告.docx",
        size=2048,
        url="https://cdn.example.com/季度报告.docx",
        folder="产物",
    )

    class _Service:
        @staticmethod
        def export(account_id_arg, *, title, content, fmt, filename):
            if capture is not None:
                capture.update(
                    {
                        "account_id": str(account_id_arg),
                        "title": title,
                        "content": content,
                        "fmt": fmt,
                        "filename": filename,
                    }
                )
            return result if result is not None else default_result

    monkeypatch.setattr(exp_module, "_load_document_export_service", lambda: _Service())
    return exp_module.export_document(account_id=account_id), account_id


def test_export_document_requires_content(monkeypatch):
    tool, _ = _export_tool(monkeypatch)
    payload = json.loads(tool._run(title="标题", content=""))
    assert payload["ok"] is False
    assert "content" in payload["error"]


def test_export_document_rejects_unknown_format(monkeypatch):
    tool, _ = _export_tool(monkeypatch)
    payload = json.loads(tool._run(title="标题", content="正文", format="rtf"))
    assert payload["ok"] is False
    assert "不支持的导出格式" in payload["error"]


def test_export_document_passes_alias_format_to_service(monkeypatch):
    """别名（word/excel/ppt）由服务层统一归一；工具只把原值透传。"""
    capture: dict = {}
    tool, account_id = _export_tool(monkeypatch, capture=capture)
    payload = json.loads(tool._run(title="报告", content="正文", format="Word"))

    assert payload["ok"] is True
    assert capture["fmt"] == "word"
    assert capture["account_id"] == account_id
    assert payload["artifacts"][0]["url"].startswith("https://")
    assert payload["artifacts"][0]["name"] == "季度报告.docx"


def test_export_document_missing_account_is_rejected(monkeypatch):
    import importlib

    exp_module = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.document_tools.export_document"
    )
    tool = exp_module.export_document()
    payload = json.loads(tool._run(title="标题", content="正文"))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_export_document_surfaces_service_error(monkeypatch):
    from internal.service.document_export_service import DocumentExportResult

    tool, _ = _export_tool(
        monkeypatch, result=DocumentExportResult(ok=False, error="内容里没有表格，无法导出 Excel")
    )
    payload = json.loads(tool._run(title="标题", content="正文", format="xlsx"))
    assert payload["ok"] is False
    assert "没有表格" in payload["error"]


# =========================================================
# update_scheduled_task（对话内「改进任务」，2026-10-12）
# =========================================================


def _update_tool(monkeypatch, *, service, account=True):
    account_obj = SimpleNamespace(id=uuid4()) if account else None
    monkeypatch.setattr(mod, "_load_account", lambda _account_id: account_obj)
    monkeypatch.setattr(mod, "_load_schedule_task_service", lambda: service)
    return mod.update_scheduled_task(account_id=str(account_obj.id) if account_obj else "")


def _fake_update_service(capture):
    """桩服务：记录 get_task/update_task 的入参，并返回"改后"的任务。"""

    def _get_task(task_id, account, owner_type="user"):
        return SimpleNamespace(
            id=task_id,
            name="旧名",
            prompt="旧内容",
            cron_expression="0 * * * * *",
            cron_humanized="每分钟",
            enabled=True,
        )

    def _update_task(task_id, account, owner_type="user", **updates):
        capture["updates"] = updates
        capture["task_id"] = task_id
        return SimpleNamespace(
            id=task_id,
            name=updates.get("name", "旧名"),
            prompt=updates.get("prompt", "旧内容"),
            cron_expression=updates.get("cron_expression", "0 * * * * *"),
            cron_humanized="每5分钟",
            enabled=updates.get("enabled", True),
            next_run_at="2026-10-12 02:00:00",
        )

    return SimpleNamespace(get_task=_get_task, update_task=_update_task)


def test_update_scheduled_task_requires_task_id(monkeypatch):
    tool = _update_tool(monkeypatch, service=SimpleNamespace())
    payload = json.loads(tool._run(task_id="", prompt="x"))
    assert payload["ok"] is False
    assert "任务 id" in payload["error"]


def test_update_scheduled_task_rejects_empty_update(monkeypatch):
    """没有任何待改字段时显式报错，不产生"空更新"的假成功。"""
    tool = _update_tool(monkeypatch, service=SimpleNamespace())
    payload = json.loads(tool._run(task_id=str(uuid4())))
    assert payload["ok"] is False
    assert "没有需要修改的字段" in payload["error"]


def test_update_scheduled_task_only_passes_given_fields(monkeypatch):
    """只传显式给出的字段：未提到的字段不得被清空（避免模型顺手抹掉内容）。"""
    capture = {}
    tool = _update_tool(monkeypatch, service=_fake_update_service(capture))

    payload = json.loads(tool._run(task_id=str(uuid4()), enabled=False))

    assert payload["ok"] is True
    assert capture["updates"] == {"enabled": False}


def test_update_scheduled_task_reports_before_and_after(monkeypatch):
    """改后必须回「改前 → 改后」，让 Agent 能如实复述变更。"""
    capture = {}
    tool = _update_tool(monkeypatch, service=_fake_update_service(capture))

    payload = json.loads(
        tool._run(
            task_id=str(uuid4()),
            prompt="新内容",
            cron_expression="0 */5 * * * *",
        )
    )

    assert payload["ok"] is True
    assert payload["before"]["cron_humanized"] == "每分钟"
    assert payload["after"]["cron_humanized"] == "每5分钟"
    assert payload["after"]["prompt"] == "新内容"
    assert capture["updates"]["cron_expression"] == "0 */5 * * * *"


def test_update_scheduled_task_normalizes_five_field_cron(monkeypatch):
    """5 段 cron 自动补秒位（与创建工具同一归一入口）。"""
    capture = {}
    tool = _update_tool(monkeypatch, service=_fake_update_service(capture))

    json.loads(tool._run(task_id=str(uuid4()), cron_expression="*/5 * * * *"))

    assert capture["updates"]["cron_expression"] == "0 */5 * * * *"


def test_update_scheduled_task_rejects_bad_task_id(monkeypatch):
    tool = _update_tool(monkeypatch, service=_fake_update_service({}))
    payload = json.loads(tool._run(task_id="not-a-uuid", prompt="x"))
    assert payload["ok"] is False
    assert "UUID" in payload["error"]


def test_update_scheduled_task_missing_account_is_rejected(monkeypatch):
    tool = _update_tool(monkeypatch, service=SimpleNamespace(), account=False)
    payload = json.loads(tool._run(task_id=str(uuid4()), prompt="x"))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_update_scheduled_task_registers_undo_snapshot(monkeypatch):
    """B-7：修改成功后必须登记撤销，且快照是「改前」值（含 next_run_at）。"""
    account_obj = SimpleNamespace(id=uuid4())
    task_before = SimpleNamespace(
        name="旧名",
        prompt="旧内容",
        cron_expression="0 0 8 * * *",
        cron_humanized="每天 08:00",
        enabled=True,
        next_run_at="2026-10-23T08:00:00",
    )
    task_after = SimpleNamespace(
        name="新名",
        prompt="旧内容",
        cron_expression="0 0 9 * * *",
        cron_humanized="每天 09:00",
        enabled=True,
        next_run_at="2026-10-24T09:00:00",
    )

    class _Service:
        def get_task(self, *_args, **_kwargs):
            return task_before

        def update_task(self, *_args, **_kwargs):
            return task_after

    monkeypatch.setattr(mod, "_load_account", lambda _account_id: account_obj)
    monkeypatch.setattr(mod, "_load_schedule_task_service", lambda: _Service())
    calls: list[tuple] = []
    monkeypatch.setattr(
        "internal.service.agent_undo_service.register_best_effort",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    tool = mod.update_scheduled_task(account_id=str(account_obj.id))
    payload = json.loads(tool._run(task_id=str(uuid4()), name="新名"))

    assert payload["ok"] is True
    assert calls, "修改成功后必须登记撤销槽位"
    args, kwargs = calls[0]
    assert args[0] == account_obj.id
    assert kwargs["action_type"] == "schedule_task_update"
    assert kwargs["before_snapshot"]["name"] == "旧名"
    assert kwargs["before_snapshot"]["cron_expression"] == "0 0 8 * * *"
    assert kwargs["before_snapshot"]["next_run_at"] == "2026-10-23T08:00:00"
