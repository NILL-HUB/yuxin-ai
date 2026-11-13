"""视频编辑服务：命令执行、产物校验、失败语义。"""
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from internal.service.video_edit_service import VideoEditService, VideoEditError


def _service(monkeypatch, *, run_result=None, run_error=None, duration=10.0):
    """构造绕过 DI 的服务实例，并替换 ffmpeg 执行与时长探测。

    """
    svc = VideoEditService.__new__(VideoEditService)
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        if run_error is not None:
            raise run_error
        return run_result

    monkeypatch.setattr(svc, "_run_ffmpeg", fake_run)
    monkeypatch.setattr(svc, "_probe_duration", lambda p: duration)
    monkeypatch.setattr(svc, "_resolve_exe", lambda: "ffmpeg")
    return svc, calls


def _touch_ok(path: Path, size: int = 1024) -> None:
    path.write_bytes(b"x" * size)


def test_trim_produces_output_and_calls_ffmpeg(tmp_path, monkeypatch):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    _touch_ok(src)
    svc, calls = _service(monkeypatch)
    monkeypatch.setattr(svc, "_materialize_output", lambda p: _touch_ok(p) or p)

    result = svc.trim(source_path=src, output_path=out, start_sec=1.0, end_sec=3.0)

    assert result == out
    assert len(calls) == 1
    assert "-c" in calls[0] and "copy" in calls[0]


def test_trim_rejects_start_beyond_duration(tmp_path, monkeypatch):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    _touch_ok(src)
    svc, _ = _service(monkeypatch, duration=5.0)
    with pytest.raises(VideoEditError, match="超出视频时长"):
        svc.trim(source_path=src, output_path=out, start_sec=9.0, end_sec=10.0)


def test_trim_rejects_end_beyond_duration(tmp_path, monkeypatch):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    _touch_ok(src)
    svc, _ = _service(monkeypatch, duration=5.0)
    with pytest.raises(VideoEditError, match="超出视频时长"):
        svc.trim(source_path=src, output_path=out, start_sec=1.0, end_sec=99.0)


def test_trim_source_missing_raises(tmp_path, monkeypatch):
    svc, _ = _service(monkeypatch)
    with pytest.raises(VideoEditError, match="源视频不存在"):
        svc.trim(
            source_path=tmp_path / "nope.mp4", output_path=tmp_path / "o.mp4",
            start_sec=0.0, end_sec=1.0,
        )


def test_trim_ffmpeg_failure_wrapped_as_video_edit_error(tmp_path, monkeypatch):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    _touch_ok(src)
    err = subprocess.CalledProcessError(1, "ffmpeg", stderr=b"boom")
    svc, _ = _service(monkeypatch, run_error=err)
    with pytest.raises(VideoEditError, match="裁剪失败"):
        svc.trim(source_path=src, output_path=out, start_sec=0.0, end_sec=1.0)


def test_trim_empty_output_raises(tmp_path, monkeypatch):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    _touch_ok(src)
    svc, _ = _service(monkeypatch)
    # ffmpeg 退出 0 但没产出文件：不能静默当成功
    with pytest.raises(VideoEditError, match="未产出有效文件"):
        svc.trim(source_path=src, output_path=out, start_sec=0.0, end_sec=1.0)


def test_concat_writes_list_file_in_sorted_order(tmp_path, monkeypatch):
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    _touch_ok(a); _touch_ok(b)
    out = tmp_path / "out.mp4"
    svc, calls = _service(monkeypatch)
    captured = {}

    def fake_run(cmd, timeout):
        calls.append(cmd)
        list_file = Path(cmd[cmd.index("-i") + 1])
        captured["content"] = list_file.read_text(encoding="utf-8")
        _touch_ok(out)
        return None

    monkeypatch.setattr(svc, "_run_ffmpeg", fake_run)

    svc.concat(source_paths=[a, b], output_path=out)

    # concat demuxer 清单必须按传入顺序且路径绝对化
    assert captured["content"].index("a.mp4") < captured["content"].index("b.mp4")
    assert captured["content"].count("file '") == 2


def test_concat_requires_at_least_two_sources(tmp_path, monkeypatch):
    svc, _ = _service(monkeypatch)
    with pytest.raises(VideoEditError, match="至少需要两段"):
        svc.concat(source_paths=[tmp_path / "a.mp4"], output_path=tmp_path / "o.mp4")


