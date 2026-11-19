"""工具结果里的图片 URL 提取（视觉闭环的唯一入口）。

为什么需要：GUI/浏览器/绘图类工具返回的截图目前只是文本（`screenshot_url` 或
markdown 图片），主模型看不到；把它们提升为多模态 content block 后，模型才能
「看图选号」而不是盲猜坐标。

提取口径与 `DeepTimelineMiddleware` 的前端 artifact 保持一致（同三组正则），
避免出现「用户能看到图、模型看不到」或反之的口径分裂。
"""

from __future__ import annotations

import json
import re
from typing import Any

# 与 deep_timeline_middleware 同源的三组模式（markdown / 中文标签 / 裸图片 URL）
_IMAGE_PATTERNS = (
    r"!\[[^\]]*]\((https?://[^\s)]+)\)",
    r"图片\s*\d+\s*:\s*(?:\n\s*)?URL\s*:\s*(https?://[^\s)]+)",
    r"https?://[^\s<>()]+?\.(?:png|jpg|jpeg|gif|webp|bmp|svg|tiff|tif|avif)(?:\?[^\s<>()]*)?",
)

# 优先从结构化字段取（GUI 截图的稳定契约）
_STRUCTURED_KEYS = ("screenshot_url", "image_url", "image_urls", "screenshot")


def extract_tool_result_image_urls(content: Any, *, limit: int = 2) -> list[str]:
    """从工具结果（JSON 字符串 / dict / 纯文本）提取图片 URL，去重且限量。"""
    if limit <= 0 or content is None:
        return []
    payload: Any = content
    if isinstance(content, str):
        stripped = content.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                payload = json.loads(stripped)
            except Exception:
                payload = content
    urls: list[str] = []
    seen: set[str] = set()

    def _add(value: Any) -> None:
        url = str(value or "").strip()
        if not url or not url.lower().startswith(("http://", "https://")):
            return
        if url in seen:
            return
        seen.add(url)
        urls.append(url)

    if isinstance(payload, dict):
        for key in _STRUCTURED_KEYS:
            value = payload.get(key)
            if isinstance(value, str):
                _add(value)
            elif isinstance(value, list):
                for item in value:
                    _add(item)
        results = payload.get("results")
        if isinstance(results, list):
            for item in results:
                if not isinstance(item, dict):
                    continue
                for key in ("screenshot_url", "image_url"):
                    _add(item.get(key))
    if not urls:
        text = content if isinstance(content, str) else json.dumps(payload, ensure_ascii=False, default=str)
        for pattern in _IMAGE_PATTERNS:
            for match in re.findall(pattern, text or "", flags=re.IGNORECASE | re.DOTALL):
                # 裸 URL 正则可能把 JSON 的结束引号/括号吃进来，先去尾再入库
                _add(str(match or "").strip().rstrip(".,;)]}\"'"))
                if len(urls) >= limit:
                    break
            if len(urls) >= limit:
                break
    return urls[:limit]
