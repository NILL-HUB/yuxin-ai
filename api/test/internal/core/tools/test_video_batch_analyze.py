"""video_batch_analyze 批量视频分析工具单测。

覆盖：并行聚合、稳定顺序、单项失败隔离、参数上限、分析文本截断。
不触真实下载/视觉模型（mock VideoAnalyzeTool._run）。
"""

import json
from unittest.mock import patch

from internal.core.tools.builtin_tools.providers.vision_tools.video_analyze import (
    VideoAnalyzeTool,
)
from internal.core.tools.builtin_tools.providers.vision_tools.video_batch_analyze import (
    VideoBatchAnalyzeTool,
)


def _ok_payload(doc_id: str, analysis: str = "竖屏，粉衣女子抄经，字迹清晰") -> str:
    return json.dumps(
        {
            "ok": True,
            "frame_count": 4,
            "duration_sec": 6.5,
            "timeline": [0.0, 1.6, 3.2, 4.9],
            "analysis": f"{doc_id}:{analysis}",
        },
        ensure_ascii=False,
    )


def test_batch_analyze_aggregates_items_in_input_order():
    tool = VideoBatchAnalyzeTool()
    calls = []

    def fake_run(self, video_url, prompt="", frame_count=8, **kwargs):
        calls.append((video_url, frame_count))
        return _ok_payload(video_url)

    with patch.object(VideoAnalyzeTool, "_run", fake_run):
        raw = tool._run(document_ids=["doc-b", "doc-a"], frame_count=4)

    data = json.loads(raw)
    assert data["ok"] is True
    assert data["count"] == 2
    assert [item["document_id"] for item in data["items"]] == ["doc-b", "doc-a"]
    assert data["items"][0]["duration_sec"] == 6.5
    assert calls and all(frame == 4 for _, frame in calls)


def test_batch_analyze_isolates_single_failure():
    tool = VideoBatchAnalyzeTool()

    def fake_run(self, video_url, prompt="", frame_count=8, **kwargs):
        if video_url == "bad":
            return json.dumps({"ok": False, "error": "视频超过大小限制（50MB）"}, ensure_ascii=False)
        return _ok_payload(video_url)

    with patch.object(VideoAnalyzeTool, "_run", fake_run):
        raw = tool._run(document_ids=["good", "bad"])

    data = json.loads(raw)
    assert data["ok"] is True
    assert data["count"] == 1
    assert data["failed_count"] == 1
    assert data["failed"][0]["document_id"] == "bad"
    assert "50MB" in data["failed"][0]["error"]


def test_batch_analyze_rejects_too_many_items():
    tool = VideoBatchAnalyzeTool()
    with patch.object(VideoAnalyzeTool, "_run", lambda *a, **k: _ok_payload("x")):
        raw = tool._run(document_ids=[f"doc-{i}" for i in range(13)])

    data = json.loads(raw)
    assert data["ok"] is False
    assert "最多" in data["error"]


def test_batch_analyze_rejects_empty_ids():
    tool = VideoBatchAnalyzeTool()
    raw = tool._run(document_ids=[])
    data = json.loads(raw)
    assert data["ok"] is False
    assert "不能为空" in data["error"]


def test_batch_analyze_truncates_long_analysis():
    tool = VideoBatchAnalyzeTool()
    long_text = "画面" * 1200  # 2400 字

    with patch.object(
        VideoAnalyzeTool, "_run", lambda *a, **k: _ok_payload("doc-long", long_text)
    ):
        raw = tool._run(document_ids=["doc-long"])

    data = json.loads(raw)
    analysis = data["items"][0]["analysis"]
    assert analysis.endswith("（已截断）")
    assert len(analysis) <= 1010


def test_batch_analyze_dedupes_document_ids():
    tool = VideoBatchAnalyzeTool()
    with patch.object(VideoAnalyzeTool, "_run", lambda *a, **k: _ok_payload("doc-1")):
        raw = tool._run(document_ids=["doc-1", "doc-1", " doc-1 "])

    data = json.loads(raw)
    assert data["count"] == 1
