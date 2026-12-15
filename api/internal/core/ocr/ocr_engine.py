"""本地图片 OCR（RapidOCR / ONNX Runtime），输出带坐标文本框。

为什么不用视觉大模型自报坐标：VLM 自然语言输出无法保证 bbox 忠实；这里用
RapidOCR 做真实文字检测+识别，返回像素坐标与归一化坐标（0~1），供检索定位与
前端在图上叠加框选。任何依赖缺失/识别失败返回 None（fail-open），不影响素材
原有的视觉摘要链路。
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ENGINE = None
_ENGINE_INIT_FAILED = False
_LOCK = threading.Lock()
_ENGINE_GUARD = threading.Lock()
_MAX_BLOCKS = 80
_MAX_BLOCK_TEXT = 300

__all__ = ["extract_ocr_layout", "reset_engine_for_tests"]


def _get_engine():
    global _ENGINE, _ENGINE_INIT_FAILED
    if _ENGINE is not None or _ENGINE_INIT_FAILED:
        return _ENGINE
    with _ENGINE_GUARD:
        if _ENGINE is not None or _ENGINE_INIT_FAILED:
            return _ENGINE
        try:
            from rapidocr_onnxruntime import RapidOCR

            _ENGINE = RapidOCR()
        except Exception:
            _ENGINE_INIT_FAILED = True
            logger.warning("RapidOCR 初始化失败，图片 OCR 坐标能力降级关闭", exc_info=True)
            _ENGINE = None
    return _ENGINE


def reset_engine_for_tests() -> None:
    global _ENGINE, _ENGINE_INIT_FAILED
    with _ENGINE_GUARD:
        _ENGINE = None
        _ENGINE_INIT_FAILED = False


def _image_size(image_path: str) -> tuple[int, int]:
    try:
        from PIL import Image

        with Image.open(image_path) as img:
            return int(img.width), int(img.height)
    except Exception:
        return 0, 0


def _normalize_box(
    box: list[Any], width: int, height: int
) -> tuple[list[float], list[list[float]], list[float]]:
    """把 RapidOCR 四点框转为 xyxy、polygon 与归一化 box_norm。"""
    points: list[list[float]] = []
    for point in box or []:
        if isinstance(point, (list, tuple)) and len(point) >= 2:
            try:
                points.append([float(point[0]), float(point[1])])
            except (TypeError, ValueError):
                continue
    if not points:
        return [0.0, 0.0, 0.0, 0.0], [], [0.0, 0.0, 0.0, 0.0]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
    if width > 0 and height > 0:
        norm = [
            round(max(0.0, min(1.0, x1 / width)), 4),
            round(max(0.0, min(1.0, y1 / height)), 4),
            round(max(0.0, min(1.0, x2 / width)), 4),
            round(max(0.0, min(1.0, y2 / height)), 4),
        ]
    else:
        norm = [0.0, 0.0, 0.0, 0.0]
    return [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)], points, norm


def _parse_rapidocr_result(result: Any) -> list[Any]:
    """兼容 RapidOCR 不同版本的返回：(results, elapse) 或直接结果列表。"""
    if isinstance(result, tuple) and len(result) >= 1:
        result = result[0]
    if result is None:
        return []
    if isinstance(result, list):
        return result
    # 新版本对象形式（txts/boxes/scores）
    txts = getattr(result, "txts", None)
    boxes = getattr(result, "boxes", None)
    scores = getattr(result, "scores", None)
    if txts is not None and boxes is not None:
        parsed = []
        for idx, text in enumerate(txts):
            box = boxes[idx] if idx < len(boxes) else []
            score = scores[idx] if scores is not None and idx < len(scores) else 0.0
            parsed.append([box, text, score])
        return parsed
    return []


def extract_ocr_layout(image_path: str) -> dict[str, Any] | None:
    """识别图片文字并返回统一布局结构；失败/无文字返回 None。"""
    try:
        if not image_path or not Path(image_path).is_file():
            return None
        engine = _get_engine()
        if engine is None:
            return None
        with _LOCK:
            raw_result = engine(str(image_path))
        items = _parse_rapidocr_result(raw_result)
        if not items:
            return None
        width, height = _image_size(image_path)
        blocks: list[dict[str, Any]] = []
        for item in items[:_MAX_BLOCKS]:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            box = item[0]
            text = str(item[1] or "").strip()
            if not text:
                continue
            try:
                score = float(item[2]) if len(item) >= 3 and item[2] is not None else 0.0
            except (TypeError, ValueError):
                score = 0.0
            xyxy, polygon, box_norm = _normalize_box(box, width, height)
            blocks.append(
                {
                    "text": text[:_MAX_BLOCK_TEXT],
                    "score": round(score, 4),
                    "box": xyxy,
                    "box_norm": box_norm,
                    "polygon": polygon,
                }
            )
        if not blocks:
            return None
        if width <= 0 or height <= 0:
            max_x = max((block["box"][2] for block in blocks), default=0.0)
            max_y = max((block["box"][3] for block in blocks), default=0.0)
            width, height = int(max_x), int(max_y)
        return {
            "width": int(width),
            "height": int(height),
            "coordinate_system": "pixel_xyxy",
            "blocks": blocks,
            "text": "\n".join(block["text"] for block in blocks),
        }
    except Exception:
        logger.warning("图片 OCR 布局识别失败 path=%s", image_path, exc_info=True)
        return None
