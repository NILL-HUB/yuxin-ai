"""附件 digest 层测试（2026-12-04 一个 `+` 号支持所有文件）。

守四件事：
1. **类型判定单一权威**：URL/key 后缀 → image/audio/video/document，
   调用点不再各自判断。
2. **失败隔离**：单个附件解析失败只跳过它，不阻断整轮对话。
3. **不截断**：超长附件走分层摘要（而不是砍掉后半部分），且说明要告知用户。
4. **归属校验**：`file_urls` 的 key 必须属于当前账号，否则拒绝（防越权读他人文件）。
"""

from unittest.mock import patch

from internal.core.agent.attachment_digest import (
    AttachmentDigest,
    detect_attachment_kind,
    digest_attachments,
    render_attachment_block,
    resolve_document_name,
)


class TestDetectAttachmentKind:
    """类型判定：MIME/后缀 → 五类。"""

    def test_document_extensions(self):
        for name in ("a.pdf", "b.docx", "c.pptx", "d.xlsx", "e.csv", "f.md", "g.txt"):
            assert detect_attachment_kind(f"2026/12/04/{name}") == "document", name

    def test_media_extensions(self):
        assert detect_attachment_kind("x/a.png") == "image"
        assert detect_attachment_kind("x/a.mp3") == "audio"
        assert detect_attachment_kind("x/a.mp4") == "video"

    def test_query_string_ignored(self):
        """带签名参数的 URL 也要能认出类型（问号后的内容不参与判定）。"""
        assert detect_attachment_kind("https://cdn/x/report.pdf?sign=abc&t=1") == "document"

    def test_unknown(self):
        assert detect_attachment_kind("x/a.exe") == "unknown"
        assert detect_attachment_kind("") == "unknown"


class TestDigestDegradation:
    """失败隔离：任一通道异常都不能让整轮失败。"""

    def test_audio_failure_does_not_break_digest(self):
        with patch(
            "internal.service.memory.media_caption_service.MediaCaptionService.transcribe",
            side_effect=RuntimeError("ASR down"),
        ):
            digest = digest_attachments(audio_urls=["https://x/a.mp3"], account_id="acc")
        assert isinstance(digest, AttachmentDigest)
        assert digest.has_content is False
        # 用户要能看到「转写失败」，而不是静默吞掉
        assert any("语音" in note for note in digest.notes)

    def test_video_failure_does_not_break_digest(self):
        with patch(
            "internal.service.memory.media_caption_service.MediaCaptionService.describe_videos_detailed",
            side_effect=RuntimeError("ffmpeg down"),
        ):
            digest = digest_attachments(video_urls=["https://x/a.mp4"], account_id="acc")
        assert digest.has_content is False
        assert any("视频" in note for note in digest.notes)

    def test_document_failure_does_not_break_digest(self):
        with patch(
            "internal.core.agent.attachment_digest._materialize_document",
            side_effect=ValueError("附件不存在或无权访问"),
        ):
            digest = digest_attachments(file_urls=["2026/12/04/a.pdf"], account_id="acc")
        assert digest.has_content is False
        assert any("文档" in note for note in digest.notes)


class TestDigestHappyPaths:
    """正常路径：内容要真的进 text，而不是只标个 flag。"""

    def test_audio_transcript_injected(self):
        with patch(
            "internal.service.memory.media_caption_service.MediaCaptionService.transcribe",
            return_value=["今天下午三点开会"],
        ):
            digest = digest_attachments(audio_urls=["https://x/a.mp3"], account_id="acc")
        assert digest.has_content is True
        assert "今天下午三点开会" in digest.text
        assert "语音附件 1" in digest.text

    def test_video_timeline_injected(self):
        with patch(
            "internal.service.memory.media_caption_service.MediaCaptionService.describe_videos_detailed",
            return_value=[
                {
                    "summary": "产品演示",
                    "transcript": "这是新版界面",
                    "timeline": [
                        {"time": "00:10", "description": "展示首页"},
                        {"time": "00:20", "description": "打开设置"},
                    ],
                }
            ],
        ):
            digest = digest_attachments(video_urls=["https://x/a.mp4"], account_id="acc")
        assert "产品演示" in digest.text
        assert "00:10" in digest.text and "展示首页" in digest.text
        # 关键帧从 timeline 里带出来（此处 mock 未给帧，只为确认不炸）
        assert digest.has_content is True


