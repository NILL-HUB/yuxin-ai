"""本地说话人分离：特征聚类纯函数 + cues 契约测试。"""

import numpy as np

from internal.core.audio import diarization


def _tone(freq: float, seconds: float, sample_rate: int = 16000) -> np.ndarray:
    t = np.arange(int(seconds * sample_rate), dtype=np.float32) / sample_rate
    return 0.3 * np.sin(2 * np.pi * freq * t).astype(np.float32)


def test_diarize_two_distinct_tones_into_different_speakers():
    sr = 16000
    samples = np.concatenate([_tone(220, 2.0, sr), _tone(880, 2.0, sr)])
    cues = [
        {"start": 0.2, "end": 1.8, "text": "第一段"},
        {"start": 2.2, "end": 3.8, "text": "第二段"},
    ]

    result = diarization.diarize_cues_with_samples(cues, samples, sr)

    assert result[0]["speaker_index"] == 1
    assert result[1]["speaker_index"] != result[0]["speaker_index"]
    assert result[0]["speaker"] == "speaker_1"
    assert diarization.count_speakers(result) == 2


def test_diarize_same_tone_stays_same_speaker():
    sr = 16000
    samples = np.concatenate([_tone(440, 2.0, sr), _tone(440, 2.0, sr)])
    cues = [
        {"start": 0.2, "end": 1.8, "text": "一"},
        {"start": 2.2, "end": 3.8, "text": "二"},
    ]
    result = diarization.diarize_cues_with_samples(cues, samples, sr)
    assert result[0]["speaker_index"] == result[1]["speaker_index"] == 1


def test_diarize_keeps_provider_speaker_and_handles_empty():
    cues = [{"start": 0, "end": 1, "text": "hi", "speaker": "SPK_A"}]
    samples = _tone(220, 1.0)
    assert diarization.diarize_cues_with_samples(cues, samples, 16000) == cues
    assert diarization.diarize_cues_with_samples([], samples, 16000) == []
    assert diarization.count_speakers(cues) == 0


def test_assign_speakers_fail_open_on_unreadable_source(monkeypatch):
    import internal.core.vision.vision_invoke as vision_invoke

    def _boom(*_a, **_kw):
        raise RuntimeError("ffmpeg failed")

    monkeypatch.setattr(vision_invoke, "extract_video_audio", _boom)
    cues = [{"start": 0, "end": 1, "text": "hi"}]
    assert diarization.assign_speakers_to_cues("/no/such/file.mp4", cues) == cues
