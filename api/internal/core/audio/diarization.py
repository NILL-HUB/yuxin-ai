"""轻量说话人分离（本地声学特征聚类，无外部模型依赖）。

背景：服务端 ASR（OpenAI 兼容 `/audio/transcriptions`）只返回 start/end/text，
不提供说话人；模型池也没有 diarization 模型类型。本模块用 ffmpeg 抽 16k 单声道音频
（复用 vision_invoke.extract_video_audio），对每条 ASR cue 计算梅尔频带对数能量特征，
再用余弦相似度的在线聚类把 cue 归入说话人，写入 `speaker_index`（1 起）与
`speaker`（speaker_1 ...）。

定位与边界：
- 是确定性的信号级分离，不是云端 diarization 模型；对清晰双人/多人对话、
  音色差异明显时有效，对重叠说话、强背景噪声、同性别近音色可能分错；
- 任何失败（ffmpeg/numpy 缺失、音频为空、异常）均 fail-open：原样返回 cues，
  不阻断音频/视频解析；
- 若 ASR 供应商未来返回了 speaker 字段（`AudioService._normalize_segments` 会保留），
  已有 speaker 的 cue 不再被本地聚类覆盖。
"""
from __future__ import annotations

import logging
import math
import os
import tempfile
import wave

import numpy as np

logger = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 16000
_FRAME_LEN = 400  # 25ms @16k
_HOP_LEN = 160  # 10ms
_ANALYSIS_MIN_HZ = 80.0
_ANALYSIS_MAX_HZ = 4000.0
_BAND_COUNT = 24
_DEFAULT_SIMILARITY_THRESHOLD = 0.84
_DEFAULT_MAX_SPEAKERS = 8


def _load_wav_samples(path: str) -> tuple[np.ndarray, int]:
    with wave.open(path, "rb") as wav:
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    if width != 2:
        raise ValueError(f"不支持的 WAV 采样宽度: {width}")
    data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def _band_edges(frame_count: int, sample_rate: int) -> list[tuple[int, int]]:
    nyquist = sample_rate / 2.0
    max_bin = max(2, frame_count)
    edges: list[tuple[int, int]] = []
    for index in range(_BAND_COUNT):
        low_ratio = index / _BAND_COUNT
        high_ratio = (index + 1) / _BAND_COUNT
        low_hz = _ANALYSIS_MIN_HZ * (
            (_ANALYSIS_MAX_HZ / _ANALYSIS_MIN_HZ) ** low_ratio
        )
        high_hz = _ANALYSIS_MIN_HZ * (
            (_ANALYSIS_MAX_HZ / _ANALYSIS_MIN_HZ) ** high_ratio
        )
        low_bin = int(max(0, min(max_bin, round(low_hz / nyquist * frame_count))))
        high_bin = int(max(0, min(max_bin, round(high_hz / nyquist * frame_count))))
        if high_bin <= low_bin:
            high_bin = min(max_bin, low_bin + 1)
        edges.append((low_bin, high_bin))
    return edges


def _segment_embedding(
    samples: np.ndarray, sample_rate: int, start_sec: float, end_sec: float
) -> np.ndarray | None:
    """计算某时间段的声学特征向量（梅尔近似频带对数能量 + 谱质心）。"""
    start = max(0, int(float(start_sec) * sample_rate))
    end = min(len(samples), int(float(end_sec) * sample_rate))
    segment = samples[start:end]
    if len(segment) < int(sample_rate * 0.08):
        return None
    if len(segment) < _FRAME_LEN:
        segment = np.pad(segment, (0, _FRAME_LEN - len(segment)))
    frame_count = 1 + (len(segment) - _FRAME_LEN) // _HOP_LEN
    frame_count = min(frame_count, 400)  # 最多取前 4s 的帧，控制 CPU
    window = np.hanning(_FRAME_LEN).astype(np.float32)
    bins = _FRAME_LEN // 2 + 1
    edges = _band_edges(bins, sample_rate)
    bands_sum = np.zeros(_BAND_COUNT, dtype=np.float64)
    centroid_sum = 0.0
    for idx in range(frame_count):
        offset = idx * _HOP_LEN
        frame = segment[offset : offset + _FRAME_LEN] * window
        spectrum = np.abs(np.fft.rfft(frame)).astype(np.float64)
        total = float(np.sum(spectrum)) + 1e-9
        freqs = np.linspace(0.0, sample_rate / 2.0, bins)
        centroid_sum += float(np.sum(spectrum * freqs)) / total
        for band_index, (low, high) in enumerate(edges):
            bands_sum[band_index] += float(np.sum(spectrum[low:high]))
    bands = np.log1p(bands_sum / max(frame_count, 1))
    centroid = centroid_sum / max(frame_count, 1)
    feature = np.concatenate(
        [bands, np.array([math.log1p(centroid / 100.0), 1.0], dtype=np.float64)]
    )
    norm = float(np.linalg.norm(feature))
    if norm <= 1e-8:
        return None
    return (feature / norm).astype(np.float64)


