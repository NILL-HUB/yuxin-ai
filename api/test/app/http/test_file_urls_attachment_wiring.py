"""文档附件（`file_urls`）在主链路必须真正送达（2026-12-05 审计修复）。

## 断链（P0，影响用户上传的 PDF/PPT/Word 全部失效）

用户上传文档后，前台显示上传成功、消息里也有附件，但 Agent 完全读不到内容。
原因是**中间层白名单式重建把 `file_urls` 丢了**——而上下游全都就绪：

| 层 | 状态 | 证据 |
|---|---|---|
| schema | ✅ 有字段 + 校验（≤5 条） | `assistant_agent_schema.py:29` / `:98` |
| 前端 | ✅ 确实在发 | `shared/services/assistant-agent.ts:48` |
| 主入口 payload | ❌ **白名单漏了** | `schedule_assistant_routes.py:41` 只挑 8 个字段 |
| Celery task | ❌ **req 装配漏了** | `assistant_agent_tasks.py:679` 只设 audio/video |
| 下游消费 | ✅ 有实现 | `assistant_agent_service.py:4431` → `digest_attachments(file_urls=...)` |
| 文档承诺 | ✅ 明确 | `docs/api/conversation-attachments-api.md:101,117` |

更隐蔽的后果：因为 `_attachment_urls["file"]` 恒为空，`digest_attachments`
根本不会被触发（`if audio or video or file` 三条件对纯文档请求全是假），
**连「附件解析失败」的提示都不会出**——用户以为附件被读了。

## 修复口径

三处平行断点一并补（不能只修主入口）：
1. 主入口 `task_payload` 白名单加 `file_urls`
2. Celery task `req` 装配加 `req.file_urls.data`
3. run 化外部入口 `chat_run_tasks._build_req` 同步补
"""

from __future__ import annotations

import inspect

import pytest


class TestMainEntryPayloadCarriesFileUrls:
    """主入口 `task_payload` 必须透传 `file_urls`。"""

    def test_task_payload_includes_file_urls(self):
        from app.http import schedule_assistant_routes as mod
        from internal.service.chat_run_dispatch_service import ChatRunDispatchService

        builder = inspect.getsource(ChatRunDispatchService.build_task_payload)
        assert '"file_urls"' in builder, (
            "统一 task_payload 构造没带 file_urls —— "
            "上游 schema 与前端都有该字段，下游 digest_attachments 也消费它，"
            "唯独这一层丢弃（用户上传的 PDF/PPT/Word 全部失效）"
        )
        source = inspect.getsource(mod)
        assert "ChatRunDispatchService.build_task_payload(" in source
        assert "file_urls=list(payload.get(\"file_urls\") or [])" in source


class TestCeleryTaskMountsFileUrls:
    """Celery task 从 payload 重建 req 时必须装配 `file_urls`。"""

    def test_req_file_urls_assigned(self):
        from internal.task import assistant_agent_tasks as mod

        source = inspect.getsource(mod)
        assert "req.file_urls.data" in source, (
            "Celery task 没有把 payload 里的 file_urls 装进 req —— "
            "即便主入口透传了，worker 侧仍看不到文档附件"
        )


class TestExternalEntryCarriesFileUrls:
    """run 化外部入口（app_debug / web_app）的 req 装配也要带 file_urls。

    ## 当前状态（P1 未修，显式 skip 而非隐藏）

    外部入口（`app_debug` / `web_app`）走的是**另一套 schema**
    （`app_schema.DebugChatReq` / `web_app_schema.WebAppChatReq`），
    它们各自声明了 `file_urls` 但 `_build_req` 不装配、service 也不消费。

    这与主入口是**同一根因的三处平行断点**，但修复面更大（要动两套外部
    schema 的消费链路 + `AppDebugService` / `WebAppService` 的附件逻辑），
    因此**单独作为 P1 任务**，不混在本次 P0 修复里。

    本测试用 skip 保留「已知缺口」的事实记录，避免被误认为已修。
    """

    def test_chat_run_tasks_builds_file_urls(self):
        """run 化外部入口的 req 装配也要带 file_urls（2026-12-05 已修）。

        外部入口（app_debug / web_app）走 `chat_run_tasks._build_req`，
        它此前只装配 image/audio/video/reasoning_effort —— 附件在 run 化入口
        彻底消失。现与主入口对齐。
        """
        from internal.task import chat_run_tasks as mod

        source = inspect.getsource(mod)
        assert "file_urls" in source, (
            "chat_run_tasks._build_req 没装配 file_urls —— "
            "外部入口上传的文档读不到（与主入口同一根因）"
        )


