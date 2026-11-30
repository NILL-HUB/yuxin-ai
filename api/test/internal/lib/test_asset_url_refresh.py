"""历史消息里的图片 URL 必须刷新，否则过期签名让整轮对话 400。

## 真实故障（2026-11-30 生产，run 9f917fdb）

qa5 上传过一张图（对话里留下 COS 预签名 URL，1 小时有效）。一小时后
在同一会话里问「帮我做一份家庭装修预算分配方案」——**与图片毫无关系**——
模型 API 直接返回 400：

    messages[1].content[1]: The image URL answered HTTP 403.
    Send a public https image URL, or the image inline as a base64 data URL

因为 `bundle.recent_messages` 里的历史图片仍是那一小时前的签名 URL，
上游供应商取图拿到 403 就拒绝整个请求（不是跳过该图，是整轮失败）。

用户的体验是「什么都没做，忽然整个对话不能用了」，且只能换新会话绕开。

## 修复位置的选择

`asset_url_resolver` 已经是「URL 刷新的单一权威入口」，但它只处理**文本**；
history 里的图片是结构化 `HumanMessage(content=[{"type": "image_url", ...}])`。
因此不能新写一套，而是扩展这个单一入口支持消息列表，并在 history 出口调用。
"""
from internal.lib.asset_url_resolver import refresh_asset_url, refresh_asset_urls_in_text


def test_refresh_asset_urls_in_text_rewrites_local_storage(monkeypatch):
    """文本里的本地存储相对路径按 key 重签。"""
    monkeypatch.setattr(
        "internal.service.storage.local_storage_service.LocalStorageService.get_file_url",
        classmethod(lambda cls, key: f"/storage/local/{key}?exp=999&sig=new"),
    )
    text = "看这张图 ![img](/storage/local/chat/2026/a.png?exp=1&sig=old)"
    out = refresh_asset_urls_in_text(text)
    assert "exp=999" in out
    assert "exp=1" not in out


def test_refresh_asset_url_keeps_unknown_url(monkeypatch):
    """不认识的外链原样返回（不能乱改第三方地址）。"""
    url = "https://example.com/foo.png"
    assert refresh_asset_url(url) == url


def _image_block(url: str) -> dict:
    return {"type": "image_url", "image_url": {"url": url}}


def test_refresh_history_images_rewrites_image_blocks(monkeypatch):
    """历史消息里的 image_url 块必须被重签（否则整轮 400）。"""
    from internal.lib.asset_url_resolver import refresh_history_asset_urls

    monkeypatch.setattr(
        "internal.service.storage.local_storage_service.LocalStorageService.get_file_url",
        classmethod(lambda cls, key: f"/storage/local/{key}?exp=999&sig=fresh"),
    )

    from langchain_core.messages import AIMessage, HumanMessage

    history = [
        HumanMessage(
            content=[
                {"type": "text", "text": "这张图是什么"},
                _image_block("/storage/local/chat/old.png?exp=1&sig=stale"),
            ]
        ),
        AIMessage(content="是一个红色的 SALE 标志"),
    ]
    refreshed = refresh_history_asset_urls(history)

    blocks = refreshed[0].content
    image_url = blocks[1]["image_url"]["url"]
    assert "exp=999" in image_url, f"图片 URL 未刷新：{image_url}"
    assert "sig=stale" not in image_url
    # 文本部分不受影响
    assert blocks[0]["text"] == "这张图是什么"
    # 纯文本消息原样保留
    assert refreshed[1].content == "是一个红色的 SALE 标志"


def test_refresh_history_images_keeps_external_urls(monkeypatch):
    """已经是公网直链（非本系统存储）的图片不应被改写。"""
    from internal.lib.asset_url_resolver import refresh_history_asset_urls
    from langchain_core.messages import HumanMessage

    external = "https://cdn.example.com/public/pic.png"
    history = [HumanMessage(content=[_image_block(external)])]
    refreshed = refresh_history_asset_urls(history)
    assert refreshed[0].content[0]["image_url"]["url"] == external