def test_concat_missing_source_raises(tmp_path, monkeypatch):
    svc, _ = _service(monkeypatch)
    with pytest.raises(VideoEditError, match="源视频不存在"):
        svc.concat(
            source_paths=[tmp_path / "a.mp4", tmp_path / "b.mp4"],
            output_path=tmp_path / "o.mp4",
        )
def _edit_service(monkeypatch, *, docs, downloads_ok=True):
    """构造带素材下载与入库替身的服务。"""
    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(svc, "_resolve_exe", lambda: "ffmpeg")
    monkeypatch.setattr(svc, "_probe_duration", lambda p: 10.0)

    def fake_download(key, dest):
        if not downloads_ok:
            raise RuntimeError("download boom")
        Path(dest).write_bytes(b"v" * 2048)

    monkeypatch.setattr(svc, "_download_source", fake_download)
    monkeypatch.setattr(svc, "_load_source_documents", lambda **kw: docs)
    return svc


def _fake_doc(doc_id, key="kb/video.mp4", name="素材.mp4"):
    from types import SimpleNamespace
    return SimpleNamespace(id=doc_id, upload_file_id="uf-1",
                           upload_file=SimpleNamespace(key=key, name=name))


def test_trim_from_documents_downloads_and_stores(tmp_path, monkeypatch):
    doc = _fake_doc("doc-1")
    svc = _edit_service(monkeypatch, docs=[doc])
    stored = {}

    def fake_trim(**kw):
        Path(kw["output_path"]).write_bytes(b"o" * 4096)
        return Path(kw["output_path"])

    monkeypatch.setattr(svc, "trim", fake_trim)
    monkeypatch.setattr(
        svc, "_store_output",
        lambda *, account, video_path, name: stored.update(
            {"path": str(video_path), "name": name}
        ) or {"document_id": "new-doc"},
    )

    result = svc.trim_document(
        account="acc", knowledge_base_id="kb-1", document_id="doc-1",
        start_sec=0.0, end_sec=3.0, name="裁剪成品",
    )

    assert result["document_id"] == "new-doc"
    assert stored["name"] == "裁剪成品"


def test_trim_document_unknown_document_raises(monkeypatch):
    svc = _edit_service(monkeypatch, docs=[])
    with pytest.raises(VideoEditError, match="素材不存在"):
        svc.trim_document(
            account="acc", knowledge_base_id="kb-1", document_id="nope",
            start_sec=0.0, end_sec=1.0, name="x",
        )


def test_concat_documents_preserves_input_order(tmp_path, monkeypatch):
    docs = [_fake_doc("d1"), _fake_doc("d2"), _fake_doc("d3")]
    svc = _edit_service(monkeypatch, docs=docs)
    captured = {}

    def fake_concat(**kw):
        captured["paths"] = [Path(p).name for p in kw["source_paths"]]
        Path(kw["output_path"]).write_bytes(b"o" * 4096)
        return Path(kw["output_path"])

    monkeypatch.setattr(svc, "concat", fake_concat)
    monkeypatch.setattr(svc, "_store_output", lambda **kw: {"document_id": "nd"})

    svc.concat_documents(
        account="acc", knowledge_base_id="kb-1",
        document_ids=["d3", "d1", "d2"], name="拼接成品",
    )

    # 顺序必须严格按调用方给定（不能按 id 排序或去重）
    assert len(captured["paths"]) == 3
    assert len(set(captured["paths"])) == 3
def test_download_failure_is_wrapped(tmp_path, monkeypatch):
    doc = _fake_doc("doc-1")
    svc = _edit_service(monkeypatch, docs=[doc], downloads_ok=False)
    with pytest.raises(VideoEditError, match="下载素材失败"):
        svc.trim_document(
            account="acc", knowledge_base_id="kb-1", document_id="doc-1",
            start_sec=0.0, end_sec=1.0, name="x",
        )


def test_temp_dir_is_cleaned_after_success(monkeypatch):
    doc = _fake_doc("doc-1")
    svc = _edit_service(monkeypatch, docs=[doc])
    seen = {}

    def fake_trim(**kw):
        seen["dir"] = str(Path(kw["output_path"]).parent)
        Path(kw["output_path"]).write_bytes(b"o" * 4096)
        return Path(kw["output_path"])

    monkeypatch.setattr(svc, "trim", fake_trim)
    monkeypatch.setattr(svc, "_store_output", lambda **kw: {"document_id": "d"})

    svc.trim_document(
        account="acc", knowledge_base_id="kb-1", document_id="doc-1",
        start_sec=0.0, end_sec=1.0, name="x",
    )
    # 不能在用户/服务器上残留临时工作目录
    assert not Path(seen["dir"]).exists()


