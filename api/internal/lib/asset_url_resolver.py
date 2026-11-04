"""存储 URL 统一刷新：数据库里可能存着已过期的 COS 预签名 URL。

背景（2026-11-04 用户实测）：应用图标与消息里的图片全部不显示。生成并没有失败，
但 `get_file_url()` 返回 1 小时有效的预签名 URL，写入 `app.icon` / 消息文本后不会
再续签；一小时后浏览器直接拿到 403。这里按对象 key 重新签名，作为所有读路径的
**单一刷新入口**。
"""

from __future__ import annotations

import logging
import re
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

_URL_PATTERN = re.compile(r"https?://[^\s<>\"')]+")


def _is_cos_signed_url(parsed) -> bool:
    host = (parsed.hostname or "").lower()
    query = parsed.query or ""
    return (
        "q-signature" in query
        or host.endswith(".myqcloud.com")
        or ".cos." in host
    )


def refresh_asset_url(value: str | None) -> str:
    """若 value 是 COS URL，则按对象 key 重新签名；其他 URL 原样返回。"""
    text = str(value or "").strip()
    if not text or not text.lower().startswith(("http://", "https://")):
        return text
    try:
        parsed = urlparse(text)
        if not _is_cos_signed_url(parsed):
            return text
        key = unquote(parsed.path.lstrip("/"))
        if not key:
            return text
        from internal.service.cos_service import CosService

        refreshed = CosService.get_file_url(key)
        return refreshed or text
    except Exception:
        logger.warning("刷新存储 URL 签名失败，保留原地址: %s", text[:120], exc_info=True)
        return text


def refresh_asset_urls_in_text(text: str | None) -> str:
    """替换一段文本里的 COS URL（markdown 图片/链接、裸链接）。"""
    value = str(text or "")
    if not value:
        return value
    return _URL_PATTERN.sub(lambda match: refresh_asset_url(match.group(0)), value)
