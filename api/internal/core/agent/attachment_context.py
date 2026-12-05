"""附件预处理（音频/视频/文档 → 本轮上下文文本）——**唯一实现**。

## 为什么抽出来（2026-12-05 审计）

附件 digest 逻辑原本内联在 `AssistantAgentService.chat()` 里，于是：

| 入口 | 是否支持文档附件 |
|---|---|
| 首页助手（`/assistant-agent/chat`） | ✅ 完整（audio/video/file 三路） |
| 应用调试（`app_debug_service`） | ❌ **只认 image_urls** |
| 公开应用（`web_app_service`） | ⚠️ 只在记忆写入用它（audio/video），`file_urls` 完全没读 |

三套 schema 都声明了 `file_urls`，前端也在发，但**两个外部入口从未实现解析**。
用户在这些入口上传 PDF/PPT/Word 后，Agent 读不到内容——和主入口 P0-1
是同一类「声明了但没接线」，只是这里更彻底（连消费逻辑都没有）。

## 单一权威

本模块是「附件 → 本轮上下文文本」的**唯一实现**。三个入口都调
`prepare_attachment_context()`：

```python
result = prepare_attachment_context(
    req=req, account_id=..., device_id=..., session_id=...,
)
# result.text          → 渲染好的附件块（拼进 query 前）
# result.notes         → 降级说明（下发给前端）
# result.document_names → 文档显示名（记忆写入用）
# result.keyframes     → 抽出的关键帧 URL（并入本轮图片）
```

禁止在入口里再写第二套 digest 调用（本仓库「禁止第二套实现」）。
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class AttachmentContext:
    """附件预处理结果。"""

    #: 渲染好的附件块（拼在用户 query 之前；为空表示无附件或全部失败）
    text: str = ""
    #: 降级说明（分层摘要 / 部分页识别失败 / 整体解析失败）——下发给前端，不静默
    notes: list[str] = field(default_factory=list)
    #: 文档显示名（供记忆写入记录「用户发过哪些文档」）
    document_names: list[str] = field(default_factory=list)
    #: 抽出的视频关键帧 URL（并入本轮图片，让主模型能看到画面）
    keyframes: list[str] = field(default_factory=list)


def _field_data(req, name: str) -> list[str]:
    """从 Form/SimpleNamespace 形态的 req 取列表字段（统一容错）。"""
    field_obj = getattr(req, name, None)
    raw = getattr(field_obj, "data", field_obj) if field_obj is not None else None
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item or "").strip()]


def prepare_attachment_context(
    *,
    req,
    account_id: str,
    device_id: str = "",
    session_id: str = "",
) -> AttachmentContext:
    """把本轮附件（音频/视频/文档）解析成可注入上下文的文本。

    设计约束（沿用主链路既有语义）：
    - **失败绝不阻断主流程**：任何异常都返回空 text + 一条 notes；
    - **只处理 audio/video/file**：图片走模型多模态能力，不需要文本化；
    - **keyframes 并入图片**：视频抽出的关键帧作为图片输入，让主模型看得到画面。

    Args:
        req: 请求对象（`AssistantAgentChat` / `DebugChatReq` / `WebAppChatReq`
            或 `SimpleNamespace`，只要有 `*_urls.data` 形态即可）。
        account_id: 账号 id（附件读取的权限主体）。
        device_id: 会话绑定的桌面设备（`local://` 本机文件需要）。
        session_id: 会话 id（用户主动选的本机文件会登记目录可读范围，带 TTL）。

    Returns:
        `AttachmentContext`；无 audio/video/file 时返回全空对象（零成本）。
    """
    audio_urls = _field_data(req, "audio_urls")
    video_urls = _field_data(req, "video_urls")
    file_urls = _field_data(req, "file_urls")
    if not (audio_urls or video_urls or file_urls):
        # 无这三类附件 → 直接返回，不 import 重依赖、不算 digest
        return AttachmentContext()

    try:
        from internal.core.agent.attachment_digest import (
            digest_attachments,
            render_attachment_block,
            resolve_document_name,
        )

        started = time.perf_counter()
        digest = digest_attachments(
            audio_urls=audio_urls,
            video_urls=video_urls,
            file_urls=file_urls,
            account_id=str(account_id),
            device_id=str(device_id or ""),
            session_id=str(session_id or ""),
        )
        text = render_attachment_block(digest)
        notes = list(digest.notes)
        keyframes = list(digest.keyframes or [])

        # 文档显示名：优先 upload_file 记录里的 name，查不到退回 key 的文件名
        names: list[str] = []
        for key in file_urls:
            raw = str(key or "")
            try:
                if raw.startswith("local://"):
                    names.append(os.path.basename(raw[len("local://"):]) or raw)
                else:
                    names.append(resolve_document_name(raw, account_id=str(account_id)))
            except Exception:
                names.append(raw.rsplit("/", 1)[-1] or raw)

        logger.info(
            "附件预处理完成：audio=%d video=%d file=%d text=%d字 keyframes=%d 耗时=%.1fs",
            len(audio_urls), len(video_urls), len(file_urls),
            len(text), len(keyframes), time.perf_counter() - started,
        )
        return AttachmentContext(
            text=text, notes=notes, document_names=names, keyframes=keyframes,
        )
    except Exception:
        # 附件解析失败绝不影响主流程：用户至少能得到「附件没解析成功」的答复
        logger.warning("附件预处理失败（继续无附件执行）", exc_info=True)
        return AttachmentContext(
            text="",
            notes=["附件解析失败，本轮未读取附件内容"],
        )
