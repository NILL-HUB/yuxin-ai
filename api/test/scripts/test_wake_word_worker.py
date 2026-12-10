"""唤醒/声纹 worker 的纯函数测试（不依赖麦克风与模型文件）。

覆盖：
- 默认唤醒词与引擎（产品口径：小钰小钰 / sherpa_kws）
- 就绪探测在模型/依赖缺失时给出可读原因（不静默）
- 声纹余弦相似度与 WAV 格式校验
"""
from __future__ import annotations

import argparse
import io
import wave

import numpy as np
import pytest

from scripts import wake_word_worker as worker


def _args(**overrides):
    base = dict(
        keyword="",
        endpoint="",
        token="",
        engine="",
        kws_dir="",
        kws_keywords_file="",
        vosk_model="",
        voiceprint_model="",
        voiceprint_cache="",
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def test_default_config_is_chinese_sherpa_kws(monkeypatch):
    monkeypatch.delenv("WAKE_WORD_ENGINE", raising=False)
    monkeypatch.delenv("WAKE_WORD_KEYWORD", raising=False)
    cfg = worker._resolve_config(_args())
    assert cfg["keyword"] == "小钰小钰"
    assert cfg["engine"] == "sherpa_kws"
    # 未显式给关键词文件时默认跟随 KWS 目录
    cfg_with_dir = worker._resolve_config(_args(kws_dir="/tmp/kws"))
    assert cfg_with_dir["kws_keywords_file"] == "/tmp/kws/keywords.txt"


def test_probe_reports_missing_kws_files(tmp_path):
    cfg = worker._resolve_config(
        _args(kws_dir=str(tmp_path), voiceprint_model=str(tmp_path / "missing.onnx"))
    )
    status = worker.probe(cfg)
    # 容器/CI 可能没有 sounddevice/sherpa；两种失败都必须有可读原因
    if not status["ready"]:
        assert status["reason"]
    assert status["voiceprint_ready"] is False
    assert "声纹模型缺失" in status["voiceprint_reason"]


def test_cosine_similarity_bounds():
    assert worker._cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert worker._cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert worker._cosine([0.0, 0.0], [1.0, 0.0]) == 0.0


def _wav_bytes(framerate: int = 16000, channels: int = 1, sampwidth: int = 2) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        samples = (np.zeros(16000, dtype=np.int16)).tobytes()
        wf.writeframes(samples)
    return buffer.getvalue()


def test_decode_wav_accepts_16k_mono_16bit():
    pcm = worker._decode_wav(_wav_bytes())
    assert len(pcm) == 16000


def test_decode_wav_rejects_wrong_format():
    with pytest.raises(ValueError) as exc:
        worker._decode_wav(_wav_bytes(framerate=44100))
    assert "16kHz" in str(exc.value)

def test_voiceprint_engine_is_lazy(tmp_path):
    """构造声纹引擎不得加载 onnxruntime/模型（默认用户省 ~185MB）。

    容器里没有 sherpa-onnx：若构造时 import，本用例会直接失败。
    """
    engine = worker.VoiceprintEngine(str(tmp_path / "missing.onnx"), "", 0.62)
    assert engine.cached is False
    assert engine._extractor is None
