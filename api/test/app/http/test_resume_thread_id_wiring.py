"""断点续跑必须使用 `resume_token` 里的权威 `thread_id`（2026-12-05 审计修复）。

## 断链（P0-2）

**写入侧**（`assistant_agent_service.py:1636`）在失败时生成：
```python
resume_token = {"thread_id": "conv:<id>:default_agent", "agent": "default_agent"}
```
→ `assistant_agent_tasks.py:517` 落进 run status。

**读取侧**（`schedule_assistant_routes.py:1390`）只把 `resume_token` 当
**存在性判断**用：
```python
if not isinstance(resume_token, dict) or not resume_token: return 409
payload = {... "resume": True}   # ← thread_id 整个丢掉
```

**后果链**：
- `checkpoint_thread_id` 是 `AssistantAgentService.chat()` 的形参，
  但 Celery task 调它时**从不传**（`assistant_agent_tasks.py:324`）；
- 只能靠 `_is_checkpoint_by_conversation_enabled()` 重新推导 `f"conv:{id}"`；
- 一旦 checkpoint 开关关闭或推导路径变化，续跑退化成**新会话重跑**
  （已完成步骤全部重做，用户看到的进度倒退）。

`resume_token` 事实上只充当了「能不能点继续」的布尔开关。

## 修复口径

1. `resume_token["thread_id"]` 进 `task_payload`（路由重建 payload 时）
2. Celery task 把它传给 `service.chat(checkpoint_thread_id=...)`
"""

from __future__ import annotations

import inspect


class TestResumeTokenThreadIdPropagated:
    """`resume_token.thread_id` 必须传到 `service.chat()`。"""

    def test_resume_route_passes_thread_id_into_payload(self):
        from app.http import schedule_assistant_routes as mod

        source = inspect.getsource(mod)
        # 找到 resume 路由里重建 payload 的那段
        idx = source.find('"resume": True')
        assert idx > 0, "未找到 resume 路由的 payload 重建"
        # 往前看 800 字符（payload 字典在 resume:True 之前/之后都可能）
        window = source[max(0, idx - 800): idx + 800]
        assert "checkpoint_thread_id" in window, (
            "resume 路由没有把 resume_token 里的 thread_id 透传进 payload——"
            "续跑只能靠重新推导，开关/路径一变就退化成新会话重跑"
        )

    def test_celery_task_passes_checkpoint_thread_id_to_chat(self):
        from internal.task import assistant_agent_tasks as mod

        source = inspect.getsource(mod)
        idx = source.find("service.chat(")
        assert idx > 0, "未找到 service.chat 调用"
        window = source[idx: idx + 500]
        assert "checkpoint_thread_id" in window, (
            "Celery task 调 service.chat 时没传 checkpoint_thread_id——"
            "chain 在 worker 这一层又断一次"
        )

    def test_celery_task_mounts_thread_id_from_payload(self):
        """payload → req 之后，thread_id 也要取出来（不能只透传到 payload）。"""
        from internal.task import assistant_agent_tasks as mod

        source = inspect.getsource(mod)
        assert "checkpoint_thread_id" in source, (
            "Celery task 完全没提 checkpoint_thread_id"
        )


class TestCreateChatRunWhitelistPassesThrough:
    """`_create_chat_run` 是**第二层白名单**，不能把上层 payload 的字段筛掉。

    ## 为什么这条必须存在

    同一个函数里的 `task_payload` 白名单**已经丢过 `file_urls`**（P0-1）；
    resume 路由传入的 `checkpoint_thread_id` 若不在这个白名单里，
    又会被静默丢弃——而且这次连「代码里有字段」都看不出来（上层传了，
    下层没接），排查成本更高。

    本测试直接对比：resume 路由构造的 payload 键集，必须都能在
    `_create_chat_run` 的白名单里找到。
    """

    def test_checkpoint_thread_id_survives_second_whitelist(self):
        from app.http import schedule_assistant_routes as mod

        source = inspect.getsource(mod)
        # 定位 _create_chat_run 内的统一 payload 构造块
        fn_start = source.find("async def _create_chat_run")
        assert fn_start > 0
        fn_end = source.find("\nasync def ", fn_start + 10)
        fn_body = source[fn_start: fn_end if fn_end > 0 else len(source)]
        block_start = fn_body.find("ChatRunDispatchService.build_task_payload(")
        assert block_start > 0, "未找到 _create_chat_run 的统一 task_payload 构造"
        block = fn_body[block_start: block_start + 1600]

        assert '"checkpoint_thread_id"' in block, (
            "_create_chat_run 的统一抓发没带 checkpoint_thread_id —— "
            "resume 路由传了也会在这一层被丢掉（与 file_urls 同一类断链）"
        )
        assert "file_urls=list(payload.get(\"file_urls\") or [])" in block, (
            "统一构造没传 file_urls（P0-1 回归）"
        )


