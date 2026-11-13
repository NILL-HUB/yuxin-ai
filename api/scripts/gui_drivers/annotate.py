"""元素标注（Set-of-Mark）：把可点击元素的编号叠加到截图上。

为什么需要：模型拿到文字元素树时只能按元素名匹配；面对自绘界面/图标按钮，
纯文字定位不可靠，而让模型自己算坐标又会点偏。把 `element_index` 直接画在
截图上，模型「看图选号」再 `click(element_index=N)`，比坐标回归稳定得多。

实现约束：
- 只标注带有效 bounds 且可交互（clickable / editable / scrollable / 有文本）的元素；
- 标注数量上限默认 60（与 worker `elements` 上限一致），避免画面被编号糊满；
- 标注失败绝不影响截图本身（返回原图）。
"""

from __future__ import annotations

import io
import logging
from typing import Any

logger = logging.getLogger(__name__)

# 标注最多画多少个（与元素树返回上限对齐）
MAX_MARKS = 60

_PALETTE = [
    (230, 25, 75),
    (60, 180, 75),
    (255, 225, 25),
    (0, 130, 200),
    (245, 130, 48),
    (145, 30, 180),
    (70, 240, 240),
    (240, 50, 230),
]


def _iter_marks(elements: list[dict[str, Any]]):
    for element in elements:
        if not isinstance(element, dict):
            continue
        bounds = _normalize_bounds(element.get("bounds"))
        if bounds is None:
            continue
        index = element.get("element_index")
        if index is None:
            continue
        interactive = bool(
            element.get("clickable")
            or element.get("editable")
            or element.get("scrollable")
            or str(element.get("text") or "").strip()
            or str(element.get("content_desc") or "").strip()
        )
        if not interactive:
            continue
        yield int(index), bounds


def _normalize_bounds(value: Any) -> tuple[int, int, int, int] | None:
    """支持多种 bounds 形态：[x1,y1,x2,y2] / {x,y,width,height} / {left,top,right,bottom}。"""
    if isinstance(value, (list, tuple)) and len(value) >= 4:
        try:
            x1, y1, x2, y2 = (int(value[0]), int(value[1]), int(value[2]), int(value[3]))
        except (TypeError, ValueError):
            return None
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
    if isinstance(value, dict):
        if all(key in value for key in ("left", "top", "right", "bottom")):
            try:
                return (
                    int(value["left"]),
                    int(value["top"]),
                    int(value["right"]),
                    int(value["bottom"]),
                )
            except (TypeError, ValueError):
                return None
        if all(key in value for key in ("x", "y", "width", "height")):
            try:
                x, y = int(value["x"]), int(value["y"])
                return (x, y, x + int(value["width"]), y + int(value["height"]))
            except (TypeError, ValueError):
                return None
    return None


def annotate_png(png_bytes: bytes, elements: list[dict[str, Any]]) -> bytes:
    """在 PNG 截图上叠加元素编号框；失败时返回原图。"""
    if not png_bytes or not elements:
        return png_bytes
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        logger.debug("PIL 不可用，跳过元素标注", exc_info=True)
        return png_bytes
    try:
        image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None
        drawn = 0
        for index, (x1, y1, x2, y2) in _iter_marks(elements):
            if drawn >= MAX_MARKS:
                break
            color = _PALETTE[drawn % len(_PALETTE)]
            draw.rectangle([x1, y1, x2, y2], outline=color, width=2)
            label = str(index)
            # 编号画在框左上角外侧，避免遮住控件文字
            label_x = max(x1 - 2, 0)
            label_y = max(y1 - 14, 0)
            text_w = 7 * len(label) + 4
            draw.rectangle(
                [label_x, label_y, label_x + text_w, label_y + 12],
                fill=color,
            )
            draw.text((label_x + 2, label_y), label, fill=(255, 255, 255), font=font)
            drawn += 1
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()
    except Exception:
        logger.warning("元素标注失败，返回原图", exc_info=True)
        return png_bytes
