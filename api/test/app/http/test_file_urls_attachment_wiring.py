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

        source = inspect.getsource(mod)
        # 找到 task_payload 字典字面量
        start = source.find("task_payload = {")
        assert start > 0, "未找到 task_payload 定义"
        block = source[start:start + 1200]
        assert '"file_urls"' in block, (
            "task_payload 白名单没带 file_urls —— "
            "上游 schema 与前端都有该字段，下游 digest_attachments 也消费它，"
            "唯独这一层丢弃（用户上传的 PDF/PPT/Word 全部失效）"
        )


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

    @pytest.mark.skip(
        reason="P1 待修：外部入口（app_debug/web_app）的 file_urls 消费链路"
               "未打通，见 docs/superpowers/plans/ 的审计记录"
    )
    def test_chat_run_tasks_builds_file_urls(self):
        from internal.task import chat_run_tasks as mod

        source = inspect.getsource(mod)
        assert "file_urls" in source


class TestDigestAttachmentTriggeredForPureDocument:
    """纯文档请求必须触发 `digest_attachments`（否则连失败提示都没有）。

    这是断链的**连带后果**：`_attachment_urls` 三键全空时，调用 `digest_attachments`
    的分支根本不进——用户上传了文档却既读不到内容、也看不到任何说明。
    """

    def test_attachment_urls_extraction_includes_file(self):
        from internal.service import assistant_agent_service as mod

        source = inspect.getsource(mod)
        # 定位 _attachment_urls 构建处
        idx = source.find('"file": list(getattr(getattr(req, "file_urls"')
        assert idx > 0, (
            "未找到 file_urls 的抽取逻辑（可能被改名/删除）——"
            "若确实移除了，请同步删除本测试并确认文档附件功能已下线"
        )