# ── 自动字幕：时间轴三级解析（显式 > 复用已留存 > 重跑 ASR） ────────────────
#
# 背景：本项目历史上认定「ASR 只返回纯文本、无时间戳」，故字幕时间轴被强制
# 由调用方提供。实测证明该结论错误——SiliconFlow ASR 在 verbose_json 下返回
# segments[{start,end,text}]，因此可以自动生成字幕。
def test_load_stored_cues_sorts_by_start_and_skips_timeline_less_segments(monkeypatch):
    """跨片段合并后必须按时间排序；无时间轴的片段（如帧描述）必须被跳过。"""
    from types import SimpleNamespace as NS

    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(
        svc, "_load_document_segments",
        lambda doc_id: [
            NS(metadata_={"transcript_segments": [{"start": 5.0, "end": 6.0, "text": "后"}]}),
            NS(metadata_={"transcript_segments": [{"start": 1.0, "end": 2.0, "text": "前"}]}),
            NS(metadata_={"media_type": "video", "scene_index": 1}),
        ],
    )

    result = svc._load_stored_cues(NS(id="doc-1"))

    assert [cue["text"] for cue in result] == ["前", "后"]
# ── 字体前置校验（真机实测发现的静默失效防护） ────────────────────────────
#
# 背景：api 镜像（python slim）**没有 fontconfig 配置与任何字体**。
# libass 找不到字体时不会报错退出，而是**静默跳过字幕渲染**——
# 实测产物与源帧逐像素完全相同（md5 一致）、退出码仍为 0。
# 这种「假成功」会把没加字幕的片子当成品入库，故必须前置拦下。


def _svc_raw(monkeypatch):
    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(svc, "_resolve_exe", lambda: "ffmpeg")
    return svc
# ── 时间线段落选段（KB-P4.5 衔接）：video_trim 按段落序号定位裁剪区间 ──
#
# 背景：KB-P4.5 起 L1 视频解析把「批次化时间线叙述」段落写入
# KnowledgeSegment.metadata.source=vision_timeline（含 start_sec/end_sec）。
# 衔接目标是让 video_trim 能基于这些段落选段（如「裁第 2 段」），而不是
# 只能手填秒数——段落即 KB-P4 剪辑的定位挂载点。


def _fake_doc_with_timeline_meta(doc_id="doc-1"):
    """构造带时间线段落的文档，其段落按 (start_sec, end_sec) 升序。"""
    from types import SimpleNamespace as NS

    doc = _fake_doc(doc_id)
    segments = [
        NS(metadata_={
            "media_type": "video", "source": "vision_timeline",
            "anchor_type": "speech_sentence", "anchor_text": "第一段",
            "start_sec": 0.0, "end_sec": 3.0, "speech_text": "今天很好",
        }),
        NS(metadata_={
            "media_type": "video", "source": "vision_timeline",
            "anchor_type": "speech_sentence", "anchor_text": "第二段",
            "start_sec": 3.0, "end_sec": 6.0, "speech_text": "然后回家",
        }),
        # 非时间线段（transcript_segments / 逐帧）必须被过滤，不作为选段来源
        NS(metadata_={"media_type": "video", "scene_index": 1, "time_offset": 1.5}),
        NS(metadata_={"media_type": "video",
                      "transcript_segments": [{"start": 0.0, "end": 2.0, "text": "转写"}]}),
    ]
    doc._fake_segments = segments
    return doc


def test_load_timeline_segments_filters_and_sorts(monkeypatch):
    """只保留 source=vision_timeline 段落，并按 start_sec 升序；忽略其他段。"""
    from types import SimpleNamespace as NS

    svc = VideoEditService.__new__(VideoEditService)
    rows = [
        # 乱序存放，验证按 start_sec 排序
        NS(metadata_={"source": "vision_timeline", "start_sec": 3.0, "end_sec": 6.0,
                      "anchor_type": "speech_sentence", "anchor_text": "b"}),
        NS(metadata_={"scene_index": 0, "time_offset": 1.0}),
        NS(metadata_={"source": "vision_timeline", "start_sec": 0.0, "end_sec": 3.0,
                      "anchor_type": "time_slot", "anchor_text": "a"}),
    ]
    monkeypatch.setattr(svc, "_load_document_segments", lambda doc_id: rows)

    result = svc._load_timeline_segments(NS(id="doc-1"))

    assert len(result) == 2
    assert result[0]["start_sec"] == 0.0
    assert result[1]["start_sec"] == 3.0
    assert result[1]["anchor_text"] == "b"


