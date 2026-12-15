"""对话 run 派发必须用 `send_task`（2026-12-02 生产实测丢单）。

## 缺陷

`_create_chat_run` 用 `run_assistant_agent_chat.delay(...)` 投递对话任务。
`@shared_task` 在非 worker 进程里是**未绑定的 Proxy**，`.delay()` 会
**静默不发送、也不抛异常** —— 外层 `except` 因此不会触发，run 既没执行
也没被标记 failed，永远停在 queued。

## 定位依据

| 实验 | 结果 |
|---|---|
| 并发 6~10 条对话 | 多条 run 卡在 queued |
| 直接调 `_write_memory_impl` 并发 6 条 | **全部成功（full）** |

→ 写入链路可靠，**丢单只在派发环节**。

## 修法

改用 `celery_app.send_task(..., queue="celery")`，并校验返回的 task_id
（拿不到就抛错走失败分支，不留僵尸 run）。
"""
import ast
import inspect


class TestChatRunDispatch:
    def test_uses_send_task(self):
        from internal.service import chat_run_dispatch_service as mod

        src = inspect.getsource(mod)
        assert "celery_app.send_task" in src, "对话 run 派发必须用 send_task"
        assert "internal.task.assistant_agent_tasks.run_assistant_agent_chat" in src

    def test_routes_delegate_to_unified_send_run_task(self):
        from app.http import schedule_assistant_routes as mod

        src = inspect.getsource(mod)
        assert "ChatRunDispatchService.send_run_task" in src
        assert "ChatRunDispatchService.build_task_payload" in src

    def test_no_delay_call_left(self):
        """不得再用 `.delay()`（AST 检查，注释不算）。"""
        from app.http import schedule_assistant_routes as routes_mod
        from internal.service import chat_run_dispatch_service as dispatch_mod

        for mod in (routes_mod, dispatch_mod):
            tree = ast.parse(inspect.getsource(mod))
            delay_calls = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("delay", "apply_async")
            ]
            assert not delay_calls, (
                f"{mod.__name__} 不得用 .delay()/.apply_async()"
                "（Proxy 未绑定时静默丢单）"
            )

    def test_validates_task_id(self):
        """必须校验返回的 task_id，拿不到就走失败分支。"""
        from internal.service import chat_run_dispatch_service as mod

        src = inspect.getsource(mod)
        assert "未返回 task_id" in src, "必须校验投递确认"

    def test_queue_is_celery(self):
        from internal.service import chat_run_dispatch_service as mod

        src = inspect.getsource(mod)
        assert 'queue="celery"' in src, "对话任务走默认 celery 队列"
