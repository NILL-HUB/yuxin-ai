"""DocumentEditService：办公文档结构化读取与编辑（纯字节 round-trip，不触 DB/存储）。"""
import io

import pytest

from internal.exception import ValidateErrorException
from internal.service.document_edit_service import DocumentEditService


def _svc() -> DocumentEditService:
    return DocumentEditService()


def _make_docx_bytes() -> bytes:
    from docx import Document

    document = Document()
    document.add_heading("季度报告", level=1)
    document.add_paragraph("第一段：营收 100 万")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "金额"
    table.cell(1, 0).text = "营收"
    table.cell(1, 1).text = "100"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _make_xlsx_bytes() -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "明细"
    worksheet.append(["项目", "金额"])
    worksheet.append(["营收", 100])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _make_pptx_bytes() -> bytes:
    from pptx import Presentation

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "封面标题"
    slide.placeholders[1].text = "要点一"
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def test_read_docx_structure():
    structure = _svc().read_structure("报告.docx", _make_docx_bytes())

    assert structure["kind"] == "docx"
    assert any("季度报告" in item["text"] for item in structure["paragraphs"])
    assert structure["tables"][0]["rows"][1] == ["营收", "100"]


def test_edit_docx_replace_text_and_table_cell():
    svc = _svc()
    edited = svc.apply_edits(
        "报告.docx",
        _make_docx_bytes(),
        [
            {"op": "replace_text", "find": "100 万", "replace": "120 万"},
            {"op": "set_table_cell", "table_index": 0, "row": 1, "col": 1, "text": "120"},
        ],
    )

    structure = svc.read_structure("报告.docx", edited)
    assert any("120 万" in item["text"] for item in structure["paragraphs"])
    assert structure["tables"][0]["rows"][1][1] == "120"


def test_read_xlsx_and_edit_cells():
    svc = _svc()
    structure = svc.read_structure("明细.xlsx", _make_xlsx_bytes())
    assert structure["kind"] == "xlsx"
    assert structure["sheets"][0]["name"] == "明细"
    assert structure["sheets"][0]["rows"][1]["values"][1] == "100"

    edited = svc.apply_edits(
        "明细.xlsx",
        _make_xlsx_bytes(),
        [
            {"op": "set_cell", "cell": "B2", "value": 500},
            {"op": "append_row", "values": ["成本", 40]},
        ],
    )

    structure = svc.read_structure("明细.xlsx", edited)
    rows = structure["sheets"][0]["rows"]
    assert rows[1]["values"][1] == "500"
    assert rows[2]["values"] == ["成本", "40"]


def test_read_pptx_and_edit_title_bullets_add_slide():
    svc = _svc()
    structure = svc.read_structure("演示.pptx", _make_pptx_bytes())
    assert structure["kind"] == "pptx"
    assert any("封面标题" in shape["text"] for shape in structure["slides"][0]["shapes"])

    edited = svc.apply_edits(
        "演示.pptx",
        _make_pptx_bytes(),
        [
            {"op": "set_slide_title", "slide": 0, "text": "新标题"},
            {"op": "set_slide_bullets", "slide": 0, "bullets": ["要点 A", "要点 B"]},
            {"op": "add_slide", "title": "第二页", "bullets": ["新增"]},
        ],
    )

    structure = svc.read_structure("演示.pptx", edited)
    assert structure["slide_count"] == 2
    first_shape_texts = [shape["text"] for shape in structure["slides"][0]["shapes"]]
    assert any("新标题" in text for text in first_shape_texts)
    assert any("要点 B" in text for text in first_shape_texts)


def test_edit_text_replace_and_set_content():
    svc = _svc()

    replaced = svc.apply_edits(
        "notes.md",
        "价格 100 元".encode("utf-8"),
        [{"op": "replace", "find": "100", "replace": "200"}],
    )
    assert replaced.decode("utf-8") == "价格 200 元"

    rewritten = svc.apply_edits(
        "notes.md", b"old", [{"op": "set_content", "content": "# new"}]
    )
    assert rewritten.decode("utf-8") == "# new"


def test_rejects_unsupported_type():
    svc = _svc()
    with pytest.raises(ValidateErrorException):
        svc.read_structure("a.pdf", b"%PDF-1.4")
    with pytest.raises(ValidateErrorException):
        svc.apply_edits("a.pdf", b"%PDF-1.4", [{"op": "replace", "find": "a", "replace": "b"}])


def test_rejects_unknown_op_and_empty_ops():
    svc = _svc()
    with pytest.raises(ValidateErrorException):
        svc.apply_edits("notes.md", b"x", [{"op": "unknown"}])
    with pytest.raises(ValidateErrorException):
        svc.apply_edits("notes.md", b"x", [])