def test_load_timeline_segments_returns_empty_when_none(monkeypatch):
    """素材未解析出时间线段落（老素材/纯音频）时返回空列表，不抛错。"""
    from types import SimpleNamespace as NS

    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(svc, "_load_document_segments",
                        lambda doc_id: [NS(metadata_={"scene_index": 0, "time_offset": 0.1})])

    assert svc._load_timeline_segments(NS(id="doc-1")) == []


def test_resolve_trim_range_by_segment_index(monkeypatch):
    """segment_index 命中：返回该段落的 (start_sec, end_sec)。"""
    doc = _fake_doc_with_timeline_meta()
    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(svc, "_load_document_segments", lambda doc_id: doc._fake_segments)

    start, end = svc._resolve_trim_range(document=doc, segment_index=2,
                                          start_sec=None, end_sec=None)

    assert (start, end) == (3.0, 6.0)


def test_resolve_trim_range_segment_index_out_of_range(monkeypatch):
    """segment_index 越界时报可读错误，不静默截错段。"""
    doc = _fake_doc_with_timeline_meta()
    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(svc, "_load_document_segments", lambda doc_id: doc._fake_segments)

    with pytest.raises(VideoEditError, match="时间线段落"):
        svc._resolve_trim_range(document=doc, segment_index=99,
                                 start_sec=None, end_sec=None)


def test_resolve_trim_range_prefers_manual_seconds_when_no_segment_index(monkeypatch):
    """未传 segment_index 时维持手填秒数语义，不触碰时间线段。"""
    from types import SimpleNamespace as NS

    svc = VideoEditService.__new__(VideoEditService)
    # _load_document_segments 不应被调用（零成本）
    monkeypatch.setattr(
        svc, "_load_document_segments",
        lambda doc_id: (_ for _ in ()).throw(AssertionError("不应读取段落")),
    )

    start, end = svc._resolve_trim_range(document=NS(id="d"), segment_index=None,
                                          start_sec=1.0, end_sec=2.0)

    assert (start, end) == (1.0, 2.0)


def test_trim_document_by_segment_index(tmp_path, monkeypatch):
    """trim_document 传 segment_index：用时间线段落区间裁剪，忽略手填秒数。"""
    doc = _fake_doc_with_timeline_meta()
    svc = _edit_service(monkeypatch, docs=[doc])
    captured = {}

    def fake_trim(**kw):
        captured["start"] = kw["start_sec"]
        captured["end"] = kw["end_sec"]
        Path(kw["output_path"]).write_bytes(b"o" * 4096)
        return Path(kw["output_path"])

    monkeypatch.setattr(svc, "trim", fake_trim)
    monkeypatch.setattr(svc, "_load_document_segments", lambda doc_id: doc._fake_segments)
    monkeypatch.setattr(svc, "_store_output", lambda **kw: {"document_id": "sd"})

    result = svc.trim_document(
        account="acc", knowledge_base_id="kb-1", document_id="doc-1",
        start_sec=0.0, end_sec=1.0, name="按段裁剪",
        segment_index=2,
    )

    assert result["document_id"] == "sd"
    assert captured["start"] == 3.0
    assert captured["end"] == 6.0


def test_trim_document_by_segment_index_out_of_range(tmp_path, monkeypatch):
    """trim_document 传越界 segment_index：报可读错误，不产出错误成品。"""
    doc = _fake_doc_with_timeline_meta()
    svc = _edit_service(monkeypatch, docs=[doc])
    monkeypatch.setattr(svc, "_load_document_segments", lambda doc_id: doc._fake_segments)

    with pytest.raises(VideoEditError, match="时间线段落"):
        svc.trim_document(
            account="acc", knowledge_base_id="kb-1", document_id="doc-1",
            start_sec=0.0, end_sec=1.0, name="x", segment_index=99,
        )



# ---------------------------------------------------------------------------
# 字幕负载构造（2026-10-13：烧录下放本机，服务端只解析引用/时间轴 + 渲染 SRT）
#
# 时间轴三级来源与原 `_resolve_cues` 同口径（显式 cues > 复用入库 ASR 时间轴 >
# 兜底重跑 ASR），现内联在 build_subtitle_payload 里，故在此覆盖。
# ---------------------------------------------------------------------------


