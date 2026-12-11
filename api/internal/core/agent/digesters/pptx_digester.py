"""PPT/PPTX → 结构化文字（每页文字全文 + 内嵌图片的视觉描述）。

## 为什么不用「整页渲染成图」

整页渲染需要 LibreOffice（`soffice`），**容器内没有**。引入 LibreOffice 会让镜像膨胀
数百 MB，且启动慢、并发差。所以走：

1. `python-pptx` 逐页提取**文字框全文**（标题、正文、备注、表格）——文字零损失
2. 提取每页**内嵌图片**，压缩后交视觉模型描述
3. 图片的位置关系用「第 N 页第 M 张图」保留，不至于完全丢失版式语义

代价：形状/箭头等纯矢量元素与图片的精确版面关系拿不到。对「内容理解」够用，
对「像素级还原」不够——后者应走文件中心的编辑链路，不是对话附件的职责。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# 每页最多描述的图片数（避免一页几十张图把调用打爆）
MAX_IMAGES_PER_SLIDE = 4
# 每批送视觉模型的图片数
IMAGES_PER_BATCH = 4

_IMAGE_PROMPT = (
    "这些是演示文稿中的若干张图片。请用中文逐张客观描述：图中表达的信息、"
    "图表读取到的关键数值与趋势、流程图/架构图展示的关系。不要臆测图片之外的内容。"
    "格式为「第 i 张：<描述>」。"
)


@dataclass
class PptxDigestResult:
    text: str = ""
    keyframes: list[str] = field(default_factory=list)
    slide_count: int = 0
    image_count: int = 0
    notes: list[str] = field(default_factory=list)


def _iter_slide_text(slide) -> list[str]:
    """提取一页里的所有文字（含表格单元格、备注页）。"""
    texts: list[str] = []

    def _walk(shapes) -> None:
        for shape in shapes:
            try:
                if shape.shape_type is not None and getattr(shape, "shapes", None) is not None:
                    # 组合形状：递归
                    _walk(shape.shapes)
                    continue
            except Exception:  # noqa: BLE001
                pass
            try:
                if getattr(shape, "has_text_frame", False):
                    value = str(shape.text_frame.text or "").strip()
                    if value:
                        texts.append(value)
                elif getattr(shape, "has_table", False):
                    table = shape.table
                    for row in table.rows:
                        cells = [str(cell.text or "").strip() for cell in row.cells]
                        if any(cells):
                            texts.append(" | ".join(cells))
            except Exception:  # noqa: BLE001
                continue

    try:
        _walk(slide.shapes)
    except Exception:  # noqa: BLE001
        logger.debug("PPT 页文字提取失败", exc_info=True)

    # 备注页也常含关键讲解
    try:
        if slide.has_notes_slide:
            notes = str(slide.notes_slide.notes_text_frame.text or "").strip()
            if notes:
                texts.append(f"(备注) {notes}")
    except Exception:  # noqa: BLE001
        pass
    return texts


def _iter_slide_images(slide, *, limit: int) -> list[bytes]:
    """提取一页的内嵌图片字节（最多 `limit` 张）。"""
    blobs: list[bytes] = []
    try:
        for shape in slide.shapes:
            if len(blobs) >= limit:
                break
            try:
                if getattr(shape, "shape_type", None) is not None and int(shape.shape_type) == 13:
                    blob = bytes(shape.image.blob)
                    if blob:
                        blobs.append(blob)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        logger.debug("PPT 页图片提取失败", exc_info=True)
    return blobs


def digest_pptx(
    pptx_path: str,
    *,
    display_name: str = "",
    account_id: str = "",
) -> PptxDigestResult:
    """PPT 逐页转成「文字全文 + 图片描述」。"""
    from internal.core.vision.vision_invoke import invoke_vision_model_multi
    from internal.lib.image_compress import compress_image_to_data_uri

    result = PptxDigestResult()
    label = os.path.basename(display_name or pptx_path)
    try:
        from pptx import Presentation

        presentation = Presentation(pptx_path)
    except Exception:  # noqa: BLE001
        logger.warning("PPT 打开失败: %s", pptx_path, exc_info=True)
        result.notes.append("PPT 无法打开或格式不支持")
        return result

    slides = list(presentation.slides)
    result.slide_count = len(slides)
    sections: list[str] = [f"【文档附件：{label}】共 {len(slides)} 页幻灯片"]

    pending_images: list[tuple[int, int, str]] = []  # (页号, 图序, data_uri)

    for index, slide in enumerate(slides, start=1):
        page_texts = _iter_slide_text(slide)
        if page_texts:
            sections.append(f"第 {index} 页文字：\n" + "\n".join(page_texts))
        else:
            sections.append(f"第 {index} 页文字：（该页无文字，内容见图）")

        blobs = _iter_slide_images(slide, limit=MAX_IMAGES_PER_SLIDE)
        for image_index, blob in enumerate(blobs, start=1):
            uri = compress_image_to_data_uri(blob)
            if uri:
                pending_images.append((index, image_index, uri))
        result.image_count += len(blobs)

    # 图片批量描述（一次给视觉模型多张，省调用次数）
    for batch_start in range(0, len(pending_images), IMAGES_PER_BATCH):
        batch = pending_images[batch_start : batch_start + IMAGES_PER_BATCH]
        prompt = _IMAGE_PROMPT
        # 告诉模型每张图来自哪一页，便于把描述挂回正确页面
        layout = "、".join(f"第{i}张=第{p}页第{k}张图" for i, (p, k, _) in enumerate(batch, start=1))
        prompt = f"{prompt}\n图片顺序：{layout}"
        try:
            description = invoke_vision_model_multi(
                [uri for _, _, uri in batch], prompt, account_id=account_id or None
            )
            if description:
                sections.append(f"内嵌图片描述（{layout}）：\n{str(description).strip()}")
                # 只保留少量关键帧给主模型（避免又多塞一堆图）
                result.keyframes.extend(uri for _, _, uri in batch[:2])
        except Exception:  # noqa: BLE001 - 视觉失败不影响文字部分
            logger.warning("PPT 内嵌图片描述失败（跳过）", exc_info=True)
            result.notes.append("部分内嵌图片未能解析，已保留文字内容")

    result.text = "\n\n".join(sections)
    return result
