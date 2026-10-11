"""文档导出服务单测：Markdown 解析、四种格式渲染、产物入库。

覆盖接线：builtin 工具 `export_document`（provider=document_tools）
→ `DocumentExportService.export` → `FileCenterService.save_generated_asset`（唯一入库入口）。
"""
import io
from types import SimpleNamespace

import pytest

from internal.service import document_export_service as mod
from internal.service.document_export_service import (
    DocumentExportService,
    parse_markdown_blocks,
)

SAMPLE_MD = """# 季度报告

这是**正文**段落，含 `代码` 与 *斜体*。

## 数据概览

| 指标 | 数值 |
|---|---|
| 收入 | 1200 万 |
| 用户数 | 3.4 万 |

## 要点

- 第一条
- 第二条

1. 第一步
2. 第二步

```python
print("hello")
```

> 备注：数据来自财务系统
"""


class TestParseMarkdownBlocks:
    def test_parses_all_supported_structures(self):
        blocks = parse_markdown_blocks(SAMPLE_MD)
        kinds = [block.kind for block in blocks]
        assert kinds == [
            "heading",
            "paragraph",
            "heading",
            "table",
            "heading",
            "bullet",
            "ordered",
            "code",
            "quote",
        ]
        heading = blocks[0]
        assert heading.text == "季度报告" and heading.level == 1
        assert blocks[3].rows == [["指标", "数值"], ["收入", "1200 万"], ["用户数", "3.4 万"]]
        assert blocks[5].items == ["第一条", "第二条"]
        assert blocks[7].text == 'print("hello")'

    def test_crlf_and_empty_content_are_tolerated(self):
        assert parse_markdown_blocks("") == []
        blocks = parse_markdown_blocks("段落一\r\n\r\n段落二\r\n")
        assert [block.text for block in blocks] == ["段落一", "段落二"]

    def test_table_requires_separator_row(self):
        """没有分隔行的 `|` 文本按普通段落处理，避免误判成表格。"""
        blocks = parse_markdown_blocks("| 只是竖线 | 的文本 |\n下一行")
        assert [block.kind for block in blocks] == ["paragraph"]


class TestRenderers:
    def test_docx_renders_headings_table_and_lists(self):
        from docx import Document

        blocks = parse_markdown_blocks(SAMPLE_MD)
        payload = mod.render_docx("季度报告", blocks)
        document = Document(io.BytesIO(payload))
        assert document.paragraphs[0].text == "季度报告"
        assert len(document.tables) == 1
        assert document.tables[0].rows[1].cells[0].text == "收入"
        styles = {paragraph.style.name for paragraph in document.paragraphs}
        assert "List Bullet" in styles and "List Number" in styles

    def test_docx_sets_east_asian_font(self):
        """中文必须显式设置 w:eastAsia 字体，否则 Word 里字形回退（历史缺陷类型）。"""
        from docx import Document
        from docx.oxml.ns import qn

        blocks = parse_markdown_blocks("# 中文标题")
        document = Document(io.BytesIO(mod.render_docx("标题", blocks)))
        run = document.paragraphs[0].runs[0]
        rfonts = run._element.rPr.find(qn("w:rFonts"))
        assert rfonts is not None
        assert rfonts.get(qn("w:eastAsia")) == mod._DOCX_CJK_FONT

    def test_xlsx_renders_table_per_sheet(self):
        from openpyxl import load_workbook

        blocks = parse_markdown_blocks(SAMPLE_MD)
        workbook = load_workbook(io.BytesIO(mod.render_xlsx("季度报告", blocks)))
        sheet = workbook[workbook.sheetnames[0]]
        assert sheet["A1"].value == "指标"
        assert sheet["B2"].value == "1200 万"
        # 表头加粗 + 冻结首行
        assert sheet["A1"].font.bold is True
        assert sheet.freeze_panes == "A2"

    def test_xlsx_without_table_raises_readable_error(self):
        with pytest.raises(ValueError, match="没有表格"):
            mod.render_xlsx("标题", parse_markdown_blocks("只有段落，没有表格"))

    def test_xlsx_sheet_name_is_sanitized(self):
        """工作表名限制 31 字符且不含 : \\ / ? * [ ]，否则 openpyxl 直接抛错。"""
        from openpyxl import load_workbook

        blocks = parse_markdown_blocks("# 很长的标题" + "长" * 40 + "\n\n| a | b |\n|---|---|\n| 1 | 2 |")
        workbook = load_workbook(io.BytesIO(mod.render_xlsx("", blocks)))
        for name in workbook.sheetnames:
            assert len(name) <= 31
            assert not set(name) & set(":\\/?*[]")

    def test_pptx_uses_h2_as_slide_units(self):
        from pptx import Presentation

        # 走与生产一致的管线：解析 → 标题去重（首个 H1 与标题相同则并入封面）→ 渲染
        blocks = mod.drop_title_duplicate(parse_markdown_blocks(SAMPLE_MD), "季度报告")
        presentation = Presentation(io.BytesIO(mod.render_pptx("季度报告", blocks)))
        # 封面 + 数据概览 + 要点
        assert len(presentation.slides) == 3
        assert presentation.slides[0].shapes.title.text == "季度报告"
        assert presentation.slides[1].shapes.title.text == "数据概览"

    def test_pptx_without_structure_still_produces_content_slide(self):
        """只有一段正文时不能导出「空 PPT」。"""
        from pptx import Presentation

        blocks = parse_markdown_blocks("只有一段正文。")
        presentation = Presentation(io.BytesIO(mod.render_pptx("标题", blocks)))
        assert len(presentation.slides) >= 2

    def test_renderer_map_covers_supported_formats(self):
        assert set(mod._RENDERERS) == set(mod.SUPPORTED_FORMATS)
        assert set(mod._MIME_TYPES) == set(mod.SUPPORTED_FORMATS)