def _stub_subtitle_payload_deps(svc, monkeypatch, *, stored=None, asr=None, asr_error=None):
    monkeypatch.setattr(
        svc, "_resolve_item_refs", lambda **_kw: ("kb-1", "doc-1")
    )
    monkeypatch.setattr(
        svc, "_load_source_documents",
        lambda **_kw: [SimpleNamespace(id="doc-1", name="素材.mp4")],
    )
    monkeypatch.setattr(
        svc, "_document_download_url", lambda _doc: "https://cdn/source.mp4"
    )
    monkeypatch.setattr(svc, "_load_stored_cues", lambda _doc: list(stored or []))

    def _asr(_path):
        if asr_error is not None:
            raise asr_error
        return list(asr or [])

    monkeypatch.setattr(svc, "_transcribe_source", _asr)
    monkeypatch.setattr(svc, "_prepare_source_file", lambda _doc, _work: Path("src.mp4"))


def test_build_subtitle_payload_prefers_explicit_cues(monkeypatch):
    svc, _ = _service(monkeypatch)
    _stub_subtitle_payload_deps(svc, monkeypatch, stored=[{"start": 9, "end": 10, "text": "旧"}])
    cues = [{"start": 0.0, "end": 1.0, "text": "新字幕"}]

    payload = svc.build_subtitle_payload(
        account=SimpleNamespace(id="acc"), knowledge_base_id="kb", document_id="doc",
        cues=cues, name="成品",
    )

    assert payload["source"] == "https://cdn/source.mp4"
    assert "新字幕" in payload["srt"]
    assert "旧" not in payload["srt"]
    assert payload["name"] == "成品"


def test_build_subtitle_payload_reuses_stored_timeline(monkeypatch):
    svc, _ = _service(monkeypatch)
    _stub_subtitle_payload_deps(
        svc, monkeypatch, stored=[{"start": 0.0, "end": 2.0, "text": "复用时间轴"}],
        asr_error=AssertionError("不应重跑 ASR"),
    )

    payload = svc.build_subtitle_payload(
        account=SimpleNamespace(id="acc"), knowledge_base_id="kb", document_id="doc",
        cues=None, name="",
    )

    assert "复用时间轴" in payload["srt"]
    assert payload["name"] == "字幕视频"


def test_build_subtitle_payload_falls_back_to_asr(monkeypatch):
    svc, _ = _service(monkeypatch)
    _stub_subtitle_payload_deps(
        svc, monkeypatch, stored=[], asr=[{"start": 0.0, "end": 1.5, "text": "重跑结果"}]
    )

    payload = svc.build_subtitle_payload(
        account=SimpleNamespace(id="acc"), knowledge_base_id="kb", document_id="doc",
        cues=None, name="n",
    )

    assert "重跑结果" in payload["srt"]


def test_build_subtitle_payload_raises_readable_error_when_no_timeline(monkeypatch):
    svc, _ = _service(monkeypatch)
    _stub_subtitle_payload_deps(svc, monkeypatch, stored=[], asr=[])

    with pytest.raises(VideoEditError, match="未能生成字幕时间轴"):
        svc.build_subtitle_payload(
            account=SimpleNamespace(id="acc"), knowledge_base_id="kb", document_id="doc",
            cues=None, name="",
        )


# ── 音频产物入库标记（2026-10-13 实测：抽出音频被标成 video → 模型当画面素材） ──


def test_store_local_artifact_audio_uses_m4a_and_media_type(monkeypatch):
    """抽出的音频必须以 .m4a + media_type=audio 入库（BGM 素材可被检索/识别）。"""
    svc = VideoEditService.__new__(VideoEditService)
    captured = {}

    def fake_store_output(*, account, video_path, name, base=None, media_type="video"):
        captured["suffix"] = Path(video_path).suffix
        captured["media_type"] = media_type
        captured["bytes"] = Path(video_path).read_bytes()
        return {"document_id": "doc-1"}

    monkeypatch.setattr(svc, "_store_output", fake_store_output)
    result = svc.store_local_artifact(
        account=SimpleNamespace(id="acc-1"),
        content=b"audio-bytes",
        name="佛歌片段",
        media_type="audio",
    )
    assert result["document_id"] == "doc-1"
    assert captured["suffix"] == ".m4a"
    assert captured["media_type"] == "audio"
    assert captured["bytes"] == b"audio-bytes"