class TestKeyframeLimit:
    """关键帧限量：多了挤占上下文。"""

    def test_keyframes_capped(self):
        from internal.core.agent import attachment_digest as module

        frames = [f"data:image/jpeg;base64,{i}" for i in range(10)]
        with patch(
            "internal.core.agent.digesters.pptx_digester.digest_pptx"
        ) as pptx_mock, patch.object(
            module, "_materialize_document", return_value=("x.pptx", "x.pptx")
        ):
            result = type(
                "R",
                (),
                {"text": "幻灯片内容", "keyframes": frames, "notes": []},
            )()
            pptx_mock.return_value = result
            digest = digest_attachments(file_urls=["k/x.pptx"], account_id="acc")

        assert len(digest.keyframes) <= module.MAX_KEYFRAMES


class TestRenderBlock:
    """渲染：内容与说明都要出现，且说明去重。"""

    def test_render_both_sections(self):
        digest = AttachmentDigest(
            text="\n【文档附件：a.pdf】\n正文",
            notes=["已做分层摘要", "已做分层摘要", "附件解析失败"],
            has_content=True,
        )
        block = render_attachment_block(digest)
        assert "【附件内容】" in block
        assert "【附件处理说明】" in block
        # 重复说明只出现一次
        assert block.count("已做分层摘要") == 1

    def test_render_empty(self):
        assert render_attachment_block(AttachmentDigest()) == ""


class TestResolveDocumentName:
    """显示名：查不到记录时退回 key 的文件名，不抛错。"""

    def test_fallback_to_basename(self):
        with patch(
            "internal.core.agent.attachment_digest._resolve_upload_file",
            return_value=None,
        ):
            assert resolve_document_name("2026/12/04/report.pdf", account_id="acc") == "report.pdf"

    def test_empty_key(self):
        assert resolve_document_name("", account_id="acc") == ""


class TestPdfTextLayerPriority:
    """PDF 文字层优先（2026-12-04 E2E 复现的真实缺陷）。

    曾经用「文字 ≥200 字才算有文字层」的阈值，导致一页只有几十字的 PDF
    被误判成扫描件转去视觉识别——实测视觉模型把文字读成「无法辨识的方块条」，
    把本来 100% 准确的文字内容丢掉了。现在的规则：只要有文字就用文字，
    视觉只用于补充图表/版式。
    """

    def test_short_text_page_keeps_text(self, tmp_path):
        """整页只有几十字（标题页）时，文字也必须原样保留。"""
        from unittest.mock import patch

        from internal.core.agent.digesters.pdf_digester import digest_pdf

        sentinel = "Quarterly revenue grew 37 percent"
        pdf_path = tmp_path / "short.pdf"
        pdf_path.write_bytes(b"%PDF-1.4 placeholder")

        with (
            patch(
                "internal.core.agent.digesters.pdf_digester._count_pages",
                return_value=1,
            ),
            patch(
                "internal.core.agent.digesters.pdf_digester._extract_page_texts",
                return_value=[sentinel],
            ),
            patch(
                "internal.core.agent.digesters.pdf_digester._render_pages_to_data_uris",
                return_value=["data:image/jpeg;base64,AAAA"],
            ),
            patch(
                "internal.core.vision.vision_invoke.invoke_vision_model_multi",
                return_value="页面含一张柱状图",
            ),
        ):
            result = digest_pdf(str(pdf_path), display_name="short.pdf")

        # 文字层必须原样出现在结果里（不能被视觉描述取代）
        assert sentinel in result.text
        # 视觉补充也应在（图表信息不丢）
        assert "柱状图" in result.text

    def test_vision_failure_keeps_text(self, tmp_path):
        """视觉调用失败时，已抽到的文字必须保留（不能整页丢失）。"""
        from unittest.mock import patch

        from internal.core.agent.digesters.pdf_digester import digest_pdf

        sentinel = "Important conclusion in plain text"
        pdf_path = tmp_path / "plain.pdf"
        pdf_path.write_bytes(b"%PDF-1.4 placeholder")

        with (
            patch(
                "internal.core.agent.digesters.pdf_digester._count_pages",
                return_value=1,
            ),
            patch(
                "internal.core.agent.digesters.pdf_digester._extract_page_texts",
                return_value=[sentinel],
            ),
            patch(
                "internal.core.agent.digesters.pdf_digester._render_pages_to_data_uris",
                return_value=["data:image/jpeg;base64,AAAA"],
            ),
            patch(
                "internal.core.vision.vision_invoke.invoke_vision_model_multi",
                side_effect=RuntimeError("vision down"),
            ),
        ):
            result = digest_pdf(str(pdf_path), display_name="plain.pdf")

        assert sentinel in result.text
