"""图片压缩（单一权威入口）。

## 为什么单独成模块（2026-12-04）

压缩逻辑原先私有在 `core/language_model/entities/model_entity.py`
（`_compress_image_for_llm`）。附件 digest 层（PDF 逐页渲染、PPT 内嵌图、视频关键帧）
也需要同一套压缩，若各自复制一份，就会出现「同一个 1280px/q85 参数散落多处、
改一处忘另一处」的漂移。此模块是**唯一实现**，两处共用。

## 参数为何是 1280px / q85

来自线上实测：生成图常是 2~4MB PNG，base64 后请求体膨胀 5MB+，会触发上游体积限制
（opencode 400 media_fetch_failed）。缩到 1280px JPEG 后通常只剩 100~300KB，
而视觉模型对 1280px 的识别效果与原始 4K 无显著差异（细节损失可接受，原图另有存档）。
"""

from __future__ import annotations

import logging
from io import BytesIO

logger = logging.getLogger(__name__)

# 视觉模型输入的边长上限（像素）
MAX_EDGE = 1280
# JPEG 质量
JPEG_QUALITY = 85
# 超过该体积才压缩（小图压缩反而可能变大）
COMPRESS_THRESHOLD = 384 * 1024


def compress_image_bytes(content: bytes, mime_type: str = "") -> tuple[bytes, str]:
    """把图片压到 `MAX_EDGE` 边长内的 JPEG；失败或无需压缩时原样返回。

    返回 `(字节, mime_type)`。**永不抛错**——压缩失败一律回退原图，
    因为「图片稍大」远好过「整轮对话因压缩异常而失败」。
    """
    if not content:
        return content, mime_type
    if len(content) <= COMPRESS_THRESHOLD:
        return content, mime_type
    try:
        from PIL import Image

        image = Image.open(BytesIO(content))
        # 保留透明度信息：直接转 RGB 会让 PNG 透明区变黑
        has_alpha = image.mode in ("RGBA", "LA") or (
            image.mode == "P" and "transparency" in image.info
        )
        if has_alpha:
            # 透明图铺白底后转 RGB（视觉模型不需要透明通道）
            background = Image.new("RGB", image.size, (255, 255, 255))
            converted = image.convert("RGBA")
            background.paste(converted, mask=converted.split()[-1])
            image = background
        elif image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.thumbnail((MAX_EDGE, MAX_EDGE))
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        compressed = buffer.getvalue()
        if compressed and len(compressed) < len(content):
            return compressed, "image/jpeg"
    except Exception:  # noqa: BLE001 - 压缩失败用原图，绝不阻断主流程
        logger.debug("图片压缩失败，使用原图", exc_info=True)
    return content, mime_type


def compress_image_to_data_uri(content: bytes, mime_type: str = "") -> str:
    """压缩并编码为 data URI（供视觉模型直接消费）。失败返回空串。"""
    import base64

    if not content:
        return ""
    compressed, resolved_mime = compress_image_bytes(content, mime_type)
    resolved_mime = resolved_mime or "image/jpeg"
    return f"data:{resolved_mime};base64,{base64.b64encode(compressed).decode('ascii')}"