def _cluster_embeddings(
    embeddings: list[np.ndarray | None],
    *,
    threshold: float = _DEFAULT_SIMILARITY_THRESHOLD,
    max_speakers: int = _DEFAULT_MAX_SPEAKERS,
) -> list[int]:
    """按余弦相似度在线聚类，返回每条 cue 的 1-based 说话人序号。"""
    centroids: list[np.ndarray] = []
    counts: list[int] = []
    assignments: list[int] = []
    last_index = 0
    for embedding in embeddings:
        if embedding is None:
            assignments.append(last_index or 1)
            continue
        if not centroids:
            centroids.append(embedding.copy())
            counts.append(1)
            last_index = 1
            assignments.append(1)
            continue
        similarities = [float(np.dot(embedding, centroid)) for centroid in centroids]
        best_index = int(np.argmax(similarities))
        if similarities[best_index] >= threshold or len(centroids) >= max_speakers:
            assignments.append(best_index + 1)
            last_index = best_index + 1
            updated = centroids[best_index] * counts[best_index] + embedding
            norm = float(np.linalg.norm(updated))
            centroids[best_index] = updated / norm if norm > 1e-8 else updated
            counts[best_index] += 1
        else:
            centroids.append(embedding.copy())
            counts.append(1)
            last_index = len(centroids)
            assignments.append(last_index)
    return assignments


def diarize_cues_with_samples(
    cues: list[dict],
    samples: np.ndarray,
    sample_rate: int = TARGET_SAMPLE_RATE,
    *,
    threshold: float = _DEFAULT_SIMILARITY_THRESHOLD,
    max_speakers: int = _DEFAULT_MAX_SPEAKERS,
) -> list[dict]:
    """对已有 ASR cues 按音频样本聚类说话人，返回补齐 speaker 字段的新 cues。"""
    result: list[dict] = [dict(cue) for cue in (cues or []) if isinstance(cue, dict)]
    if not result:
        return result
    if any(str(cue.get("speaker") or "").strip() for cue in result):
        return result
    embeddings: list[np.ndarray | None] = []
    for cue in result:
        try:
            start = float(cue.get("start") or 0.0)
            end = float(cue.get("end") or start)
        except (TypeError, ValueError):
            embeddings.append(None)
            continue
        embeddings.append(
            _segment_embedding(np.asarray(samples), sample_rate, start, max(end, start))
        )
    if not any(item is not None for item in embeddings):
        return result
    assignments = _cluster_embeddings(
        embeddings, threshold=threshold, max_speakers=max_speakers
    )
    for cue, speaker_index in zip(result, assignments):
        cue["speaker_index"] = int(speaker_index)
        cue["speaker"] = f"speaker_{speaker_index}"
    return result


def assign_speakers_to_cues(
    source_path: str,
    cues: list[dict],
    *,
    threshold: float = _DEFAULT_SIMILARITY_THRESHOLD,
    max_speakers: int = _DEFAULT_MAX_SPEAKERS,
) -> list[dict]:
    """从音频/视频文件抽 16k 单声道 WAV 后做说话人聚类；失败原样返回 cues。"""
    if not cues:
        return list(cues or [])
    if any(str(cue.get("speaker") or "").strip() for cue in (cues or []) if isinstance(cue, dict)):
        return [dict(cue) for cue in cues]
    try:
        from internal.core.vision.vision_invoke import extract_video_audio

        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = os.path.join(temp_dir, "diarization.wav")
            extract_video_audio(source_path, wav_path)
            samples, rate = _load_wav_samples(wav_path)
        return diarize_cues_with_samples(
            cues,
            samples,
            rate,
            threshold=threshold,
            max_speakers=max_speakers,
        )
    except Exception:
        logger.warning("本地说话人分离失败，保留纯文本 cues path=%s", source_path, exc_info=True)
        return [dict(cue) for cue in cues if isinstance(cue, dict)]


def count_speakers(cues: list[dict]) -> int:
    indices = {
        int(cue.get("speaker_index"))
        for cue in (cues or [])
        if isinstance(cue, dict) and cue.get("speaker_index") is not None
    }
    return len(indices)