class TestDocumentExportService:
    def _service_with_storage(self, monkeypatch, captured: dict):
        def _fake_save(account_id, *, filename, content, mime_type=None, folder=""):
            captured.update(
                {
                    "account_id": account_id,
                    "filename": filename,
                    "mime_type": mime_type,
                    "folder": folder,
                    "size": len(content),
                }
            )
            return {
                "upload_file": SimpleNamespace(id="file-1", name=filename, size=len(content)),
                "entry": None,
                "url": f"https://cdn.example.com/{filename}",
            }

        monkeypatch.setattr(
            "internal.service.file_center_service.FileCenterService.save_generated_asset",
            _fake_save,
        )
        monkeypatch.setattr(
            mod,
            "injector",
            SimpleNamespace(get=lambda _cls: SimpleNamespace(save_generated_asset=_fake_save)),
            raising=False,
        )

        class _FakeInjector:
            @staticmethod
            def get(_cls):
                return SimpleNamespace(save_generated_asset=_fake_save)

        monkeypatch.setitem(__import__("sys").modules, "app.http.module", SimpleNamespace(injector=_FakeInjector))
        return DocumentExportService()

    def test_export_rejects_unsupported_format(self):
        result = DocumentExportService().export("acc", title="t", content="x", fmt="rtf")
        assert result.ok is False
        assert "不支持的导出格式" in result.error

    def test_export_rejects_empty_content(self):
        result = DocumentExportService().export("acc", title="", content="  ", fmt="docx")
        assert result.ok is False
        assert "内容为空" in result.error

    def test_export_docx_persists_to_file_center(self, monkeypatch):
        captured: dict = {}
        service = self._service_with_storage(monkeypatch, captured)

        result = service.export("acc-1", title="季度报告", content=SAMPLE_MD, fmt="word")

        assert result.ok is True
        assert result.name == "季度报告.docx"
        assert result.folder == "产物"
        assert captured["mime_type"] == mod._MIME_TYPES["docx"]
        assert captured["size"] > 1000

    def test_export_normalizes_filename_and_format_alias(self, monkeypatch):
        captured: dict = {}
        service = self._service_with_storage(monkeypatch, captured)

        result = service.export(
            "acc-1",
            title="报告",
            content=SAMPLE_MD,
            fmt="excel",
            filename='财务:报告/2026?*',
        )

        assert result.ok is True
        assert result.name.endswith(".xlsx")
        assert not set(captured["filename"]) & set(':\\/?*"<>|')

    def test_export_surfaces_render_error(self, monkeypatch):
        captured: dict = {}
        service = self._service_with_storage(monkeypatch, captured)

        result = service.export("acc-1", title="标题", content="没有表格的内容", fmt="xlsx")

        assert result.ok is False
        assert "没有表格" in result.error

    def test_export_reports_storage_failure(self, monkeypatch):
        class _Boom:
            @staticmethod
            def save_generated_asset(*_args, **_kwargs):
                raise RuntimeError("存储不可用")

        class _FakeInjector:
            @staticmethod
            def get(_cls):
                return _Boom()

        monkeypatch.setitem(
            __import__("sys").modules, "app.http.module", SimpleNamespace(injector=_FakeInjector)
        )
        result = DocumentExportService().export("acc-1", title="标题", content=SAMPLE_MD, fmt="docx")

        assert result.ok is False
        assert "入库失败" in result.error


class TestTitleDedupe:
    """标题去重：用户常把标题同时写在标题参数与正文首行，两处都渲染会出现重复标题。"""

    def test_leading_h1_equal_to_title_is_dropped(self):
        blocks = parse_markdown_blocks("# 季度报告\n\n正文")
        deduped = mod.drop_title_duplicate(blocks, "季度报告")
        assert [block.kind for block in deduped] == ["paragraph"]

    def test_different_h1_is_kept(self):
        blocks = parse_markdown_blocks("# 其他标题\n\n正文")
        deduped = mod.drop_title_duplicate(blocks, "季度报告")
        assert len(deduped) == 2

    def test_no_title_keeps_everything(self):
        blocks = parse_markdown_blocks("# 季度报告\n\n正文")
        assert mod.drop_title_duplicate(blocks, "") == blocks

    def test_docx_does_not_repeat_title(self):
        from docx import Document

        blocks = mod.drop_title_duplicate(
            parse_markdown_blocks("# 校验用文档\n\n正文"), "校验用文档"
        )
        document = Document(io.BytesIO(mod.render_docx("校验用文档", blocks)))
        texts = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
        assert texts.count("校验用文档") == 1
