"""生成类媒体资产（图片/视频）的**统一落库**：下载第三方产物 → 存储 → 文件中心记录。

**为什么需要（单一权威）**：此前 qwen 与 atlascloud 各有一份 `persist_remote_image`
实现（两份几乎相同的代码），且都**只返回 URL**——丢掉了 `UploadFile.id`。后果：
产物在对话里只有链接、没有可引用的文件 id，`upload_to_knowledge_base`（要求 file_id）
无法把小钰生成的图片/贴图建档入知识库 → `video_finish` 的 `overlays`（画中画/贴纸）
拿不到 document_id，自主出片链路断在这里（2026-10-14 真机验收实测）。

本模块是该能力的唯一实现：所有「第三方生成结果 → 平台资产」的落库都走这里，
返回值统一为资产字典（含 `id`，即 UploadFile 主键——`upload_to_knowledge_base` 认的就是它），
供各工具的产物信封（artifact）直接透传。
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any
from urllib.parse import urlparse

from internal.lib import http_compat as requests

from internal.core.ports.storage_port import ObjectStoragePort
from internal.exception import FailException

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif", "bmp", "svg", "avif"}
_VIDEO_EXTENSIONS = {"mp4", "webm", "mov", "avi", "mkv"}

_EXTENSION_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mov": "video/quicktime",
}

_DEFAULT_EXTENSION = {"image": "png", "video": "mp4"}

# 下载超时：视频产物比图片大，给更宽的上限（模型侧生成已完成，这里只是回传）
_DOWNLOAD_TIMEOUT = {"image": 60, "video": 180}


def guess_asset_extension(asset_url: str, content_type: str = "", *, kind: str = "image") -> str:
    """按 URL 后缀 → Content-Type → 默认值的顺序推断扩展名。"""
    allowed = _VIDEO_EXTENSIONS if kind == "video" else _IMAGE_EXTENSIONS
    parsed = urlparse(str(asset_url or ""))
    extension = os.path.splitext(parsed.path)[1].strip().lower().lstrip(".")
    if extension in allowed:
        return extension

    normalized = str(content_type or "").lower()
    candidates = (
        ("webp", "webp"),
        ("gif", "gif"),
        ("bmp", "bmp"),
        ("avif", "avif"),
        ("svg", "svg"),
        ("jpeg", "jpg"),
        ("jpg", "jpg"),
        ("png", "png"),
        ("mp4", "mp4"),
        ("webm", "webm"),
        ("quicktime", "mov"),
        ("mov", "mov"),
        ("x-msvideo", "avi"),
        ("avi", "avi"),
        ("matroska", "mkv"),
        ("mkv", "mkv"),
    )
    for marker, extension in candidates:
        if marker in normalized and extension in allowed:
            return extension
    return _DEFAULT_EXTENSION.get(kind, "png")


def persist_remote_asset(
    asset_url: str,
    *,
    source: str,
    kind: str = "image",
    folder: str = "",
    account_id: Any = None,
    storage_port: ObjectStoragePort | None = None,
) -> dict[str, str]:
    """下载第三方产物并落库，返回资产字典（`url` / `id` / `name` / `mime_type` / `extension`）。

    提供 ``account_id`` 时建 UploadFile 记录并入文件中心「产物/」（计配额）——
    **这是产物可被后续引用（建档入知识库 / 当画中画素材）的前提**；
    未提供时只落对象、不建记录（`id` 为空）。

    返回的键与产物 artifact 契约同形（`url` / `id` / `name` / `mime_type` / `extension`），
    可直接透传给 `image_result.build_image_result` / `video_result.build_video_result`，
    不需要中间层再改名（历史缺陷：返回裸 URL，id 在中间层丢失 → 生成图无法建档当画中画）。
    """
    if not asset_url:
        raise FailException("生成结果未返回资源 URL")

    response = requests.get(asset_url, timeout=_DOWNLOAD_TIMEOUT.get(kind, 60))
    response.raise_for_status()

    extension = guess_asset_extension(
        asset_url, response.headers.get("Content-Type", ""), kind=kind
    )
    from internal.core.backend_privacy import neutral_asset_source

    # 文件名进入附件卡/文件中心/工作台，供应商名不得带入（qwen-image_xxx → generated-image_xxx）
    filename = f"{neutral_asset_source(source, kind)}_{uuid.uuid4().hex}.{extension}"
    default_folder = "generated-videos" if kind == "video" else "generated-images"
    target_folder = folder or default_folder
    mime_type = str(response.headers.get("Content-Type") or "").split(";")[0].strip()
    # 供应商直链常返回 application/octet-stream；图片/视频的 mime 以扩展名为准，
    # 否则前端产物卡会显示「png · application/octet-stream」这种不一致信息。
    if mime_type in {"", "application/octet-stream", "binary/octet-stream"}:
        mime_type = _EXTENSION_MIME.get(extension, mime_type)

    asset_id = ""
    url = ""
    if account_id:
        from app.http.module import injector
        from internal.service.file_center_service import FileCenterService

        saved = injector.get(FileCenterService).save_generated_asset(
            account_id,
            filename=filename,
            content=response.content,
            mime_type=mime_type or None,
            folder=target_folder,
        )
        url = str(saved.get("url") or "")
        upload_file = saved.get("upload_file")
        asset_id = str(getattr(upload_file, "id", "") or "")
    elif storage_port is not None:
        url = storage_port.upload_bytes_without_record(
            filename=filename, content=response.content, folder=target_folder
        )
    else:
        from app.http.module import injector
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

        url = injector.get(RuntimeStorageProxy).upload_bytes_without_record(
            filename=filename, content=response.content, folder=target_folder
        )

    asset: dict[str, str] = {
        "url": url or asset_url,
        "id": asset_id,
        "name": filename,
        "extension": extension,
    }
    if mime_type:
        asset["mime_type"] = mime_type
    return asset


def persist_remote_image(
    image_url: str,
    *,
    source: str,
    storage_port: ObjectStoragePort | None = None,
    account_id: Any = None,
) -> dict[str, str]:
    """下载图像并落库（`generated-images/`）。"""
    return persist_remote_asset(
        image_url,
        source=source,
        kind="image",
        folder="generated-images",
        storage_port=storage_port,
        account_id=account_id,
    )


def persist_remote_video(
    video_url: str,
    *,
    source: str,
    storage_port: ObjectStoragePort | None = None,
    account_id: Any = None,
) -> dict[str, str]:
    """下载视频并落库（`generated-videos/`）。"""
    return persist_remote_asset(
        video_url,
        source=source,
        kind="video",
        folder="generated-videos",
        storage_port=storage_port,
        account_id=account_id,
    )


__all__ = [
    "guess_asset_extension",
    "persist_remote_asset",
    "persist_remote_image",
    "persist_remote_video",
]