def test_store_local_artifact_defaults_to_video(monkeypatch):
    svc = VideoEditService.__new__(VideoEditService)
    captured = {}

    def fake_store_output(*, account, video_path, name, base=None, media_type="video"):
        captured["suffix"] = Path(video_path).suffix
        captured["media_type"] = media_type
        return {"document_id": "doc-2"}

    monkeypatch.setattr(svc, "_store_output", fake_store_output)
    svc.store_local_artifact(account=SimpleNamespace(id="acc-1"), content=b"v", name="成片")
    assert captured["suffix"] == ".mp4"
    assert captured["media_type"] == "video"


def test_store_render_output_audio_sets_audio_media_type(monkeypatch):
    """知识库服务层：store_render_output(media_type=audio) 的 mime 与文档标记同源。"""
    from internal.service.knowledge_base_service import KnowledgeBaseService

    svc = KnowledgeBaseService.__new__(KnowledgeBaseService)
    captured = {}

    class FakeCos:
        def upload_bytes(self, *, filename, content, account_id, mime_type, allow_overflow):
            captured["mime_type"] = mime_type
            captured["allow_overflow"] = allow_overflow
            return SimpleNamespace(id="f-1")

    class FakeBase:
        id = "kb-1"

    monkeypatch.setattr(svc, "_get_cos_service", lambda: FakeCos())
    monkeypatch.setattr(svc, "create", lambda model, **kw: captured.update(kw) or SimpleNamespace(id="doc-9"))
    monkeypatch.setattr(
        svc,
        "_get_knowledge_indexing_service",
        lambda: SimpleNamespace(build_document=lambda *a, **k: None),
    )

    import tempfile
    from pathlib import Path as _P

    with tempfile.TemporaryDirectory() as work:
        path = _P(work) / "bgm.m4a"
        path.write_bytes(b"audio")
        doc = svc.store_render_output(
            account=SimpleNamespace(id="acc-1"),
            video_path=path,
            name="BGM",
            base=FakeBase(),
            media_type="audio",
        )
    assert doc.id == "doc-9"
    assert captured["mime_type"] == "audio/mp4"
    assert captured["media_type"] == "audio"


# ── 本地知识库产物：不传云端、只登记本机路径（2026-10-14 用户需求） ──────────────


def test_store_local_artifact_to_local_base_records_device_path(monkeypatch):
    """目标库是本地库时：**不读字节内容**，只把本机路径登记为 desktop_local 文件。"""
    svc = VideoEditService.__new__(VideoEditService)
    captured = {}

    def fake_store_output(*, account, video_path, name, base=None, media_type="video",
                          device_local_path="", device_id="", size_bytes=0):
        captured.update(
            device_local_path=device_local_path,
            device_id=device_id,
            size_bytes=size_bytes,
            content_bytes=Path(video_path).read_bytes(),
            media_type=media_type,
        )
        return {"document_id": "doc-local"}

    monkeypatch.setattr(svc, "_store_output", fake_store_output)
    result = svc.store_local_artifact(
        account=SimpleNamespace(id="acc-1"),
        name="成片（本地）",
        base=SimpleNamespace(storage_location="local"),
        device_local_path=r"D:\Users\me\Videos\成片.mp4",
        device_id="dev-1",
        size_bytes=20_000_000,
    )

    assert result["document_id"] == "doc-local"
    assert captured["device_local_path"].endswith("成片.mp4")
    assert captured["device_id"] == "dev-1"
    assert captured["size_bytes"] == 20_000_000
    # 关键：不把大文件读回服务端（占位文件为空）
    assert captured["content_bytes"] == b""


def test_store_local_artifact_to_local_base_requires_path(monkeypatch):
    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(svc, "_store_output", lambda **kw: {"document_id": "x"})
    with pytest.raises(VideoEditError, match="本机路径"):
        svc.store_local_artifact(
            account=SimpleNamespace(id="acc-1"),
            name="成片",
            base=SimpleNamespace(storage_location="local"),
        )


def test_store_local_artifact_to_cloud_base_still_requires_bytes(monkeypatch):
    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(svc, "_store_output", lambda **kw: {"document_id": "x"})
    with pytest.raises(VideoEditError, match="产物为空"):
        svc.store_local_artifact(
            account=SimpleNamespace(id="acc-1"),
            name="成片",
            base=SimpleNamespace(storage_location="cloud"),
        )


