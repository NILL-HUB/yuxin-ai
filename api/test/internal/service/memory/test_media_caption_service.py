"""多模态记忆：图片 caption 的限制、降级与正文拼装。"""

import pytest

from internal.service.memory import media_caption_service as mod


@pytest.fixture()
def _mock_vision(monkeypatch):
    calls: list[tuple[str, str]] = []

    def _fake_resolve(url: str) -> str:
        return f"data:{url}"

    def _fake_invoke(uri: str, prompt: str) -> str:
        calls.append((uri, prompt))
        if "bad" in uri:
            raise RuntimeError("vision down")
        return "一张北欧风装修效果图，白墙木地板"

    import importlib

    va = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.vision_tools.vision_analyze"
    )
    import internal.core.vision.vision_invoke as vi

    monkeypatch.setattr(va, "_resolve_image_data_uri", _fake_resolve)
    monkeypatch.setattr(vi, "invoke_vision_model", _fake_invoke)
    return calls


def test_captions_limit_failure_and_order(_mock_vision):
    captions = mod.MediaCaptionService().captions(
        ["a.png", "bad.png", "c.png", "d.png"]
    )

    assert captions == [
        "一张北欧风装修效果图，白墙木地板",
        "一张北欧风装修效果图，白墙木地板",
    ]
    # 最多 3 张进入视觉模型；下载/模型失败只跳过该图
    assert [uri for uri, _ in _mock_vision] == [
        "data:a.png",
        "data:bad.png",
        "data:c.png",
    ]
    # 图片要求「完整详细描绘」，不是 1-2 句摘要
    assert "完整详细" in _mock_vision[0][1]


def test_captions_empty_input():
    assert mod.MediaCaptionService().captions(None) == []
    assert mod.MediaCaptionService().captions([]) == []


def test_build_content_with_and_without_captions():
    service = mod.MediaCaptionService()

    with_caption = service.build_content("看这张图", "好看", ["北欧风"], 1)
    assert "看这张图" in with_caption
    assert "[图片] 北欧风" in with_caption

    degraded = service.build_content("看这张图", "好看", [], 2)
    assert "用户发送了 2 张图片" in degraded

    plain = service.build_content("你好", "在", [], 0)
    assert plain == "User: 你好\nAssistant: 在"


@pytest.fixture()
def _mock_asr(monkeypatch):
    calls: list[str] = []

    def _fake_download(url: str):
        if "bad" in url:
            raise ValueError("下载失败")
        ext = url.rsplit(".", 1)[-1].lower()
        mime = {"wav": "audio/wav", "m4a": "audio/mp4"}.get(ext, "audio/mpeg")
        return b"audio-bytes", mime

    class _FakeAudioService:
        def audio_to_text(self, audio, **_kwargs):
            calls.append(audio.filename)
            return "  明天下午三点开会，记得带合同  "

    import app.http.module as http_module

    monkeypatch.setattr(mod.MediaCaptionService, "_download_audio", staticmethod(_fake_download))
    # transcribe 走 injector.get(AudioService)（AudioService 构造需要 db/app_service）
    monkeypatch.setattr(http_module.injector, "get", lambda _cls: _FakeAudioService())
    return calls


def test_transcribe_success_limit_and_failure(_mock_asr):
    transcripts = mod.MediaCaptionService().transcribe(
        ["a.mp3", "bad.mp3", "c.wav", "d.m4a"]
    )

    # 最多处理 3 条，失败只跳过该条；结果做空白归一
    assert transcripts == [
        "明天下午三点开会，记得带合同",
        "明天下午三点开会，记得带合同",
    ]
    assert _mock_asr == ["voice.mp3", "voice.wav"]


def test_transcribe_empty_input():
    assert mod.MediaCaptionService().transcribe(None) == []
    assert mod.MediaCaptionService().transcribe([]) == []


def test_build_content_includes_transcripts():
    service = mod.MediaCaptionService()

    content = service.build_content(
        "听一下这段录音", "收到", [], 0, ["明天下午三点开会"]
    )

    assert "[语音] 明天下午三点开会" in content
    assert content.startswith("User: 听一下这段录音\n")

    combined = service.build_content(
        "看图并听录音", "好", ["北欧风"], 1, ["明天开会"]
    )
    assert "[图片] 北欧风" in combined
    assert "[语音] 明天开会" in combined


def test_build_content_includes_video_descriptions():
    service = mod.MediaCaptionService()

    content = service.build_content(
        "看这段视频", "好", [], 0, None, ["语音：欢迎使用阿里云；画面：海边沙滩"]
    )

    assert "[视频] 语音：欢迎使用阿里云；画面：海边沙滩" in content


def test_describe_videos_limit_and_failure(monkeypatch):
    service = mod.MediaCaptionService()

    def _fake_describe(url: str) -> str:
        if "bad" in url:
            raise RuntimeError("frame extract failed")
        return "语音：明天开会；画面：一间会议室"

    monkeypatch.setattr(service, "_describe_one_video", _fake_describe)

    # 最多处理 2 段：a 成功、bad 失败被跳过（c 超出上限）
    assert service.describe_videos(["a.mp4", "bad.mp4", "c.mp4"]) == [
        "语音：明天开会；画面：一间会议室",
    ]
    assert service.describe_videos(None) == []
    assert service.describe_videos([]) == []


def test_transcribe_with_segments_and_duration(monkeypatch):
    service = mod.MediaCaptionService()
    monkeypatch.setattr(
        service, "_download_audio", lambda url: (b"bytes", "audio/wav")
    )

    class _FakeAudio:
        def audio_to_text_with_segments(self, _audio):
            return (
                "明天下午三点开会，记得带合同",
                [
                    {"start": 0.0, "end": 3.5, "text": "明天下午三点开会"},
                    {"start": 3.5, "end": 6.0, "text": "记得带合同"},
                ],
            )

    import app.http.module as http_module

    monkeypatch.setattr(http_module.injector, "get", lambda _cls: _FakeAudio())

    items = service.transcribe_with_segments(["a.wav"])
    assert items[0]["transcript"] == "明天下午三点开会，记得带合同"
    assert items[0]["segments"][1] == {
        "start": 3.5,
        "end": 6.0,
        "transcript": "记得带合同",
    }
    assert items[0]["duration"] == 6.0


def test_build_timeline_merges_frames_and_transcript():
    timeline = mod.MediaCaptionService._build_timeline(
        25.0,
        [{"start": 2.0, "caption": "一名女子走进房间"}, {"start": 12.0, "caption": "桌上有文件"}],
        [
            {"start": 1.0, "end": 5.0, "transcript": "大家好"},
            {"start": 11.0, "end": 14.0, "transcript": "我们开始吧"},
        ],
        window=10.0,
    )

    # 25s → 3 个 10s 窗，但第 3 窗（20–25s）无帧无语音：不生成空段
    assert len(timeline) == 2
    assert timeline[0]["start"] == 0.0 and timeline[0]["end"] == 10.0
    assert "一名女子走进房间" in timeline[0]["caption"]
    assert "大家好" in timeline[0]["transcript"]
    assert timeline[1]["start"] == 10.0 and timeline[1]["end"] == 20.0
    assert "桌上有文件" in timeline[1]["caption"]
    assert "我们开始吧" in timeline[1]["transcript"]
