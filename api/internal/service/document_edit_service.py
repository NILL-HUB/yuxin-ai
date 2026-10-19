"""办公文档结构化读取与编辑（平台侧，字节进出，无 DB 依赖）。

供 ``read_document`` / ``edit_document`` 两个 builtin 工具使用：工具负责从文件中心
取字节、把编辑结果写回为新的当前版本；本服务只做「字节 → 结构化视图」与
「字节 + 操作列表 → 字节」。

支持格式：
- **docx**（python-docx）：段落（含样式名）与表格读取；替换文本 / 设段落 / 追加段落 / 设表格单元格
- **xlsx**（openpyxl）：工作表与单元格读取（公式原样保留）；设单元格 / 设区域 / 追加行 / 加表 / 改名
- **pptx**（python-pptx）：每页形状文本读取；设标题 / 设正文要点 / 设形状文本 / 加页 / 删页
- **文本类**：整文替换 / 查找替换

明确不支持：PDF 的结构化编辑（需商用栈，见 2026-10-19 评估文档）；xlsm 等带宏格式（openpyxl 读写会丢宏）。
"""
from __future__ import annotations

import io
import logging
from typing import Any

from internal.exception import ValidateErrorException
# 与 PDF 导出共用同一 CJK 字体名（单一权威：reportlab 内置 CID 字体，无需外部字体文件）
from internal.service.document_export_service import _PDF_CJK_FONT

logger = logging.getLogger(__name__)

# 与前端 FilePreviewPanel / FileCenterService 同源（文本类）
TEXT_EXTS = {
    "txt", "md", "markdown", "json", "csv", "log", "yaml", "yml", "xml",
    "html", "htm", "js", "ts", "py", "java", "go", "sql", "sh", "css",
}

OFFICE_EXTS = {"docx", "xlsx", "pptx"}
# PDF 支持页级操作 + 叠加文字（删除/重排/旋转/页眉页脚文字/元数据）；
# 不支持修改正文文字（需商用栈，见 2026-10-19 评估文档）
PDF_EXTS = {"pdf"}
READABLE_EXTS = OFFICE_EXTS | PDF_EXTS | TEXT_EXTS
EDITABLE_EXTS = OFFICE_EXTS | PDF_EXTS | TEXT_EXTS

# 读取上限：防止超大文档撑爆模型上下文（截断在结构层显式标注）
MAX_DOCX_PARAGRAPHS = 300
MAX_DOCX_TABLES = 20
MAX_TABLE_ROWS = 50
MAX_TABLE_COLS = 20
MAX_XLSX_SHEETS = 20
MAX_XLSX_ROWS = 100
MAX_XLSX_COLS = 30
MAX_PPTX_SLIDES = 60
MAX_PDF_PAGES = 100
PDF_TEXT_POSITIONS = {"header", "footer", "center"}
MAX_TEXT_CHARS = 200_000
MAX_CELL_CHARS = 200


def _extension_of(filename: str) -> str:
    name = str(filename or "").strip().lower()
    return name.rsplit(".", 1)[-1] if "." in name else ""


def _op_kind(op: dict[str, Any]) -> str:
    return str(op.get("op") or "").strip().lower()