class TestDigestAttachmentTriggeredForPureDocument:
    """纯文档请求必须触发 `digest_attachments`（否则连失败提示都没有）。

    这是断链的**连带后果**：`_attachment_urls` 三键全空时，调用 `digest_attachments`
    的分支根本不进——用户上传了文档却既读不到内容、也看不到任何说明。
    """

    def test_attachment_urls_extraction_includes_file(self):
        """纯文档请求必须能触发附件解析（否则连失败提示都没有）。

        2026-12-05 重构：抽取逻辑从 `assistant_agent_service` 内联搬到
        `internal/core/agent/attachment_context.py`（唯一实现）。本断言随之
        指向新位置——它验的是「file_urls 确实进入 digest」，不是「写在哪个文件」。
        """
        from internal.core.agent import attachment_context as mod

        source = inspect.getsource(mod)
        assert 'file_urls=file_urls' in source, (
            "附件预处理没把 file_urls 传给 digest——"
            "纯文档请求不会触发解析，用户连「解析失败」提示都看不到"
        )
        assert '_field_data(req, "file_urls")' in source, (
            "没有从 req 读取 file_urls"
        )


class TestSharedAttachmentContextIsSingleSource:
    """三个入口必须共用 `attachment_context.prepare_attachment_context`。

    ## 为什么（2026-12-05 审计）

    附件 digest 原本内联在 `AssistantAgentService.chat()`，于是两个外部入口
    从未实现文档解析：`app_debug_service` 只认 `image_urls`，
    `web_app_service` 只在记忆写入用到 audio/video、`file_urls` 完全没读。

    三套 schema 都声明了 `file_urls`、前端也在发 → 用户在外部队列上传文档
    后 Agent 读不到内容，而且是**静默**的。

    修复口径：抽取 `internal/core/agent/attachment_context.py` 作为唯一实现，
    三个入口都调它。本测试锁定「没有人再写第二套」。
    """

    def test_main_entry_uses_shared_helper(self):
        from internal.service import assistant_agent_service as mod

        source = inspect.getsource(mod)
        assert "prepare_attachment_context" in source, (
            "主链路没走共享附件预处理——会出现「首页与应用调试行为不一致」"
        )

    def test_app_debug_uses_shared_helper(self):
        from internal.service import app_debug_service as mod

        source = inspect.getsource(mod)
        assert "prepare_attachment_context" in source, (
            "应用调试入口没有附件预处理——上传的 PDF/PPT/Word 读不到内容（静默失效）"
        )

    def test_web_app_uses_shared_helper(self):
        from internal.service import web_app_service as mod

        source = inspect.getsource(mod)
        assert "prepare_attachment_context" in source, (
            "公开应用入口没有附件预处理——上传的 PDF/PPT/Word 读不到内容（静默失效）"
        )

    def test_helper_is_the_only_digest_call_site(self):
        """除共享模块外，service 层不应再有直接 `digest_attachments(` 调用。"""
        from internal.service import assistant_agent_service as svc_mod
        from internal.service import app_debug_service as debug_mod
        from internal.service import web_app_service as web_mod

        offenders = []
        for mod in (svc_mod, debug_mod, web_mod):
            if "digest_attachments(" in inspect.getsource(mod):
                offenders.append(mod.__name__)
        assert not offenders, (
            f"这些模块直接调了 digest_attachments：{offenders}——"
            "应统一走 attachment_context.prepare_attachment_context（唯一实现）"
        )