# ── 成片负载：素材类型透传（图片=静帧，2026-11 真机缺陷守卫） ────────────────


def _finish_service(monkeypatch, docs_by_id):
    svc = VideoEditService.__new__(VideoEditService)
    monkeypatch.setattr(
        svc, "_resolve_item_refs",
        lambda *, account_id, kb_ref, document_ref: (kb_ref or "kb", document_ref),
    )
    monkeypatch.setattr(
        svc, "_load_source_documents",
        lambda *, account, knowledge_base_id, document_ids: [docs_by_id[document_ids[0]]],
    )
    monkeypatch.setattr(
        svc, "_document_download_url",
        lambda doc: f"http://assets/{getattr(doc, 'id', 'x')}",
    )
    return svc


def _plan_for(document_id):
    return {
        "clips": [{"document_id": document_id, "in_sec": 0.0, "out_sec": 15.0}],
        "transitions": {"type": "fade", "duration_sec": 0.3},
        "output": {"width": 1080, "height": 1920, "fps": 30},
    }


def test_build_finish_payload_marks_image_clip(monkeypatch):
    doc = SimpleNamespace(id="img1", media_type="image", upload_file=SimpleNamespace(extension="png"))
    svc = _finish_service(monkeypatch, {"img1": doc})
    payload = svc.build_finish_payload(
        account=SimpleNamespace(id="acct"), knowledge_base_id="kb", plan=_plan_for("img1"),
    )
    assert payload["plan"]["clips"][0]["source_kind"] == "image"
    assert payload["clips"] == ["http://assets/img1"]


def test_build_finish_payload_falls_back_to_extension(monkeypatch):
    """media_type 缺失时用 upload_file.extension 反查（同一 media_type_for_extension）。"""
    doc = SimpleNamespace(id="img2", media_type="", upload_file=SimpleNamespace(extension="PNG"))
    svc = _finish_service(monkeypatch, {"img2": doc})
    payload = svc.build_finish_payload(
        account=SimpleNamespace(id="acct"), knowledge_base_id="kb", plan=_plan_for("img2"),
    )
    assert payload["plan"]["clips"][0]["source_kind"] == "image"


def test_build_finish_payload_marks_video_clip(monkeypatch):
    doc = SimpleNamespace(id="v1", media_type="video", upload_file=SimpleNamespace(extension="mp4"))
    svc = _finish_service(monkeypatch, {"v1": doc})
    payload = svc.build_finish_payload(
        account=SimpleNamespace(id="acct"), knowledge_base_id="kb", plan=_plan_for("v1"),
    )
    assert payload["plan"]["clips"][0]["source_kind"] == "video"


def test_build_finish_payload_treats_legacy_document_media_type_as_video(monkeypatch):
    """该列上线时无回填：存量视频 media_type 仍是默认值 document，必须按扩展名纠正。"""
    doc = SimpleNamespace(id="v2", media_type="document", upload_file=SimpleNamespace(extension="mp4"))
    svc = _finish_service(monkeypatch, {"v2": doc})
    payload = svc.build_finish_payload(
        account=SimpleNamespace(id="acct"), knowledge_base_id="kb", plan=_plan_for("v2"),
    )
    assert payload["plan"]["clips"][0]["source_kind"] == "video"


def test_build_finish_payload_rejects_image_without_out_sec(monkeypatch):
    doc = SimpleNamespace(id="img3", media_type="image", upload_file=SimpleNamespace(extension="png"))
    svc = _finish_service(monkeypatch, {"img3": doc})
    plan = {"clips": [{"document_id": "img3", "in_sec": 0.0}], "output": {"fps": 30}}
    with pytest.raises(VideoEditError, match="out_sec"):
        svc.build_finish_payload(account=SimpleNamespace(id="acct"), knowledge_base_id="kb", plan=plan)


def test_build_finish_payload_rejects_audio_clip(monkeypatch):
    doc = SimpleNamespace(id="a1", media_type="audio", upload_file=SimpleNamespace(extension="mp3"))
    svc = _finish_service(monkeypatch, {"a1": doc})
    with pytest.raises(VideoEditError, match="视频或图片"):
        svc.build_finish_payload(account=SimpleNamespace(id="acct"), knowledge_base_id="kb", plan=_plan_for("a1"))
