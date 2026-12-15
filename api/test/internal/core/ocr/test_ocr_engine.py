"""本地 OCR 坐标引擎测试（真实 RapidOCR 识别 + 失败降级）。"""

from PIL import Image, ImageDraw

from internal.core.ocr import ocr_engine


def test_extract_ocr_layout_returns_boxes_and_normalized_coords(tmp_path):
    image_path = tmp_path / "ocr.png"
    img = Image.new("RGB", (480, 160), "white")
    draw = ImageDraw.Draw(img)
    draw.text((30, 50), "HELLO OCR 123", fill="black")
    img.save(image_path)

    layout = ocr_engine.extract_ocr_layout(str(image_path))

    assert layout is not None
    assert layout["width"] == 480 and layout["height"] == 160
    assert layout["coordinate_system"] == "pixel_xyxy"
    assert layout["blocks"]
    block = layout["blocks"][0]
    assert "HELLO" in block["text"].upper()
    assert len(block["box"]) == 4
    assert block["box"][2] > block["box"][0] and block["box"][3] > block["box"][1]
    assert all(0.0 <= v <= 1.0 for v in block["box_norm"])
    assert block["box_norm"][2] > block["box_norm"][0]
    assert "HELLO" in layout["text"].upper()


def test_extract_ocr_layout_returns_none_on_missing_file():
    assert ocr_engine.extract_ocr_layout("/no/such/image.png") is None


def test_parse_rapidocr_result_supports_object_shape():
    result = {
        "txts": ["A", "B"],
        "boxes": [[[0, 0], [10, 0], [10, 5], [0, 5]]],
        "scores": [0.9],
    }
    import types

    obj = types.SimpleNamespace(**result)
    parsed = ocr_engine._parse_rapidocr_result(obj)
    assert len(parsed) == 2
    assert parsed[1][1] == "B"
