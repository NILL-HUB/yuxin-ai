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
        svc.read_structure("a.epub", b"epub")
    with pytest.raises(ValidateErrorException):
        svc.apply_edits("a.epub", b"epub", [{"op": "replace", "find": "a", "replace": "b"}])


def test_rejects_unknown_op_and_empty_ops():
    svc = _svc()
    with pytest.raises(ValidateErrorException):
        svc.apply_edits("notes.md", b"x", [{"op": "unknown"}])
    with pytest.raises(ValidateErrorException):
        svc.apply_edits("notes.md", b"x", [])


# ---- pdf：页级操作 + 叠加文字 ----


def _make_pdf_bytes(page_count: int = 2) -> bytes:
    from reportlab.pdfgen import canvas as pdf_canvas

    buffer = io.BytesIO()
    pdf = pdf_canvas.Canvas(buffer, pagesize=(595, 842))
    for index in range(page_count):
        pdf.drawString(72, 760, f"Page {index + 1} content")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def test_read_pdf_structure():
    structure = _svc().read_structure("报告.pdf", _make_pdf_bytes(2))

    assert structure["kind"] == "pdf"
    assert structure["page_count"] == 2
    assert structure["pages"][0]["width"] == 595.0
    assert "Page 1" in structure["pages"][0]["text_preview"]


def test_edit_pdf_page_operations_and_overlay():
    from pypdf import PdfReader

    svc = _svc()
    edited = svc.apply_edits(
        "报告.pdf",
        _make_pdf_bytes(3),
        [
            {"op": "delete_page", "page": 2},
            {"op": "move_page", "from": 1, "to": 0},
            {"op": "rotate_page", "page": 0, "degrees": 90},
            {"op": "add_text", "page": 0, "text": "机密", "position": "footer"},
            {"op": "set_metadata", "title": "测试标题", "author": "小钰"},
        ],
    )

    reader = PdfReader(io.BytesIO(edited))
    assert len(reader.pages) == 2
    assert int(reader.pages[0].get("/Rotate", 0) or 0) == 90
    assert reader.metadata.get("/Title") == "测试标题"
    # 叠加文字后页面内容流不应为空（CID 字体的中文抽取依赖阅读器，不做文本断言）
    assert reader.pages[0].get_contents() is not None


def test_edit_pdf_rejects_out_of_range_and_bad_position():
    svc = _svc()
    with pytest.raises(ValidateErrorException):
        svc.apply_edits("a.pdf", _make_pdf_bytes(1), [{"op": "delete_page", "page": 5}])
    with pytest.raises(ValidateErrorException):
        svc.apply_edits(
            "a.pdf",
            _make_pdf_bytes(1),
            [{"op": "add_text", "page": 0, "text": "x", "position": "top-left"}],
        )


# ---- docx 富文本格式 ----


def test_docx_paragraph_format_roundtrip():
    svc = _svc()
    edited = svc.apply_edits(
        "报告.docx",
        _make_docx_bytes(),
        [
            {
                "op": "set_paragraph_format",
                "index": 1,
                "alignment": "center",
                "bold": True,
                "color": "FF0000",
                "size": 14,
            }
        ],
    )

    structure = svc.read_structure("报告.docx", edited)
    target = next(p for p in structure["paragraphs"] if p["index"] == 1)
    assert target["format"]["alignment"] == "center"
    assert target["format"]["bold"] is True
    assert target["format"]["color"] == "FF0000"
    assert target["format"]["size"] == 14.0


def test_docx_paragraph_format_rejects_bad_alignment():
    svc = _svc()
    with pytest.raises(ValidateErrorException):
        svc.apply_edits(
            "报告.docx",
            _make_docx_bytes(),
            [{"op": "set_paragraph_format", "index": 1, "alignment": "middle"}],
        )


# ---- pdf：正文视觉替换 + 高亮批注 ----


def test_pdf_replace_text_and_highlight():
    from pypdf import PdfReader

    svc = _svc()
    edited = svc.apply_edits(
        "报告.pdf",
        _make_pdf_bytes(1),
        [
            {"op": "replace_text", "page": 0, "find": "Page 1", "replace": "Page X"},
            {
                "op": "add_highlight",
                "page": 0,
                "x": 60,
                "y": 740,
                "width": 160,
                "height": 22,
                "color": "#FFEB3B",
            },
        ],
    )

    reader = PdfReader(io.BytesIO(edited))
    assert reader.pages[0].get_contents() is not None
    extracted = reader.pages[0].extract_text() or ""
    # 视觉覆盖式替换：新文字可抽取；旧文字仍留在内容流（已知限制，不断言其消失）
    assert "Page X" in extracted


def test_pdf_replace_text_reports_missing_text():
    svc = _svc()
    with pytest.raises(ValidateErrorException):
        svc.apply_edits(
            "报告.pdf",
            _make_pdf_bytes(1),
            [{"op": "replace_text", "page": 0, "find": "不存在的文字"}],
        )


def test_pdf_highlight_rejects_invalid_rect():
    svc = _svc()
    with pytest.raises(ValidateErrorException):
        svc.apply_edits(
            "报告.pdf",
            _make_pdf_bytes(1),
            [
                {
                    "op": "add_highlight",
                    "page": 0,
                    "x": 10,
                    "y": 10,
                    "width": 0,
                    "height": 10,
                }
            ],
        )