class TestDispatchSourceIsReadableViaStatusEndpoints:
    """`dispatch_source` 是**诊断字段**，通过 status 响应体整体返回。

    ## 为什么记这条

    审计时静态扫描「`dispatch_source` 全仓零显式读取」会得出「只写不读=死字段」
    的结论。但它的实际消费途径是**随 status 一起返回**：

    - `GET /admin/chat-runs/<run_id>` —— 管理端排障看「谁触发了这次 run」
    - `GET /assistant-agent/chat/runs/<run_id>` —— 前端轮询

    两者都是 `_ok(status)` 直接返回整个 dict，没有 `status["dispatch_source"]`
    这样的显式下标访问。所以「零显式读取」≠ 死字段。

    本测试锁定「status 接口原样返回完整 dict」这个契约——若将来有人改成
    白名单式挑字段，`dispatch_source` 会真的变成死字段，这条会失败提醒。
    """

    def test_admin_run_status_returns_full_status_dict(self):
        from app.http import admin_routes_1 as mod

        source = inspect.getsource(mod)
        # 找到 admin_chat_run_status 里返回 status 的那行
        idx = source.find("admin_chat_run_status")
        assert idx > 0
        window = source[idx: idx + 1200]
        assert "a._ok(status)" in window, (
            "管理端 run 查询不再原样返回 status dict —— "
            "dispatch_source / queue_item_id 等诊断字段会真的变死字段"
        )

    def test_user_run_status_returns_full_status_dict(self):
        from app.http import schedule_assistant_routes as mod

        source = inspect.getsource(mod)
        idx = source.find("async_assistant_agent_chat_run_status")
        assert idx > 0
        window = source[idx: idx + 1200]
        assert "_ok(status)" in window


class TestCheckpointThreadIdVariableResolves:
    """守卫加强：不能只断言"源码里出现该字符串"，必须能真正解析到变量。

    ## 教训（2026-12-05 我自己的 P0-2 修复引入的 bug）

    上一轮的守卫只写 `assert "checkpoint_thread_id" in source`，于是我把
    `service.chat(checkpoint_thread_id=str(payload.get(...)))` 加进
    `_execute_chat_run` 时——**那个函数作用域根本没有 `payload`**——
    测试照样绿，但运行到 `resume` 路径直接 `NameError`。

    更糟的是：`_execute_chat_run` 是**所有**对话的主执行段（不只 resume），
    所以常规对话也会炸。5 个 `test_chat_run_service` 测试当场红。

    本测试用 AST 做变量作用域检查：`_execute_chat_run` 里引用 `payload`
    即失败。
    """

    def test_execute_chat_run_does_not_reference_payload(self):
        import ast

        from internal.task import assistant_agent_tasks as mod

        source = inspect.getsource(mod._execute_chat_run)
        tree = ast.parse(
            source.replace("def _execute_chat_run(", "def _execute_chat_run(", 1)
        )
        # `_execute_chat_run` 的参数名集合
        fn = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_execute_chat_run"
        )
        params = {
            arg.arg for arg in (
                fn.args.args + fn.args.kwonlyargs
                + ([fn.args.vararg] if fn.args.vararg else [])
                + ([fn.args.kwarg] if fn.args.kwarg else [])
            )
        }
        assert "payload" not in params, "函数签名变了，本守卫需要更新"

        # 函数体内对 `payload` 的读取（Name 且非 Store）
        offenders = [
            node.lineno for node in ast.walk(fn)
            if isinstance(node, ast.Name)
            and node.id == "payload"
            and isinstance(node.ctx, ast.Load)
        ]
        assert not offenders, (
            f"_execute_chat_run 内第 {offenders} 行引用了 `payload`，"
            "但它不在函数作用域里（签名只有 req）→ 运行时会 NameError。"
            "应从 `req.checkpoint_thread_id` 等属性读。"
        )

    def test_checkpoint_thread_id_read_from_req(self):
        """必须从 req 读（它在 run_assistant_agent_chat 里装配）。"""
        from internal.task import assistant_agent_tasks as mod

        source = inspect.getsource(mod)
        assert 'getattr(req, "checkpoint_thread_id"' in source, (
            "没有从 req 读 checkpoint_thread_id"
        )
        assert 'req.checkpoint_thread_id = str(payload.get("checkpoint_thread_id")' in source, (
            "req 装配时没有把 payload 里的 checkpoint_thread_id 挂上去"
        )
