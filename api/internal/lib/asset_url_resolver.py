"""存储 URL 统一刷新：数据库里可能存着已过期/未签名的存储访问 URL。

背景（2026-11-04 用户实测）：应用图标与消息里的图片全部不显示。生成并没有失败，
但 `get_file_url()` 返回 1 小时有效的预签名 URL，写入 `app.icon` / 消息文本后不会
再续签；一小时后浏览器直接拿到 403。这里按对象 key 重新签名，作为所有读路径的
**单一刷新入口**。

两类后端都要覆盖：
- COS：`https://<bucket>.cos.<region>.myqcloud.com/<key>?q-signature=...`
- 本地存储：`/storage/local/<key>?exp=...&sig=...`（同样 1 小时过期；
  历史数据里还可能是**完全没签名**的裸路径，直接 403）
"""

from __future__ import annotations

import logging
import re
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

# 绝对 http(s) URL 与本地存储相对路径都是可刷新的对象地址
_URL_PATTERN = re.compile(r"(?:https?://[^\s<>\"')]+|/storage/local/[^\s<>\"')]+)")

_LOCAL_STORAGE_PREFIX = "/storage/local/"


def _is_cos_signed_url(parsed) -> bool:
    host = (parsed.hostname or "").lower()
    query = parsed.query or ""
    return (
        "q-signature" in query
        or host.endswith(".myqcloud.com")
        or ".cos." in host
    )


def _local_storage_key(value: str) -> str:
    """从本地存储 URL（绝对或相对）中提取对象 key；非本地存储返回空串。"""
    raw = str(value or "").strip()
    if raw.lower().startswith(("http://", "https://")):
        path = urlparse(raw).path
    else:
        path = raw.split("?", 1)[0].split("#", 1)[0]
    if not path.startswith(_LOCAL_STORAGE_PREFIX):
        return ""
    return unquote(path[len(_LOCAL_STORAGE_PREFIX):])


def refresh_asset_url(value: str | None) -> str:
    """按对象 key 重新签名存储 URL；不认识的 URL 原样返回。"""
    text = str(value or "").strip()
    if not text:
        return text

    local_key = _local_storage_key(text)
    if local_key:
        try:
            from internal.service.storage.local_storage_service import LocalStorageService

            signed = LocalStorageService.get_file_url(local_key)
            # 原本是绝对地址（带 API host）时保留 origin，避免跨域部署下丢主机
            if text.lower().startswith(("http://", "https://")) and signed.startswith("/"):
                parsed = urlparse(text)
                signed = f"{parsed.scheme}://{parsed.netloc}{signed}"
            return signed
        except Exception:
            logger.warning("刷新本地存储 URL 签名失败，保留原地址: %s", text[:120], exc_info=True)
            return text

    if not text.lower().startswith(("http://", "https://")):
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
    """替换一段文本里的存储 URL（markdown 图片/链接、裸链接、本地相对路径）。"""
    value = str(text or "")
    if not value:
        return value
    return _URL_PATTERN.sub(lambda match: refresh_asset_url(match.group(0)), value)


def refresh_history_asset_urls(messages: list | None) -> list:
    """刷新历史消息里的图片 URL（结构化 ``image_url`` 块 + 文本里的链接）。

    ## 为什么需要（2026-11-30 生产故障，run 9f917fdb）

    用户在会话里传过图，历史消息里留下 `get_file_url()` 返回的**1 小时**预签名
    URL。一小时后回来问任何问题（哪怕与图无关），上游模型供应商会去取那张图，
    拿到 HTTP 403 就直接拒绝**整个请求**：

        messages[1].content[1]: The image URL answered HTTP 403.
        Send a public https image URL, or the image inline as a base64 data URL

    用户看到的是「什么都没做，整个对话突然不能用了」，只能换新会话绕开。

    这是文本侧 `refresh_asset_urls_in_text` 的同类洞：那条只处理纯文本，
    而对话历史里的图片是 LangChain 的 ``image_url`` 内容块。两者都收在
    本模块（**URL 刷新的单一权威入口**），不另起第二套实现。

    设计约束：
    - 不修改原消息对象（LangGraph checkpoint 会比对消息，原地改会污染状态）；
    - 认不出的 URL（公网直链、data URI）原样保留，交给上游自己处理；
    - 单条刷新失败不影响其它消息（尽力而为，宁可保留旧 URL 也不要抛错）。
    """
    if not messages:
        return messages or []

    from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

    def _refresh_block(block):
        if not isinstance(block, dict):
            return block
        image = block.get("image_url")
        if isinstance(image, str):
            return {**block, "image_url": refresh_asset_url(image)}
        if isinstance(image, dict):
            url = image.get("url")
            if isinstance(url, str) and url:
                return {**block, "image_url": {**image, "url": refresh_asset_url(url)}}
        return block

    refreshed: list = []
    for message in messages:
        try:
            content = getattr(message, "content", None)
            if isinstance(content, str):
                new_content = refresh_asset_urls_in_text(content)
            elif isinstance(content, list):
                new_content = [_refresh_block(block) for block in content]
            else:
                refreshed.append(message)
                continue
            if new_content == content:
                refreshed.append(message)
                continue
            if not isinstance(message, BaseMessage):
                refreshed.append(message)
                continue
            # model_copy 产生新对象，避免改动 checkpoint 中的原始消息
            refreshed.append(message.model_copy(update={"content": new_content}))
        except Exception:
            logger.warning(
                "刷新历史消息图片 URL 失败，保留原消息", exc_info=True
            )
            refreshed.append(message)
    return refreshed