class DocumentEditService:
    """办公文档结构化读取与编辑（无状态；字节进出）。"""

    # ------------------------------------------------------------------ #
    #  读取
    # ------------------------------------------------------------------ #
    def read_structure(self, filename: str, content: bytes) -> dict[str, Any]:
        """把文件字节解析为结构化视图（供模型理解文件内容）。"""
        ext = _extension_of(filename)
        if ext == "docx":
            return self._read_docx(content)
        if ext == "xlsx":
            return self._read_xlsx(content)
        if ext == "pptx":
            return self._read_pptx(content)
        if ext == "pdf":
            return self._read_pdf(content)
        if ext in TEXT_EXTS:
            text = content.decode("utf-8", errors="replace")
            truncated = len(text) > MAX_TEXT_CHARS
            return {
                "kind": "text",
                "truncated": truncated,
                "content": text[:MAX_TEXT_CHARS],
            }
        raise ValidateErrorException(f"暂不支持读取该文件类型：{ext or '未知'}")

    def _read_docx(self, content: bytes) -> dict[str, Any]:
        from docx import Document

        document = Document(io.BytesIO(content))
        paragraphs = []
        for index, paragraph in enumerate(document.paragraphs):
            text = paragraph.text.strip()
            if not text:
                continue
            style = getattr(getattr(paragraph, "style", None), "name", "") or ""
            paragraphs.append(
                {
                    "index": index,
                    "style": style,
                    "text": text[:MAX_CELL_CHARS * 10],
                    "format": self._docx_paragraph_format(paragraph),
                }
            )
        tables = []
        for table_index, table in enumerate(document.tables[:MAX_DOCX_TABLES]):
            rows = []
            for row in table.rows[:MAX_TABLE_ROWS]:
                rows.append(
                    [cell.text.strip()[:MAX_CELL_CHARS] for cell in row.cells[:MAX_TABLE_COLS]]
                )
            tables.append(
                {
                    "index": table_index,
                    "row_count": len(table.rows),
                    "column_count": len(table.columns),
                    "rows": rows,
                }
            )
        return {
            "kind": "docx",
            "paragraph_count": len(document.paragraphs),
            "paragraphs": paragraphs[:MAX_DOCX_PARAGRAPHS],
            "tables": tables,
            "truncated": len(paragraphs) > MAX_DOCX_PARAGRAPHS,
        }

    @staticmethod
    def _docx_paragraph_format(paragraph: Any) -> dict[str, Any]:
        """段落格式回显（对齐 + 首个非空 run 的字符格式）——供前端富文本工具条。"""
        from docx.enum.text import WD_ALIGN_PARAGRAPH

        alignment = getattr(paragraph, "alignment", None)
        alignment_name = {
            WD_ALIGN_PARAGRAPH.LEFT: "left",
            WD_ALIGN_PARAGRAPH.CENTER: "center",
            WD_ALIGN_PARAGRAPH.RIGHT: "right",
            WD_ALIGN_PARAGRAPH.JUSTIFY: "justify",
        }.get(alignment, "left")
        runs = [run for run in paragraph.runs if str(run.text or "").strip()]
        first = runs[0] if runs else (paragraph.runs[0] if paragraph.runs else None)
        color = ""
        size = None
        if first is not None:
            try:
                rgb = first.font.color.rgb if first.font.color else None
                color = str(rgb) if rgb else ""
            except Exception:  # noqa: BLE001
                color = ""
            try:
                size = float(first.font.size.pt) if first.font.size else None
            except Exception:  # noqa: BLE001
                size = None
        return {
            "alignment": alignment_name,
            "bold": bool(getattr(first, "bold", False)),
            "italic": bool(getattr(first, "italic", False)),
            "underline": bool(getattr(first, "underline", False)),
            "color": color,
            "size": size,
        }

    def _read_xlsx(self, content: bytes) -> dict[str, Any]:
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(content), data_only=False)
        sheets = []
        for worksheet in workbook.worksheets[:MAX_XLSX_SHEETS]:
            rows = []
            max_row = min(int(worksheet.max_row or 0), MAX_XLSX_ROWS)
            max_col = min(int(worksheet.max_column or 0), MAX_XLSX_COLS)
            for row in worksheet.iter_rows(min_row=1, max_row=max_row, max_col=max_col):
                values: list[Any] = []
                for cell in row:
                    value = cell.value
                    values.append(None if value is None else str(value)[:MAX_CELL_CHARS])
                if any(value not in (None, "") for value in values):
                    rows.append({"row": row[0].row, "values": values})
            sheets.append(
                {
                    "name": worksheet.title,
                    "row_count": worksheet.max_row,
                    "column_count": worksheet.max_column,
                    "rows": rows,
                }
            )
        return {
            "kind": "xlsx",
            "sheet_count": len(workbook.worksheets),
            "sheets": sheets,
            "truncated": len(workbook.worksheets) > MAX_XLSX_SHEETS
            or any(sheet["row_count"] > MAX_XLSX_ROWS for sheet in sheets),
        }

    def _read_pptx(self, content: bytes) -> dict[str, Any]:
        from pptx import Presentation

        presentation = Presentation(io.BytesIO(content))
        slides = []
        # python-pptx 的 Slides 不支持切片，先转 list 再截断
        for slide_index, slide in enumerate(list(presentation.slides)[:MAX_PPTX_SLIDES]):
            shapes = []
            for shape_index, shape in enumerate(slide.shapes):
                if not getattr(shape, "has_text_frame", False):
                    continue
                text = shape.text_frame.text.strip()
                if not text:
                    continue
                # role 供前端编辑器识别「标题 / 正文」占位符（0=标题，1=正文）
                role = "other"
                placeholder = getattr(shape, "placeholder_format", None)
                if placeholder is not None:
                    if placeholder.idx == 0:
                        role = "title"
                    elif placeholder.idx == 1:
                        role = "body"
                shapes.append(
                    {
                        "shape_index": shape_index,
                        "role": role,
                        "name": getattr(shape, "name", ""),
                        "text": text[:MAX_CELL_CHARS * 10],
                    }
                )
            slides.append(
                {
                    "index": slide_index,
                    "layout": slide.slide_layout.name,
                    "shapes": shapes,
                }
            )
        return {
            "kind": "pptx",
            "slide_count": len(presentation.slides),
            "slides": slides,
            "truncated": len(presentation.slides) > MAX_PPTX_SLIDES,
        }

    def _read_pdf(self, content: bytes) -> dict[str, Any]:
        """PDF 只读页概览：页数 / 每页尺寸与旋转 / 文本摘要（供页级编辑器列表）。"""
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        pages = []
        for index, page in enumerate(list(reader.pages)[:MAX_PDF_PAGES]):
            try:
                text = (page.extract_text() or "").strip()
            except Exception:  # noqa: BLE001 - 个别页抽取失败不影响页概览
                text = ""
            pages.append(
                {
                    "index": index,
                    "width": round(float(page.mediabox.width), 1),
                    "height": round(float(page.mediabox.height), 1),
                    "rotation": int(page.get("/Rotate", 0) or 0),
                    "text_preview": text[:120],
                }
            )
        return {
            "kind": "pdf",
            "page_count": len(reader.pages),
            "pages": pages,
            "truncated": len(reader.pages) > MAX_PDF_PAGES,
        }

    # ------------------------------------------------------------------ #
    #  编辑
    # ------------------------------------------------------------------ #
    def apply_edits(
        self, filename: str, content: bytes, ops: list[dict[str, Any]] | None
    ) -> bytes:
        """按操作列表修改文件内容，返回新字节（不落库；调用方负责写回）。"""
        ext = _extension_of(filename)
        if not isinstance(ops, list) or not ops:
            raise ValidateErrorException("ops 不能为空：请提供至少一个编辑操作")
        if ext in TEXT_EXTS:
            return self._edit_text(content, ops).encode("utf-8")
        if ext == "docx":
            return self._edit_docx(content, ops)
        if ext == "xlsx":
            return self._edit_xlsx(content, ops)
        if ext == "pptx":
            return self._edit_pptx(content, ops)
        if ext == "pdf":
            return self._edit_pdf(content, ops)
        raise ValidateErrorException(f"暂不支持编辑该文件类型：{ext or '未知'}")

    # ---- 文本 ----

    def _edit_text(self, content: bytes, ops: list[dict[str, Any]]) -> str:
        text = content.decode("utf-8", errors="replace")
        for op in ops:
            kind = _op_kind(op)
            if kind == "set_content":
                text = str(op.get("content") or "")
            elif kind == "replace":
                find = str(op.get("find") or "")
                if not find:
                    raise ValidateErrorException("replace 操作缺少 find")
                replace = str(op.get("replace") or "")
                count = int(op.get("count") or 0)
                if count > 0:
                    text = text.replace(find, replace, count)
                else:
                    text = text.replace(find, replace)
            else:
                raise ValidateErrorException(f"文本不支持的操作：{kind or '（空）'}")
        return text

    # ---- docx ----

    def _edit_docx(self, content: bytes, ops: list[dict[str, Any]]) -> bytes:
        from docx import Document

        document = Document(io.BytesIO(content))
        for op in ops:
            kind = _op_kind(op)
            if kind == "replace_text":
                find = str(op.get("find") or "")
                if not find:
                    raise ValidateErrorException("replace_text 操作缺少 find")
                replace = str(op.get("replace") or "")
                hits = self._replace_in_docx(document, find, replace)
                if hits == 0:
                    raise ValidateErrorException(f"未找到要替换的文本：{find}")
            elif kind == "set_paragraph":
                index = int(op.get("index", -1))
                if not (0 <= index < len(document.paragraphs)):
                    raise ValidateErrorException(
                        f"段落索引越界：{index}（共 {len(document.paragraphs)} 段）"
                    )
                self._set_paragraph_text(document.paragraphs[index], str(op.get("text") or ""))
            elif kind == "append_paragraph":
                document.add_paragraph(str(op.get("text") or ""))
            elif kind == "set_paragraph_format":
                index = int(op.get("index", -1))
                if not (0 <= index < len(document.paragraphs)):
                    raise ValidateErrorException(
                        f"段落索引越界：{index}（共 {len(document.paragraphs)} 段）"
                    )
                self._apply_docx_paragraph_format(document.paragraphs[index], op)
            elif kind == "set_table_cell":
                table_index = int(op.get("table_index", -1))
                if not (0 <= table_index < len(document.tables)):
                    raise ValidateErrorException(
                        f"表格索引越界：{table_index}（共 {len(document.tables)} 个表格）"
                    )
                table = document.tables[table_index]
                row = int(op.get("row", -1))
                col = int(op.get("col", -1))
                if not (0 <= row < len(table.rows)) or not (0 <= col < len(table.columns)):
                    raise ValidateErrorException(f"单元格越界：({row}, {col})")
                table.cell(row, col).text = str(op.get("text") or "")
            else:
                raise ValidateErrorException(f"docx 不支持的操作：{kind or '（空）'}")
        buffer = io.BytesIO()
        document.save(buffer)
        return buffer.getvalue()

    def _replace_in_docx(self, document: Any, find: str, replace: str) -> int:
        hits = 0
        for paragraph in document.paragraphs:
            if find in paragraph.text:
                self._replace_in_paragraph(paragraph, find, replace)
                hits += 1
        for table in document.tables:
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        if find in paragraph.text:
                            self._replace_in_paragraph(paragraph, find, replace)
                            hits += 1
        return hits

    @staticmethod
    def _replace_in_paragraph(paragraph: Any, find: str, replace: str) -> None:
        """优先 run 内替换（保留局部样式）；跨 run 时回退到段落级（保留首个 run 样式）。"""
        replaced = False
        for run in paragraph.runs:
            if find in run.text:
                run.text = run.text.replace(find, replace)
                replaced = True
        if replaced:
            return
        new_text = paragraph.text.replace(find, replace)
        if paragraph.runs:
            paragraph.runs[0].text = new_text
            for run in paragraph.runs[1:]:
                run.text = ""
        else:
            paragraph.add_run(new_text)

    @staticmethod
    def _set_paragraph_text(paragraph: Any, text: str) -> None:
        if paragraph.runs:
            paragraph.runs[0].text = text
            for run in paragraph.runs[1:]:
                run.text = ""
        else:
            paragraph.add_run(text)

    @staticmethod
    def _apply_docx_paragraph_format(paragraph: Any, op: dict[str, Any]) -> None:
        """应用段落级富文本格式：对齐 + 全段 run 的粗体/斜体/下划线/颜色/字号。"""
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt, RGBColor

        alignment = op.get("alignment")
        if alignment is not None:
            mapping = {
                "left": WD_ALIGN_PARAGRAPH.LEFT,
                "center": WD_ALIGN_PARAGRAPH.CENTER,
                "right": WD_ALIGN_PARAGRAPH.RIGHT,
                "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
            }
            key = str(alignment).strip().lower()
            if key not in mapping:
                raise ValidateErrorException(
                    "alignment 仅支持 left / center / right / justify"
                )
            paragraph.alignment = mapping[key]

        runs = list(paragraph.runs) or [paragraph.add_run("")]
        for run in runs:
            if "bold" in op:
                run.bold = bool(op.get("bold"))
            if "italic" in op:
                run.italic = bool(op.get("italic"))
            if "underline" in op:
                run.underline = bool(op.get("underline"))
            color = op.get("color")
            if color:
                hex_value = str(color).lstrip("#").strip().upper()
                if len(hex_value) != 6:
                    raise ValidateErrorException("color 需为 6 位十六进制（如 FF0000）")
                run.font.color.rgb = RGBColor.from_string(hex_value)
            size = op.get("size")
            if size:
                run.font.size = Pt(float(size))

    # ---- xlsx ----

    def _edit_xlsx(self, content: bytes, ops: list[dict[str, Any]]) -> bytes:
        from openpyxl import load_workbook
        from openpyxl.utils import column_index_from_string, get_column_letter

        workbook = load_workbook(io.BytesIO(content), data_only=False)

        def _sheet(target: dict[str, Any]):
            name = str(target.get("sheet") or "").strip()
            if name and name not in workbook.sheetnames:
                raise ValidateErrorException(f"工作表不存在：{name}")
            return workbook[name] if name else workbook.worksheets[0]

        for op in ops:
            kind = _op_kind(op)
            if kind == "set_cell":
                worksheet = _sheet(op)
                cell = str(op.get("cell") or "").strip().upper()
                if not cell:
                    row = int(op.get("row", 0))
                    col = int(op.get("col", 0))
                    if row <= 0 or col <= 0:
                        raise ValidateErrorException("set_cell 需要 cell（如 B3）或 row/col（1 起）")
                    cell = f"{get_column_letter(col)}{row}"
                worksheet[cell] = self._coerce_cell_value(op.get("value"))
            elif kind == "set_range":
                worksheet = _sheet(op)
                start = str(op.get("start") or "A1").strip().upper()
                values = op.get("values")
                if not isinstance(values, list) or not values:
                    raise ValidateErrorException("set_range 需要 values（二维数组）")
                start_col = column_index_from_string(
                    "".join(ch for ch in start if ch.isalpha()) or "A"
                )
                start_row = int("".join(ch for ch in start if ch.isdigit()) or "1")
                for row_offset, row_values in enumerate(values):
                    if not isinstance(row_values, list):
                        raise ValidateErrorException("set_range 的 values 必须是二维数组")
                    for col_offset, value in enumerate(row_values):
                        worksheet.cell(
                            row=start_row + row_offset,
                            column=start_col + col_offset,
                            value=self._coerce_cell_value(value),
                        )
            elif kind == "append_row":
                worksheet = _sheet(op)
                values = op.get("values")
                if not isinstance(values, list):
                    raise ValidateErrorException("append_row 需要 values 数组")
                worksheet.append([self._coerce_cell_value(value) for value in values])
            elif kind == "add_sheet":
                name = str(op.get("name") or "").strip()
                if not name:
                    raise ValidateErrorException("add_sheet 需要 name")
                if name in workbook.sheetnames:
                    raise ValidateErrorException(f"工作表已存在：{name}")
                workbook.create_sheet(title=name)
            elif kind == "rename_sheet":
                worksheet = _sheet(op)
                new_name = str(op.get("new_name") or "").strip()
                if not new_name:
                    raise ValidateErrorException("rename_sheet 需要 new_name")
                if new_name in workbook.sheetnames:
                    raise ValidateErrorException(f"工作表已存在：{new_name}")
                worksheet.title = new_name
            else:
                raise ValidateErrorException(f"xlsx 不支持的操作：{kind or '（空）'}")

        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    @staticmethod
    def _coerce_cell_value(value: Any) -> Any:
        """JSON 值直接写入；字符串保持字符串（避免把 "007" 变成数字）。"""
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return str(value)

    # ---- pptx ----

    def _edit_pptx(self, content: bytes, ops: list[dict[str, Any]]) -> bytes:
        from pptx import Presentation

        presentation = Presentation(io.BytesIO(content))

        def _slide(target: dict[str, Any]):
            index = int(target.get("slide", -1))
            if not (0 <= index < len(presentation.slides)):
                raise ValidateErrorException(
                    f"幻灯片索引越界：{index}（共 {len(presentation.slides)} 页）"
                )
            return presentation.slides[index]

        for op in ops:
            kind = _op_kind(op)
            if kind == "set_slide_title":
                slide = _slide(op)
                title = slide.shapes.title
                if title is None:
                    raise ValidateErrorException("该页没有标题占位符")
                title.text = str(op.get("text") or "")
            elif kind == "set_slide_bullets":
                slide = _slide(op)
                body = self._find_body_placeholder(slide)
                if body is None:
                    raise ValidateErrorException("该页没有正文占位符")
                bullets = op.get("bullets")
                if not isinstance(bullets, list):
                    raise ValidateErrorException("set_slide_bullets 需要 bullets 数组")
                self._fill_bullets(body.text_frame, bullets)
            elif kind == "set_shape_text":
                slide = _slide(op)
                shape_index = int(op.get("shape_index", -1))
                shapes = list(slide.shapes)
                if not (0 <= shape_index < len(shapes)):
                    raise ValidateErrorException(f"形状索引越界：{shape_index}")
                shape = shapes[shape_index]
                if not getattr(shape, "has_text_frame", False):
                    raise ValidateErrorException("目标形状不支持文本")
                shape.text_frame.text = str(op.get("text") or "")
            elif kind == "add_slide":
                layout_index = int(op.get("layout", 1))
                layouts = list(presentation.slide_layouts)
                if not (0 <= layout_index < len(layouts)):
                    raise ValidateErrorException(f"版式索引越界：{layout_index}")
                slide = presentation.slides.add_slide(layouts[layout_index])
                if slide.shapes.title is not None:
                    slide.shapes.title.text = str(op.get("title") or "")
                bullets = op.get("bullets")
                if isinstance(bullets, list) and bullets:
                    body = self._find_body_placeholder(slide)
                    if body is not None:
                        self._fill_bullets(body.text_frame, bullets)
            elif kind == "delete_slide":
                index = int(op.get("slide", -1))
                if not (0 <= index < len(presentation.slides)):
                    raise ValidateErrorException(
                        f"幻灯片索引越界：{index}（共 {len(presentation.slides)} 页）"
                    )
                slide_id_list = presentation.slides._sldIdLst
                slide_ids = list(slide_id_list)
                slide_id_list.remove(slide_ids[index])
            else:
                raise ValidateErrorException(f"pptx 不支持的操作：{kind or '（空）'}")

        buffer = io.BytesIO()
        presentation.save(buffer)
        return buffer.getvalue()

    # ---- pdf（页级操作 + 叠加文字；不支持修改正文文字） ----

    def _edit_pdf(self, content: bytes, ops: list[dict[str, Any]]) -> bytes:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(io.BytesIO(content))
        pages = list(reader.pages)
        metadata: dict[str, str] = {}

        for op in ops:
            kind = _op_kind(op)
            if kind == "delete_page":
                index = int(op.get("page", -1))
                if not (0 <= index < len(pages)):
                    raise ValidateErrorException(
                        f"页码越界：{index}（共 {len(pages)} 页）"
                    )
                if len(pages) <= 1:
                    raise ValidateErrorException("不能删除最后一页（至少保留一页）")
                pages.pop(index)
            elif kind == "move_page":
                source = int(op.get("from", -1))
                target = int(op.get("to", -1))
                if not (0 <= source < len(pages)) or not (0 <= target < len(pages)):
                    raise ValidateErrorException(
                        f"页码越界：from={source} to={target}（共 {len(pages)} 页）"
                    )
                pages.insert(target, pages.pop(source))
            elif kind == "rotate_page":
                index = int(op.get("page", -1))
                degrees = int(op.get("degrees", 0))
                if not (0 <= index < len(pages)):
                    raise ValidateErrorException(
                        f"页码越界：{index}（共 {len(pages)} 页）"
                    )
                if degrees % 90 != 0 or degrees == 0:
                    raise ValidateErrorException("旋转角度必须是 90 的倍数（可为负）")
                pages[index].rotate(degrees)
            elif kind == "add_text":
                index = int(op.get("page", -1))
                if not (0 <= index < len(pages)):
                    raise ValidateErrorException(
                        f"页码越界：{index}（共 {len(pages)} 页）"
                    )
                self._merge_pdf_text_overlay(pages[index], op)
            elif kind == "replace_text":
                index = int(op.get("page", -1))
                if not (0 <= index < len(pages)):
                    raise ValidateErrorException(
                        f"页码越界：{index}（共 {len(pages)} 页）"
                    )
                find = str(op.get("find") or "")
                if not find:
                    raise ValidateErrorException("replace_text 需要 find")
                replaced = self._replace_pdf_page_text(
                    pages[index],
                    find,
                    str(op.get("replace") or ""),
                    color=str(op.get("color") or ""),
                )
                if replaced == 0:
                    raise ValidateErrorException(f"第 {index + 1} 页未找到文本：{find}")
            elif kind == "add_highlight":
                index = int(op.get("page", -1))
                if not (0 <= index < len(pages)):
                    raise ValidateErrorException(
                        f"页码越界：{index}（共 {len(pages)} 页）"
                    )
                self._add_pdf_highlight(pages[index], op)
            elif kind == "set_metadata":
                for key in ("title", "author", "subject"):
                    value = op.get(key)
                    if value is not None:
                        metadata[key] = str(value)
            else:
                raise ValidateErrorException(f"PDF 不支持的操作：{kind or '（空）'}")

        writer = PdfWriter()
        for page in pages:
            writer.add_page(page)
        if metadata:
            info: dict[str, str] = {}
            try:
                for key, value in (reader.metadata or {}).items():
                    info[str(key)] = str(value)
            except Exception:  # noqa: BLE001 - 元数据读取失败不阻塞保存
                info = {}
            if "title" in metadata:
                info["/Title"] = metadata["title"]
            if "author" in metadata:
                info["/Author"] = metadata["author"]
            if "subject" in metadata:
                info["/Subject"] = metadata["subject"]
            try:
                writer.add_metadata(info)
            except Exception:  # noqa: BLE001
                logger.warning("写入 PDF 元数据失败", exc_info=True)

        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()

    @staticmethod
    def _merge_pdf_text_overlay(page: Any, op: dict[str, Any]) -> None:
        """在页面固定位置叠加一行文字（页眉 / 页脚 / 居中），中文走 reportlab CID 字体。"""
        from pypdf import PdfReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen import canvas as pdf_canvas

        text = str(op.get("text") or "").strip()
        if not text:
            raise ValidateErrorException("add_text 需要非空 text")
        position = str(op.get("position") or "footer").strip().lower()
        if position not in PDF_TEXT_POSITIONS:
            raise ValidateErrorException("position 仅支持 header / footer / center")
        size = float(op.get("size") or 14)
        try:
            pdfmetrics.registerFont(UnicodeCIDFont(_PDF_CJK_FONT))
        except Exception:  # noqa: BLE001 - 重复注册是幂等的
            pass

        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        if position == "header":
            y = height - 40 - size
        elif position == "center":
            y = height / 2
        else:
            y = 36
        text_width = pdfmetrics.stringWidth(text, _PDF_CJK_FONT, size)
        x = max(24.0, (width - text_width) / 2)

        buffer = io.BytesIO()
        overlay_canvas = pdf_canvas.Canvas(buffer, pagesize=(width, height))
        overlay_canvas.setFont(_PDF_CJK_FONT, size)
        overlay_canvas.setFillGray(0.15)
        overlay_canvas.drawString(x, y, text)
        overlay_canvas.save()
        buffer.seek(0)
        overlay_page = PdfReader(buffer).pages[0]
        page.merge_page(overlay_page)

    @staticmethod
    def _replace_pdf_page_text(page: Any, find: str, replace: str, *, color: str = "") -> int:
        """**视觉覆盖式**替换 PDF 正文文字：按文本块坐标覆盖原内容并写入新文字。

        实现：pypdf `extract_text(visitor_text=...)` 收集文本块坐标与字号 → reportlab
        画白色矩形覆盖 → 在原位置写入替换后的整块文本。

        已知限制（明确）：只按“文本块”粒度工作（报告类单行文本块效果好；多栏/复杂排版
        位置可能不准）；原文字仍保留在内容流中（复制/搜索仍可能命中旧文本）；旋转页
        不保证坐标正确。彻底改正文需商用 PDF 内核（见 2026-10-19 评估）。
        """
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen import canvas as pdf_canvas

        blocks: list[dict[str, Any]] = []

        def _visitor(text: str, cm: Any, tm: Any, font_dict: Any, font_size: float) -> None:
            if not text or find not in text:
                return
            try:
                x = float(tm[4])
                y = float(tm[5])
                size = float(font_size or 0) or abs(float(tm[3] or 12)) or 12.0
            except Exception:  # noqa: BLE001
                return
            blocks.append({"text": text, "x": x, "y": y, "size": size})

        try:
            page.extract_text(visitor_text=_visitor)
        except Exception:  # noqa: BLE001 - 抽取失败则不替换（调用方报未找到）
            return 0
        if not blocks:
            return 0

        try:
            pdfmetrics.registerFont(UnicodeCIDFont(_PDF_CJK_FONT))
        except Exception:  # noqa: BLE001
            pass

        text_color = (color or "").strip().lstrip("#")
        rgb = (0.1, 0.1, 0.1)
        if len(text_color) == 6:
            try:
                rgb = (
                    int(text_color[0:2], 16) / 255.0,
                    int(text_color[2:4], 16) / 255.0,
                    int(text_color[4:6], 16) / 255.0,
                )
            except ValueError:
                rgb = (0.1, 0.1, 0.1)

        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        buffer = io.BytesIO()
        overlay = pdf_canvas.Canvas(buffer, pagesize=(width, height))
        for block in blocks:
            size = max(float(block["size"]), 6.0)
            original = str(block["text"])
            new_text = original.replace(find, replace)
            text_width = pdfmetrics.stringWidth(original, _PDF_CJK_FONT, size)
            # 先覆盖原文字（白底），再写替换后的整块文本
            overlay.setFillColorRGB(1, 1, 1)
            overlay.rect(
                block["x"] - 1,
                block["y"] - size * 0.35,
                text_width + 4,
                size * 1.55,
                stroke=0,
                fill=1,
            )
            overlay.setFillColorRGB(*rgb)
            overlay.setFont(_PDF_CJK_FONT, size)
            overlay.drawString(block["x"], block["y"], new_text)
        overlay.save()
        buffer.seek(0)
        from pypdf import PdfReader
        page.merge_page(PdfReader(buffer).pages[0])
        return len(blocks)

    @staticmethod
    def _add_pdf_highlight(page: Any, op: dict[str, Any]) -> None:
        """在页面指定矩形区域叠加半透明高亮（PDF 坐标：左下原点，单位 pt）。"""
        from reportlab.pdfgen import canvas as pdf_canvas

        try:
            x = float(op.get("x"))
            y = float(op.get("y"))
            rect_width = float(op.get("width"))
            rect_height = float(op.get("height"))
        except (TypeError, ValueError):
            raise ValidateErrorException(
                "add_highlight 需要数值 x / y / width / height（PDF 坐标）"
            ) from None
        if rect_width <= 0 or rect_height <= 0:
            raise ValidateErrorException("add_highlight 的 width / height 必须大于 0")

        color = str(op.get("color") or "#FFEB3B").strip().lstrip("#")
        try:
            rgb = (
                int(color[0:2], 16) / 255.0,
                int(color[2:4], 16) / 255.0,
                int(color[4:6], 16) / 255.0,
            )
        except Exception:  # noqa: BLE001
            rgb = (1.0, 0.92, 0.23)

        page_width = float(page.mediabox.width)
        page_height = float(page.mediabox.height)
        buffer = io.BytesIO()
        overlay = pdf_canvas.Canvas(buffer, pagesize=(page_width, page_height))
        overlay.saveState()
        try:
            overlay.setFillColorRGB(*rgb, alpha=0.35)  # type: ignore[call-arg]
        except TypeError:
            overlay.setFillColorRGB(*rgb)
            try:
                overlay.setFillAlpha(0.35)
            except Exception:  # noqa: BLE001
                pass
        overlay.rect(x, y, rect_width, rect_height, stroke=0, fill=1)
        overlay.restoreState()
        overlay.save()
        buffer.seek(0)
        from pypdf import PdfReader
        page.merge_page(PdfReader(buffer).pages[0])

    @staticmethod
    def _find_body_placeholder(slide: Any):
        for placeholder in slide.placeholders:
            if placeholder.placeholder_format.idx == 1:
                return placeholder
        return None

    @staticmethod
    def _fill_bullets(text_frame: Any, bullets: list[Any]) -> None:
        text_frame.clear()
        for index, bullet in enumerate(bullets):
            paragraph = text_frame.paragraphs[0] if index == 0 else text_frame.add_paragraph()
            paragraph.text = str(bullet)
