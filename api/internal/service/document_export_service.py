"""文档导出服务：把 Markdown 内容渲染为 docx / xlsx / pptx / pdf。

**为什么需要**：用户说「导出成 Word」时，Agent 此前只能走 `os_terminal` 在用户电脑上
`pip install python-docx` 再跑脚本——触发高危审批、依赖用户机器环境、失败率高。
本服务把渲染放在平台侧（无需用户机器装任何依赖），产物直接进用户文件中心「产物/」。

实现口径：只用开源库（python-docx / openpyxl / python-pptx / reportlab，均为 MIT/BSD），
不引入任何专有代码；Markdown 解析为轻量自研（标题/段落/列表/表格/代码块/引用），
覆盖用户导出文档的常见结构，不做完整 CommonMark 兼容。

入库复用**唯一实现** `FileCenterService.save_generated_asset`（与沙箱产物、图片/视频产物同一入口）。
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

SUPPORTED_FORMATS = ("docx", "xlsx", "pptx", "pdf")

# 用户/模型常说的格式别名 → 规范格式（唯一权威，工具层只引用不再各写一套）
FORMAT_ALIASES = {
    "word": "docx",
    "doc": "docx",
    "docx": "docx",
    "excel": "xlsx",
    "xls": "xlsx",
    "xlsx": "xlsx",
    "csv": "xlsx",
    "ppt": "pptx",
    "pptx": "pptx",
    "pdf": "pdf",
}

FORMAT_LABELS = {
    "docx": "Word 文档（.docx）",
    "xlsx": "Excel 表格（.xlsx）",
    "pptx": "PPT 演示文稿（.pptx）",
    "pdf": "PDF 文档（.pdf）",
}

# 导出产物在对象存储中的目录前缀（文件中心树内统一挂到「产物/」）
_GENERATED_FOLDER = "generated-documents"

# 中文字体：docx 需显式设置 East Asian 字体，否则 MS Word 中文回退为宋体/乱码感
_DOCX_CJK_FONT = "微软雅黑"
_DOCX_LATIN_FONT = "Calibri"
_PDF_CJK_FONT = "STSong-Light"  # reportlab 内置 CID 字体，无需外部字体文件


@dataclass
class MarkdownBlock:
    """解析后的 Markdown 块。"""

    kind: str  # heading | paragraph | bullet | ordered | code | quote | table
    text: str = ""
    level: int = 0
    items: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    language: str = ""


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_ORDERED_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_FENCE_RE = re.compile(r"^```\s*([A-Za-z0-9_+-]*)\s*$")


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def parse_markdown_blocks(content: str) -> list[MarkdownBlock]:
    """把 Markdown 文本解析为块序列（轻量实现，覆盖导出场景的常见结构）。"""
    blocks: list[MarkdownBlock] = []
    lines = str(content or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    index = 0
    paragraph_buffer: list[str] = []

    def _flush_paragraph() -> None:
        if paragraph_buffer:
            blocks.append(MarkdownBlock(kind="paragraph", text=" ".join(paragraph_buffer).strip()))
            paragraph_buffer.clear()

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        fence = _FENCE_RE.match(stripped)
        if fence:
            _flush_paragraph()
            language = fence.group(1) or ""
            index += 1
            code_lines: list[str] = []
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            index += 1  # 跳过收尾 ```
            blocks.append(
                MarkdownBlock(kind="code", text="\n".join(code_lines), language=language)
            )
            continue

        if stripped == "":
            _flush_paragraph()
            index += 1
            continue

        heading = _HEADING_RE.match(stripped)
        if heading:
            _flush_paragraph()
            blocks.append(
                MarkdownBlock(kind="heading", text=heading.group(2).strip(), level=len(heading.group(1)))
            )
            index += 1
            continue

        # 表格：当前行含 |，下一行是分隔行
        if "|" in stripped and index + 1 < len(lines) and _TABLE_SEP_RE.match(lines[index + 1]):
            _flush_paragraph()
            header = _split_table_row(stripped)
            index += 2
            rows: list[list[str]] = [header]
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_split_table_row(lines[index]))
                index += 1
            blocks.append(MarkdownBlock(kind="table", rows=rows))
            continue

        bullet = _BULLET_RE.match(line)
        if bullet:
            _flush_paragraph()
            items = [bullet.group(1).strip()]
            index += 1
            while index < len(lines):
                nested = _BULLET_RE.match(lines[index])
                if not nested:
                    break
                items.append(nested.group(1).strip())
                index += 1
            blocks.append(MarkdownBlock(kind="bullet", items=items))
            continue

        ordered = _ORDERED_RE.match(line)
        if ordered:
            _flush_paragraph()
            items = [ordered.group(1).strip()]
            index += 1
            while index < len(lines):
                nested = _ORDERED_RE.match(lines[index])
                if not nested:
                    break
                items.append(nested.group(1).strip())
                index += 1
            blocks.append(MarkdownBlock(kind="ordered", items=items))
            continue

        if stripped.startswith(">"):
            _flush_paragraph()
            blocks.append(MarkdownBlock(kind="quote", text=stripped.lstrip("> ").strip()))
            index += 1
            continue

        paragraph_buffer.append(stripped)
        index += 1

    _flush_paragraph()
    return blocks


def drop_title_duplicate(blocks: list[MarkdownBlock], title: str) -> list[MarkdownBlock]:
    """首个一级标题与文档标题相同时丢弃它。

    用户常把标题同时写在标题参数与正文首行（`# 标题`），两个都渲染会出现重复标题；
    统一在渲染前处理一次，四种格式共享同一口径（避免每个 renderer 各写一套）。
    """
    normalized_title = _clean_inline(title)
    if not normalized_title or not blocks:
        return blocks
    first = blocks[0]
    if first.kind == "heading" and first.level == 1 and _clean_inline(first.text) == normalized_title:
        return blocks[1:]
    return blocks


_INLINE_RE = re.compile(r"(\*\*.+?\*\*|__.+?__|\*[^*]+?\*|`[^`]+?`)")
_EMOJI_STRIP_RE = re.compile(r"^[^\w\u4e00-\u9fff（(\[]+")


def _clean_inline(text: str) -> str:
    """去掉标题前的装饰性 emoji/符号（导出文档里它们只会变成方块或噪音）。"""
    return _EMOJI_STRIP_RE.sub("", str(text or "").strip()).strip()


def _iter_inline_runs(text: str):
    """把行内 Markdown 拆成 (片段, 是否加粗, 是否斜体, 是否等宽) 序列。"""
    for piece in _INLINE_RE.split(str(text or "")):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            yield piece[2:-2], True, False, False
        elif piece.startswith("__") and piece.endswith("__") and len(piece) > 4:
            yield piece[2:-2], True, False, False
        elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
            yield piece[1:-1], False, True, False
        elif piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            yield piece[1:-1], False, False, True
        else:
            yield piece, False, False, False


def _set_run_fonts(run: Any, *, size: float | None = None) -> None:
    """统一设置 run 的中英文字体（docx 中文必须设 w:eastAsia，否则字形回退）。"""
    from docx.oxml.ns import qn

    run.font.name = _DOCX_LATIN_FONT
    if size is not None:
        run.font.size = _pt(size)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), _DOCX_CJK_FONT)
    rfonts.set(qn("w:ascii"), _DOCX_LATIN_FONT)
    rfonts.set(qn("w:hAnsi"), _DOCX_LATIN_FONT)


def _pt(value: float):
    from docx.shared import Pt

    return Pt(value)


def _add_runs(paragraph: Any, text: str, *, size: float | None = None) -> None:
    for piece, bold, italic, mono in _iter_inline_runs(text):
        run = paragraph.add_run(piece)
        run.bold = bold
        run.italic = italic
        if mono:
            run.font.name = "Consolas"
        _set_run_fonts(run, size=size)


def render_docx(title: str, blocks: list[MarkdownBlock]) -> bytes:
    """渲染 Word 文档：标题层级、段落、列表、表格、代码块、引用。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import RGBColor

    document = Document()
    # 正文默认字体（避免默认 Calibri 与中文混排字形不一致）
    style = document.styles["Normal"]
    style.font.name = _DOCX_LATIN_FONT
    style.font.size = _pt(11)

    if title:
        heading = document.add_heading(level=0)
        run = heading.add_run(_clean_inline(title))
        _set_run_fonts(run, size=22)
        run.bold = True
        heading.alignment = WD_ALIGN_PARAGRAPH.CENTER

    for block in blocks:
        if block.kind == "heading":
            level = min(max(block.level, 1), 4)
            heading = document.add_heading(level=level)
            run = heading.add_run(_clean_inline(block.text))
            _set_run_fonts(run, size={1: 18, 2: 15, 3: 13, 4: 12}[level])
            run.bold = True
        elif block.kind == "paragraph":
            paragraph = document.add_paragraph()
            _add_runs(paragraph, block.text)
        elif block.kind == "bullet":
            for item in block.items:
                paragraph = document.add_paragraph(style="List Bullet")
                _add_runs(paragraph, item)
        elif block.kind == "ordered":
            for item in block.items:
                paragraph = document.add_paragraph(style="List Number")
                _add_runs(paragraph, item)
        elif block.kind == "quote":
            paragraph = document.add_paragraph(style="Intense Quote")
            _add_runs(paragraph, block.text)
        elif block.kind == "code":
            paragraph = document.add_paragraph()
            run = paragraph.add_run(block.text)
            run.font.name = "Consolas"
            run.font.size = _pt(9.5)
            run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
        elif block.kind == "table" and block.rows:
            table = document.add_table(rows=0, cols=len(block.rows[0]))
            table.style = "Table Grid"
            for row_index, row in enumerate(block.rows):
                cells = table.add_row().cells
                for cell_index, cell_text in enumerate(row[: len(cells)]):
                    cell = cells[cell_index]
                    cell.text = ""
                    paragraph = cell.paragraphs[0]
                    _add_runs(paragraph, cell_text, size=10)
                    if row_index == 0:
                        for run in paragraph.runs:
                            run.bold = True

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def render_xlsx(title: str, blocks: list[MarkdownBlock]) -> bytes:
    """渲染 Excel：每个 Markdown 表格一张工作表（无表格时报错，由工具层给可读提示）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    tables = [block for block in blocks if block.kind == "table" and block.rows]
    if not tables:
        raise ValueError("内容里没有表格，无法导出 Excel：请提供 Markdown 表格（| 表头 | … |）")

    workbook = Workbook()
    workbook.remove(workbook.active)
    heading_titles = [block.text for block in blocks if block.kind == "heading"]
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="4472C4")

    for table_index, table in enumerate(tables, start=1):
        sheet_title = (
            heading_titles[table_index - 1] if table_index - 1 < len(heading_titles) else ""
        ) or (title if len(tables) == 1 and title else f"Sheet{table_index}")
        # Excel 工作表名限制：≤31 字符且不含 : \ / ? * [ ]
        safe_title = re.sub(r"[:\\/?*\[\]]", "_", sheet_title)[:31] or f"Sheet{table_index}"
        sheet = workbook.create_sheet(title=safe_title)
        for row_index, row in enumerate(table.rows, start=1):
            for column_index, value in enumerate(row, start=1):
                cell = sheet.cell(row=row_index, column=column_index, value=value)
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                if row_index == 1:
                    cell.font = header_font
                    cell.fill = header_fill
        # 列宽按内容自适应（中文按 2 个字符宽估算）
        for column_index in range(1, len(table.rows[0]) + 1):
            width = 8
            for row in table.rows:
                if column_index - 1 < len(row):
                    text = str(row[column_index - 1])
                    width = max(width, min(48, sum(2 if ord(ch) > 127 else 1 for ch in text) + 2))
            sheet.column_dimensions[get_column_letter(column_index)].width = width
        sheet.freeze_panes = "A2"

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def render_pptx(title: str, blocks: list[MarkdownBlock]) -> bytes:
    """渲染 PPT：标题页 + 以「二级标题」为分页单位的要点页。"""
    from pptx import Presentation
    from pptx.util import Pt as PptPt

    presentation = Presentation()

    def _set_text_font(text_frame: Any) -> None:
        for paragraph in text_frame.paragraphs:
            for run in paragraph.runs:
                run.font.name = _DOCX_CJK_FONT
                run.font.size = PptPt(18)

    # 封面
    cover = presentation.slides.add_slide(presentation.slide_layouts[0])
    cover.shapes.title.text = _clean_inline(title) or "演示文稿"
    if len(cover.placeholders) > 1:
        cover.placeholders[1].text = ""
    _set_text_font(cover.shapes.title.text_frame)

    def _new_bullet_slide(slide_title: str, bullets: list[str]) -> None:
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = _clean_inline(slide_title)
        _set_text_font(slide.shapes.title.text_frame)
        body = slide.placeholders[1].text_frame
        body.clear()
        for index, bullet in enumerate(bullets):
            paragraph = body.paragraphs[0] if index == 0 else body.add_paragraph()
            paragraph.text = _clean_inline(bullet)
            paragraph.level = 0
        _set_text_font(body)

    current_title = ""
    current_bullets: list[str] = []
    for block in blocks:
        if block.kind == "heading" and block.level <= 2:
            if current_title:
                _new_bullet_slide(current_title, current_bullets)
            current_title = block.text
            current_bullets = []
        elif block.kind in {"bullet", "ordered"}:
            current_bullets.extend(block.items)
        elif block.kind == "paragraph" and block.text:
            current_bullets.append(block.text)
        elif block.kind == "heading":
            current_bullets.append(block.text)

    if current_title or current_bullets:
        _new_bullet_slide(current_title or (title or "内容"), current_bullets)
    if len(presentation.slides) == 1:
        # 只有封面：补一页把正文塞进去，避免导出「空 PPT」
        _new_bullet_slide(title or "内容", [
            block.text for block in blocks if block.text
        ][:10] or ["（无内容）"])

    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def render_pdf(title: str, blocks: list[MarkdownBlock]) -> bytes:
    """渲染 PDF：reportlab + 内置 CJK 字体（STSong-Light，无需外部字体文件）。"""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import (
        ListFlowable,
        ListItem,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    pdfmetrics.registerFont(UnicodeCIDFont(_PDF_CJK_FONT))
    base = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle(
            "CjkTitle", parent=base["Title"], fontName=_PDF_CJK_FONT, fontSize=22, alignment=TA_CENTER
        ),
        "h1": ParagraphStyle("CjkH1", parent=base["Heading1"], fontName=_PDF_CJK_FONT, fontSize=17),
        "h2": ParagraphStyle("CjkH2", parent=base["Heading2"], fontName=_PDF_CJK_FONT, fontSize=14.5),
        "h3": ParagraphStyle("CjkH3", parent=base["Heading3"], fontName=_PDF_CJK_FONT, fontSize=12.5),
        "body": ParagraphStyle(
            "CjkBody", parent=base["BodyText"], fontName=_PDF_CJK_FONT, fontSize=10.5, leading=17
        ),
        "quote": ParagraphStyle(
            "CjkQuote",
            parent=base["BodyText"],
            fontName=_PDF_CJK_FONT,
            fontSize=10.5,
            leading=17,
            leftIndent=10,
            textColor=colors.HexColor("#555555"),
        ),
        "code": ParagraphStyle(
            "CjkCode",
            parent=base["Code"],
            fontName=_PDF_CJK_FONT,
            fontSize=9,
            leading=13,
            backColor=colors.HexColor("#F5F5F5"),
            borderPadding=4,
        ),
    }

    def _escape(text: str) -> str:
        return (
            str(text or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    def _inline_html(text: str) -> str:
        out = _escape(text)
        out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
        out = re.sub(r"`([^`]+?)`", r"<font face='Courier'>\1</font>", out)
        return out

    story: list[Any] = []
    if title:
        story.append(Paragraph(_escape(_clean_inline(title)), styles["title"]))
        story.append(Spacer(1, 6 * mm))

    for block in blocks:
        if block.kind == "heading":
            style = {1: styles["h1"], 2: styles["h2"]}.get(block.level, styles["h3"])
            story.append(Paragraph(_escape(_clean_inline(block.text)), style))
        elif block.kind == "paragraph":
            story.append(Paragraph(_inline_html(block.text), styles["body"]))
        elif block.kind in {"bullet", "ordered"}:
            story.append(
                ListFlowable(
                    [ListItem(Paragraph(_inline_html(item), styles["body"])) for item in block.items],
                    bulletType="1" if block.kind == "ordered" else "bullet",
                    leftIndent=14,
                )
            )
        elif block.kind == "quote":
            story.append(Paragraph(_inline_html(block.text), styles["quote"]))
        elif block.kind == "code":
            story.append(Paragraph(_escape(block.text).replace("\n", "<br/>"), styles["code"]))
        elif block.kind == "table" and block.rows:
            data = [[Paragraph(_inline_html(cell), styles["body"]) for cell in row] for row in block.rows]
            table = Table(data, hAlign="LEFT")
            table.setStyle(
                TableStyle(
                    [
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#BFBFBF")),
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EDF2FA")),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 4),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(table)
            story.append(Spacer(1, 3 * mm))

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
        title=title or "document",
    )
    document.build(story or [Paragraph("（无内容）", styles["body"])])
    return buffer.getvalue()


_RENDERERS = {
    "docx": render_docx,
    "xlsx": render_xlsx,
    "pptx": render_pptx,
    "pdf": render_pdf,
}

_MIME_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "pdf": "application/pdf",
}


@dataclass
class DocumentExportResult:
    """导出结果：入库文件信息 + 可读摘要。"""

    ok: bool
    file_id: str = ""
    # 文件中心节点 id（工作台「文件」作业面据此提供在线编辑；入树失败时为空）
    entry_id: str = ""
    name: str = ""
    size: int = 0
    url: str = ""
    folder: str = ""
    error: str = ""


def _normalize_filename(title: str, fmt: str, filename: str = "") -> str:
    base = str(filename or "").strip() or str(title or "").strip() or "文档"
    base = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", base).strip("._ ") or "文档"
    if not base.lower().endswith(f".{fmt}"):
        base = f"{base}.{fmt}"
    return base[:120]


class DocumentExportService:
    """把 Markdown 内容渲染为文档并存入用户文件中心。"""

    def export(
        self,
        account_id: Any,
        *,
        title: str = "",
        content: str = "",
        fmt: str = "docx",
        filename: str = "",
    ) -> DocumentExportResult:
        requested_format = str(fmt or "docx").strip().lower().lstrip(".")
        normalized_format = FORMAT_ALIASES.get(requested_format, "")
        if normalized_format not in SUPPORTED_FORMATS:
            return DocumentExportResult(
                ok=False,
                error=f"不支持的导出格式：{fmt or '（空）'}，可选：{'/'.join(SUPPORTED_FORMATS)}",
            )
        normalized_content = str(content or "").strip()
        if not normalized_content and not str(title or "").strip():
            return DocumentExportResult(ok=False, error="内容为空，无法导出文档")

        blocks = drop_title_duplicate(parse_markdown_blocks(normalized_content), title)
        try:
            payload = _RENDERERS[normalized_format](str(title or "").strip(), blocks)
        except ValueError as exc:
            return DocumentExportResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "文档渲染失败 format=%s title=%s", normalized_format, title, exc_info=True
            )
            return DocumentExportResult(ok=False, error=f"文档渲染失败：{exc}")

        file_name = _normalize_filename(title, normalized_format, filename)
        try:
            from app.http.module import injector
            from internal.service.file_center_service import FileCenterService

            saved = injector.get(FileCenterService).save_generated_asset(
                account_id,
                filename=file_name,
                content=payload,
                mime_type=_MIME_TYPES[normalized_format],
                folder=_GENERATED_FOLDER,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("文档产物入库失败 name=%s", file_name, exc_info=True)
            return DocumentExportResult(ok=False, error=f"文档已生成但入库失败：{exc}")

        upload_file = saved["upload_file"]
        return DocumentExportResult(
            ok=True,
            file_id=str(getattr(upload_file, "id", "")),
            entry_id=str(getattr(saved.get("entry"), "id", "") or ""),
            name=str(getattr(upload_file, "name", "") or file_name),
            size=int(getattr(upload_file, "size", 0) or 0),
            url=str(saved.get("url") or ""),
            folder="产物",
        )
