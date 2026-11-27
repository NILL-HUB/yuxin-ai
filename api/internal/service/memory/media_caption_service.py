"""多模态记忆：图片 → 文本描述（只记描述，不建多模态向量库）。

设计取舍
--------
记忆的检索、embedding、衰减、冲突消解全部建立在**文本**之上。为了不引入
CLIP 一类多模态向量库与第二套索引，图片只做「一次视觉理解 → 文本 caption」，
caption 随记忆正文一起 embedding。命中记忆后原图 URL 从 metadata 取回展示。

成本与降级
----------
- 每轮最多处理 ``MAX_IMAGES`` 张；
- 单张失败（下载/模型/超时）只跳过该图，不影响其余记忆写入；
- 未配置视觉模型时返回空 caption，记忆正文退化为「用户发送了 N 张图片」。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

MAX_IMAGES = 3
MAX_CAPTION_CHARS = 300

CAPTION_PROMPT = (
    "用 1-2 句中文描述这张图片的主要内容（主体、场景、可辨认的文字），"
    "用于用户长期记忆检索；不要臆测图片里没有的信息。"
)


class MediaCaptionService:
    """把图片转成简短文本描述（同步，供 Celery 记忆写入任务调用）。"""

    def captions(self, image_urls: list[str] | None) -> list[str]:
        urls = [str(url or "").strip() for url in (image_urls or [])]
        urls = [url for url in urls if url][:MAX_IMAGES]
        if not urls:
            return []

        # 延迟导入：避免记忆写入模块在无视觉依赖时加载工具链
        from internal.core.tools.builtin_tools.providers.vision_tools.vision_analyze import (
            _resolve_image_data_uri,
        )
        from internal.core.vision.vision_invoke import invoke_vision_model

        results: list[str] = []
        for url in urls:
            try:
                data_uri = _resolve_image_data_uri(url)
                text = str(invoke_vision_model(data_uri, CAPTION_PROMPT) or "").strip()
                text = " ".join(text.split())[:MAX_CAPTION_CHARS]
                if text:
                    results.append(text)
            except Exception:
                logger.warning(
                    "图片记忆 caption 失败（跳过该图）url=%s", url[:120], exc_info=True
                )
        return results

    @staticmethod
    def build_content(
        query: str,
        ai_response: str,
        captions: list[str],
        image_count: int,
    ) -> str:
        """把 caption 拼进记忆正文（保持 User/Assistant 结构便于抽取）。"""
        media = ""
        if captions:
            media = "\n[图片] " + "；".join(captions)
        elif image_count > 0:
            media = f"\n[图片] 用户发送了 {image_count} 张图片（未能生成描述）"
        return f"User: {query}{media}\nAssistant: {ai_response}"

    @staticmethod
    def as_metadata(image_urls: list[str] | None, captions: list[str]) -> dict[str, Any]:
        return {
            "image_urls": list(image_urls or []),
            "image_captions": list(captions),
        }
