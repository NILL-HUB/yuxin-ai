"""PDF → 结构化文字描述（视觉模型"看完写下来"，而不是把原文塞给主 LLM）。

## 为什么不直接把 PDF 文本塞给 LLM（2026-12-04 用户定调）

用户原话：「全部都直接让视觉模型把内容用文字描述出来，让模型看完之后提炼内容来工作，
而不是塞给 LLM 一堆难以处理的语料和图片」。

原因：
- 大 PDF 的体积来自**扫描页/内嵌高分辨率图**，不是文字量；截断文字毫无意义
- 几百页原文会直接撑爆上下文窗口
- 图表、版式、流程图等视觉信息，纯文本抽取会全部丢失

所以流程是：**逐页渲染成图 → 压缩 → 视觉模型描述该页 → 拼成文字**。
页面数再多也不会截断内容，只是输出的是「每页一段描述」而非原始语料。

## 与其他模块的分工

- 文本抽取仍用 `FileExtractor`（pypdf）——纯文字 PDF 走它更快更省，不必逐页看图
- 本模块负责「有视觉内容 / 无文字层」的 PDF
- 图片压缩统一走 `internal/lib/image_compress.py`
"""

from __future__ import annotations

import logging
import os
import tempfile
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# 每批送给视觉模型的页数：一次调用描述多页，显著减少调用次数
PAGES_PER_BATCH = 6
# 渲染分辨率（DPI）：150 足够看清正文与图表，再高只增加体积与耗时
RENDER_DPI = 150
# 单份 PDF 最多描述页数（0 = 不限）。默认不限，由上层按 token 预算决定是否降级
DEFAULT_MAX_PAGES = 0
# 纯文字页判定阈值：**只要有可读文字就优先用文本**。
# 历史值 200 太高：一页普通 A4 的正文往往只有几十字（标题页/图表页尤甚），
# 结果被误判成「无文字层」转去视觉识别——实测视觉模型会把中文小字读成
# 「无法辨识的方块条」，白白丢失本可以 100% 准确的文字内容（2026-12-04 E2E 复现）。
# 现在的策略：文字 ≥ 10 字就当作有文字层，同时仍把页面渲图交给视觉模型补充
# **图表/版式**信息（两者互补，而不是二选一）。
MIN_TEXT_LAYER_CHARS = 10

_PAGE_PROMPT = (
    "这是一份文档的第 {start}-{end} 页（共 {total} 页）。请逐页用中文客观描述页面内容，"
    "格式为「第 N 页：<描述>」。必须覆盖：标题与正文要点、表格的关键行列与数值、"
    "图表/流程图表达的关系与趋势、图片里可见的文字。不要臆测、不要总结成一句泛泛的话，"
    "每页至少写 2 句。"
)


@dataclass
class PdfDigestResult:
    """PDF 解析结果。"""

    text: str = ""
    keyframes: list[str] = field(default_factory=list)
    page_count: int = 0
    described_pages: int = 0
    truncated: bool = False
    notes: list[str] = field(default_factory=list)


def _render_pages_to_data_uris(
    pdf_path: str, *, start: int, end: int, dpi: int = RENDER_DPI
) -> list[str]:
    """把 [start, end) 页渲染成压缩后的 data URI 列表。

    用 `pypdfium2` 的惰性按页访问——不把整份 PDF 读进内存，
    几 GB 的扫描件也能逐页处理。
    """
    from internal.lib.image_compress import compress_image_to_data_uri

    uris: list[str] = []
    pdf = None
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(pdf_path)
        scale = dpi / 72.0
        for index in range(start, end):
            try:
                page = pdf[index]
                bitmap = page.render(scale=scale)
                pil_image = bitmap.to_pil()
                from io import BytesIO

                buffer = BytesIO()
                pil_image.save(buffer, format="PNG")
                uri = compress_image_to_data_uri(buffer.getvalue(), "image/png")
                if uri:
                    uris.append(uri)
                # 主动释放：逐页处理的关键，否则大文档会累积内存
                pil_image.close()
                page.close()
            except Exception:  # noqa: BLE001 - 单页失败跳过，不影响其他页
                logger.warning("PDF 第 %d 页渲染失败（跳过）", index + 1, exc_info=True)
    except Exception:  # noqa: BLE001
        logger.warning("PDF 打开失败: %s", pdf_path, exc_info=True)
    finally:
        if pdf is not None:
            try:
                pdf.close()
            except Exception:  # noqa: BLE001
                pass
    return uris


