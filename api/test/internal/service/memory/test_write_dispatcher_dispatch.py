"""记忆写入派发必须用 `send_task`（2026-12-01 生产实测丢单）。

## 真实缺陷

`MemoryWriteDispatcher._dispatch` 用 `write_conversation_memory.delay(**payload)`。
`@shared_task` 在非 worker 进程里是 **Proxy**（惰性代理），未绑定到当前 Celery
app 时 `.delay()` **静默不发送、也不抛异常** —— 而这里的降级分支（`except` 里
本地执行）只在抛异常时触发，所以记忆被**无声丢弃**。

生产实测：30 分钟内用户发起多轮对话，worker 只收到 **1 次**
`write_conversation_memory`。一条 identity 陈述（GitHub 用户名）完全没落库，
而 Agent 对用户说「记下了」——这是最坏的一类缺陷：用户以为记住了。

修法：改用 `celery_app.send_task(..., queue="memory")` 显式投递，不依赖
Proxy 绑定状态，与 `DigestManager.invalidate` 的刷新任务保持同一模式。
"""
from unittest.mock import patch

import pytest


class TestDispatcherUsesSendTask:
    def test_dispatch_uses_send_task_with_queue(self):
        from internal.service.memory.memory_write_dispatcher import MemoryWriteDispatcher

        payload = {
            "subject": "user",
            "account_id": "acc-1",
            "query": "我的 GitHub 用户名是 zhoushiFu1985",
            "ai_response": "记下了",
            "conversation_id": "conv-1",
        }
        with patch("app.http.celery_app.celery_app.send_task") as send:
            send.return_value.id = "task-1"
            result = MemoryWriteDispatcher._dispatch(payload)

        send.assert_called_once()
        args, kwargs = send.call_args
        assert args[0] == "internal.task.memory_write_tasks.write_conversation_memory"
        assert kwargs["kwargs"] == payload
        assert kwargs["queue"] == "memory", "必须显式指定 memory 队列"
        assert result == "task-1"

    def test_falls_back_to_local_on_send_failure(self):
        """投递失败仍要本地执行（绝不静默丢记忆）。"""
        from internal.service.memory.memory_write_dispatcher import MemoryWriteDispatcher

        payload = {"subject": "user", "account_id": "acc-1"}
        with patch("app.http.celery_app.celery_app.send_task") as send, patch.object(
            MemoryWriteDispatcher, "_run_local"
        ) as local:
            send.side_effect = RuntimeError("broker down")
            MemoryWriteDispatcher._dispatch(payload)

        local.assert_called_once_with(payload)

    def test_no_delay_call_left(self):
        """不得再出现 `.delay()` **调用**（注释里的历史说明不算）。

        用 AST 取所有 Call 节点的方法名，避免注释/docstring 误报。
        """
        import ast
        import inspect

        from internal.service.memory import memory_write_dispatcher as mod

        tree = ast.parse(inspect.getsource(mod))
        delay_calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("delay", "apply_async")
        ]
        assert not delay_calls, (
            "写记忆的派发不得用 .delay()/.apply_async()"
            "（Proxy 未绑定时静默丢单），必须用 celery_app.send_task"
        )