class TestResumePreservesAttachments:
    """断点续跑必须保留原附件（2026-12-05 前端审计发现）。

    ## 断链

    resume 路由重建 payload 时写死：

    ```python
    payload = {
        "query": ..., "conversation_id": ...,
        "image_urls": [],       # ← 空
        "device_id": None,      # ← 空
        "reasoning_effort": "", "resume": True,
    }
    ```

    且 `/assistant-agent/chat/runs/<id>/resume` 的 payload 里**完全没有**
    audio/video/file_urls。而 `set_request` 只存了 `query` + `conversation_id`。

    **用户可见后果**：带图/带附件的任务失败后点「继续执行」，
    原附件全部丢失 —— Agent 在"没有素材"的状态下重跑，往往直接失败或答非所问。

    ## 修复口径

    `set_request` 与 `dispatch` 同源记录附件（image/audio/video/file + device_id），
    resume 路由把它们读回来。
    """

    def test_set_request_records_attachments(self):
        from internal.service.chat_run_service import ChatRunService

        source = inspect.getsource(ChatRunService.set_request)
        for field in ("image_urls", "audio_urls", "video_urls", "file_urls"):
            assert field in source, (
                f"set_request 没有记录 {field} —— "
                "续跑时无法恢复附件（带素材的任务续跑会丢素材）"
            )

    def test_resume_payload_reads_back_attachments(self):
        from app.http import schedule_assistant_routes as mod

        source = inspect.getsource(mod)
        idx = source.find('"resume": True')
        assert idx > 0
        window = source[max(0, idx - 900): idx + 900]
        assert "image_urls" in window and 'status.get("image_urls")' in window, (
            "resume 路由没从 status 读回 image_urls —— 带图续跑会丢图"
        )
        assert 'status.get("file_urls")' in window, (
            "resume 路由没从 status 读回 file_urls —— 带文档续跑会丢文档"
        )


class TestQueuePreservesAttachments:
    """会话队列必须保留文档附件（2026-12-05 前端审计发现）。

    ## 断链

    `ChatQueueService.enqueue()` 只有 image/audio/video；队列入队路由也不透传
    `file_urls`；`dispatch_next_from_queue` 从队列项派发时不读它。

    **用户可见后果**：带 PDF 选择「排队等待」（上一轮还在跑）时，
    文档被**静默丢弃** —— 下一轮 Agent 看不到文档，用户以为传上去了。

    这条链路有三段，缺一不可：
    enqueue（存）→ 路由（透传）→ dispatch（派发时读回）。
    """

    def test_enqueue_accepts_file_urls(self):
        from internal.service.chat_queue_service import ChatQueueService

        params = inspect.signature(ChatQueueService.enqueue).parameters
        assert "file_urls" in params, "enqueue 不接收 file_urls —— 排队时文档被丢弃"

    def test_enqueue_item_stores_file_urls(self):
        from internal.service.chat_queue_service import ChatQueueService

        source = inspect.getsource(ChatQueueService.enqueue)
        assert '"file_urls"' in source, "enqueue 的 item 没有存 file_urls"

    def test_dispatch_reads_file_urls_from_queue_item(self):
        from internal.service import chat_run_dispatch_service as mod

        source = inspect.getsource(mod)
        assert 'item.get("file_urls")' in source, (
            "dispatch_next_from_queue 没从队列项读 file_urls —— 入队时存了也白存"
        )

    def test_queue_route_passes_file_urls(self):
        from app.http import schedule_assistant_routes as mod

        source = inspect.getsource(mod)
        # 队列入队调用处
        idx = source.find("service.enqueue")
        assert idx > 0
        window = source[idx: idx + 900]
        assert 'payload.get("file_urls")' in window, (
            "队列入队路由没透传 file_urls"
        )