def _extract_page_texts(pdf_path: str, *, start: int, end: int) -> list[str]:
    """抽取 [start, end) 页的文字层（可能是空串，表示扫描页）。"""
    texts: list[str] = []
    try:
        from pypdf import PdfReader

        reader = PdfReader(pdf_path)
        for index in range(start, min(end, len(reader.pages))):
            try:
                texts.append(str(reader.pages[index].extract_text() or "").strip())
            except Exception:  # noqa: BLE001
                texts.append("")
    except Exception:  # noqa: BLE001
        logger.warning("PDF 文字层抽取失败: %s", pdf_path, exc_info=True)
    return texts


def _count_pages(pdf_path: str) -> int:
    try:
        from pypdf import PdfReader

        return len(PdfReader(pdf_path).pages)
    except Exception:  # noqa: BLE001
        return 0


def digest_pdf(
    pdf_path: str,
    *,
    display_name: str = "",
    max_pages: int = DEFAULT_MAX_PAGES,
    account_id: str = "",
) -> PdfDigestResult:
    """把 PDF 逐页转成文字描述（视觉为主，文字层为辅）。

    `max_pages=0` 表示不限，全量处理；上层若因预算需要限制，显式传入即可，
    并在 `notes` 里对用户说明（不允许静默少处理）。
    """
    from internal.core.vision.vision_invoke import invoke_vision_model_multi

    result = PdfDigestResult()
    total = _count_pages(pdf_path)
    if total <= 0:
        result.notes.append("PDF 无法读取页数或文件损坏")
        return result

    result.page_count = total
    limit = total if max_pages <= 0 else min(total, max_pages)
    if limit < total:
        result.truncated = True
        result.notes.append(
            f"文档共 {total} 页，本次解析前 {limit} 页（可指定页码范围深入查看）"
        )

    label = os.path.basename(display_name or pdf_path)
    sections: list[str] = [f"【文档附件：{label}】共 {total} 页"]

    for batch_start in range(0, limit, PAGES_PER_BATCH):
        batch_end = min(batch_start + PAGES_PER_BATCH, limit)
        page_texts = _extract_page_texts(pdf_path, start=batch_start, end=batch_end)

        # 文字层优先：**有可读文字就直接用原文**（准确率 100%，成本为零）。
        # 视觉模型只用来补「文字层拿不到的东西」（图表、版式、扫描件图像），
        # 而不是取代文字——否则中文小字会被读成「无法辨识的方块」。
        pages_with_text: list[int] = []
        pages_without_text: list[int] = []
        for offset, text in enumerate(page_texts):
            page_no = batch_start + offset
            if text.strip():
                pages_with_text.append(page_no)
            else:
                pages_without_text.append(page_no)

        for page_no in pages_with_text:
            text = page_texts[page_no - batch_start]
            sections.append(f"第 {page_no + 1} 页（文字层）：\n{text}")

        # 无文字层的页（扫描件/纯图片页）必须靠视觉识别；
        # 有文字层的页**也**再渲一遍交给视觉模型补图表/版式——文字与图像互补，
        # 而不是二选一（只取文字会丢图表，只取图像会读错小字）。
        vision_pages = list(range(batch_start, batch_end))
        if vision_pages:
            uris = _render_pages_to_data_uris(
                pdf_path,
                start=min(vision_pages),
                end=max(vision_pages) + 1,
            )
            if uris:
                prompt = _PAGE_PROMPT.format(
                    start=min(vision_pages) + 1,
                    end=max(vision_pages) + 1,
                    total=total,
                )
                try:
                    description = invoke_vision_model_multi(
                        uris, prompt, account_id=account_id or None
                    )
                    if description:
                        sections.append(
                            f"第 {min(vision_pages) + 1}-{max(vision_pages) + 1} 页（图表/版式补充）：\n"
                            f"{str(description).strip()}"
                        )
                        result.described_pages += len(vision_pages)
                except Exception:  # noqa: BLE001 - 视觉失败不影响已抽到的文字
                    logger.warning("PDF 第 %s 页视觉描述失败", vision_pages, exc_info=True)
                    if pages_without_text:
                        result.notes.append(
                            f"第 {min(pages_without_text) + 1}-{max(pages_without_text) + 1} 页"
                            "是图片/扫描页，图像识别未成功，本轮没读到这些页的内容"
                        )

    result.text = "\n\n".join(sections)
    return result
