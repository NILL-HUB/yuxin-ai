"""桌面端唤醒词 + 声纹 worker。

## 能力

1. **唤醒词检测（sherpa-onnx KWS，默认）**：离线、低功耗，支持中文「小钰小钰」。
   `vosk` / `openwakeword` 保留为回退（全量 ASR / 英文预训练词）。
2. **声纹校验（sherpa-onnx speaker embedding）**：默认不启用；只有本机已缓存
   云端下发的声纹向量时才校验——唤醒片段在本机提取特征并比对，**音频不出设备**。
3. **本机 HTTP 接口**（供 Electron 主进程调用，token 鉴权）：
   - `POST /enroll`：WAV 字节 → 提取声纹向量（录入用，原始录音用完即弃）
   - `POST /cache`：写入/更新本机声纹缓存（向量由云端下发）
   - `DELETE /cache`：清除本机声纹缓存
   - `GET /status`：引擎/关键词/声纹缓存状态
   - `POST /verify`：WAV 字节 → 与缓存向量比对（设置页「试一下」用）

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `WAKE_WORD_ENGINE` | 引擎：`sherpa_kws`（默认）/ `vosk` / `openwakeword` |
| `WAKE_WORD_KEYWORD` | 唤醒词（默认「小钰小钰」，须在 keywords 文件内） |
| `WAKE_WORD_ENDPOINT` / `WAKE_WORD_TOKEN` | 命中后回调的本地 bridge 地址与 token |
| `WAKE_KWS_DIR` | KWS 模型目录（tokens/encoder/decoder/joiner） |
| `WAKE_KWS_KEYWORDS_FILE` | 关键词 token 文件（默认 `<WAKE_KWS_DIR>/keywords.txt`） |
| `WAKE_WORD_VOSK_MODEL` | vosk 回退引擎的中文模型目录 |
| `WAKE_VOICEPRINT_MODEL` | 声纹模型 onnx 路径 |
| `WAKE_VOICEPRINT_CACHE` | 本机声纹缓存文件路径（JSON） |
| `WAKE_VOICEPRINT_THRESHOLD` | 声纹通过阈值（默认 0.62，余弦相似度） |
| `WAKE_HTTP_PORT` / `WAKE_HTTP_TOKEN` | 本机 HTTP 接口端口与 token |
| `WAKE_WORD_PROBE` | 置 1 时输出 JSON 就绪状态后退出（设置页探测） |
| `WAKE_LISTEN` | 置 0 时只提供 HTTP 接口、不打开麦克风（仅录入声纹时使用） |
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import struct
import threading
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


logger = logging.getLogger("wake_word_worker")

#: 默认唤醒词：产品口径「小钰小钰」，与手机语音助手一致。
DEFAULT_KEYWORD = "小钰小钰"
DEFAULT_ENGINE = "sherpa_kws"
CHUNK_SECONDS = 0.5
SAMPLE_RATE = 16000
#: 同一唤醒词的冷却时间（秒）：连续命中时不重复触发（实时语音启动本身需要 1-2s）
COOLDOWN_SECONDS = 3.0
#: 唤醒命中时回看多少秒音频做声纹校验（覆盖唤醒词本身）
PREROLL_SECONDS = 2.5
#: 声纹默认通过阈值（campplus 余弦相似度；0.62 为常用保守值）
DEFAULT_VOICEPRINT_THRESHOLD = 0.62
#: 声纹模型标识（必须与后端 AccountVoiceprintService.SUPPORTED_MODELS 对齐）
VOICEPRINT_MODEL_NAME = "campplus_zh-cn_16k"
VOICEPRINT_DIMENSION = 192
#: 随包 KWS 模型文件名（int8，三件套）
_KWS_ENCODER = "encoder-epoch-99-avg-1-chunk-16-left-64.int8.onnx"
_KWS_DECODER = "decoder-epoch-99-avg-1-chunk-16-left-64.int8.onnx"
_KWS_JOINER = "joiner-epoch-99-avg-1-chunk-16-left-64.int8.onnx"


def _env(key: str, default: str = "") -> str:
    return str(os.environ.get(key, default) or "").strip()


def _resolve_config(args: argparse.Namespace) -> dict[str, Any]:
    """从命令行参数与环境变量解析唤醒词/声纹配置。"""
    keyword = str(args.keyword or _env("WAKE_WORD_KEYWORD", DEFAULT_KEYWORD)).strip()
    engine = str(args.engine or _env("WAKE_WORD_ENGINE", DEFAULT_ENGINE)).strip().lower()
    kws_dir = str(args.kws_dir or _env("WAKE_KWS_DIR", "")).strip()
    return {
        "keyword": keyword or DEFAULT_KEYWORD,
        "engine": engine or DEFAULT_ENGINE,
        "endpoint": str(args.endpoint or _env("WAKE_WORD_ENDPOINT", "")).strip(),
        "token": str(args.token or _env("WAKE_WORD_TOKEN", "")).strip(),
        "kws_dir": kws_dir,
        "kws_keywords_file": str(
            args.kws_keywords_file
            or _env(
                "WAKE_KWS_KEYWORDS_FILE",
                os.path.join(kws_dir, "keywords.txt") if kws_dir else "",
            )
        ).strip(),
        "vosk_model": str(args.vosk_model or _env("WAKE_WORD_VOSK_MODEL", "")).strip(),
        "voiceprint_model": str(
            args.voiceprint_model or _env("WAKE_VOICEPRINT_MODEL", "")
        ).strip(),
        "voiceprint_cache": str(
            args.voiceprint_cache or _env("WAKE_VOICEPRINT_CACHE", "")
        ).strip(),
        "voiceprint_threshold": float(
            _env("WAKE_VOICEPRINT_THRESHOLD", str(DEFAULT_VOICEPRINT_THRESHOLD))
        ),
        "http_port": int(_env("WAKE_HTTP_PORT", "0") or 0),
        "http_token": _env("WAKE_HTTP_TOKEN", ""),
    }


# ---------------------------------------------------------------------------
# 就绪探测
# ---------------------------------------------------------------------------
def probe(config: dict[str, Any]) -> dict[str, Any]:
    """返回唤醒与声纹的就绪状态（供设置页展示「未就绪」原因）。"""
    status: dict[str, Any] = {
        "engine": config.get("engine"),
        "keyword": config.get("keyword"),
        "ready": False,
        "reason": "",
        "voiceprint_ready": False,
        "voiceprint_reason": "",
    }
    # 1) 通用录音依赖
    try:
        import numpy  # noqa: F401
        import sounddevice  # noqa: F401
    except ImportError as exc:
        status["reason"] = f"缺少依赖: {exc.name}（pip install sounddevice numpy）"

    # 2) 唤醒引擎
    if not status["reason"]:
        engine = str(config.get("engine") or "")
        if engine == "sherpa_kws":
            try:
                import sherpa_onnx  # noqa: F401
            except ImportError:
                status["reason"] = "缺少 sherpa-onnx 依赖（pip install sherpa-onnx）"
            else:
                kws_dir = str(config.get("kws_dir") or "")
                required = ["tokens.txt", _KWS_ENCODER, _KWS_DECODER, _KWS_JOINER]
                missing = [
                    name for name in required if not os.path.exists(os.path.join(kws_dir, name))
                ]
                if missing:
                    status["reason"] = f"KWS 模型文件缺失：{', '.join(missing)}"
                elif not os.path.exists(str(config.get("kws_keywords_file") or "")):
                    status["reason"] = "KWS 关键词文件缺失"
                else:
                    status["ready"] = True
        elif engine == "vosk":
            try:
                import vosk  # noqa: F401
            except ImportError:
                status["reason"] = "缺少 vosk 依赖（pip install vosk）"
            else:
                model_dir = str(config.get("vosk_model") or "")
                if not model_dir or not os.path.isdir(model_dir):
                    status["reason"] = "未配置中文语音模型目录（WAKE_WORD_VOSK_MODEL）"
                else:
                    status["ready"] = True
        else:
            try:
                import openwakeword  # noqa: F401
            except ImportError:
                status["reason"] = "缺少 openwakeword 依赖"
            else:
                if any("\u4e00" <= ch <= "\u9fff" for ch in str(config.get("keyword") or "")):
                    status["reason"] = "openwakeword 不支持中文唤醒词，请改用 sherpa_kws"
                else:
                    status["ready"] = True

    # 3) 声纹
    model_path = str(config.get("voiceprint_model") or "")
    if model_path and os.path.exists(model_path):
        try:
            import sherpa_onnx  # noqa: F401

            status["voiceprint_ready"] = True
        except ImportError:
            status["voiceprint_reason"] = "缺少 sherpa-onnx 依赖"
    else:
        status["voiceprint_reason"] = "声纹模型缺失（WAKE_VOICEPRINT_MODEL）"
    return status


# ---------------------------------------------------------------------------
# 声纹提取 / 缓存
# ---------------------------------------------------------------------------
class VoiceprintEngine:
    """sherpa-onnx speaker embedding：提取与比对（不落原始音频）。

    **惰性加载（2026-12-10 实测优化）**：onnxruntime + 模型初始化约占 185MB 常驻，
    而多数用户默认不启用声纹。因此构造本对象只读缓存元数据（几十字节 JSON），
    真正的 extractor 在首次「录入/比对/试一下」时才创建；删除声纹时释放。
    实测：未录入声纹的唤醒常驻 71MB（原 eager 版 257MB）。
    """

    def __init__(self, model_path: str, cache_path: str, threshold: float) -> None:
        self.model_path = model_path
        self.cache_path = cache_path
        self.threshold = threshold
        self._extractor: Any = None
        self._cached: list[float] | None = None
        self._load_cache()

    def _ensure_extractor(self) -> Any:
        """首次使用时才加载 onnxruntime 与模型（约 185MB）。"""
        if self._extractor is not None:
            return self._extractor
        import sherpa_onnx

        logger.info("声纹模型开始加载（首次使用，约 185MB 常驻）")
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=self.model_path, num_threads=1
        )
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        return self._extractor

    # -- 缓存 --------------------------------------------------------------
    def _load_cache(self) -> None:
        if not self.cache_path or not os.path.exists(self.cache_path):
            return
        try:
            with open(self.cache_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if (
                data.get("model_name") == VOICEPRINT_MODEL_NAME
                and int(data.get("dimension") or 0) == VOICEPRINT_DIMENSION
                and isinstance(data.get("embedding"), list)
                and len(data["embedding"]) == VOICEPRINT_DIMENSION
            ):
                self._cached = [float(v) for v in data["embedding"]]
                logger.info("声纹缓存已加载（%d 维）", len(self._cached))
            else:
                logger.warning("声纹缓存模型/维度不匹配，忽略（请在设置里重新同步）")
        except Exception:
            logger.warning("声纹缓存读取失败，忽略", exc_info=True)

    @property
    def cached(self) -> bool:
        return bool(self._cached)

    def save_cache(self, embedding: list[float], model_name: str, dimension: int) -> None:
        if model_name != VOICEPRINT_MODEL_NAME or int(dimension) != VOICEPRINT_DIMENSION:
            raise ValueError("声纹向量模型/维度与本机模型不一致")
        if len(embedding) != VOICEPRINT_DIMENSION:
            raise ValueError("声纹向量维度不匹配")
        self._cached = [float(v) for v in embedding]
        if self.cache_path:
            os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
            tmp_path = f"{self.cache_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "model_name": model_name,
                        "dimension": int(dimension),
                        "embedding": self._cached,
                    },
                    fh,
                )
            os.replace(tmp_path, self.cache_path)
            try:
                os.chmod(self.cache_path, 0o600)
            except OSError:
                pass
        logger.info("声纹缓存已更新")

    def clear_cache(self) -> None:
        self._cached = None
        # 释放 onnxruntime/模型（删除声纹后不再需要常驻 ~185MB）
        self._extractor = None
        try:
            import gc

            gc.collect()
        except Exception:  # noqa: BLE001
            pass
        if self.cache_path and os.path.exists(self.cache_path):
            try:
                os.remove(self.cache_path)
            except OSError:
                logger.warning("声纹缓存删除失败", exc_info=True)

    # -- 提取 / 比对 --------------------------------------------------------
    def wav_to_embedding(self, wav_bytes: bytes) -> list[float]:
        samples = _decode_wav(wav_bytes)
        if len(samples) < SAMPLE_RATE // 2:
            raise ValueError("录音太短（至少 0.5 秒）")
        extractor = self._ensure_extractor()
        stream = extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        stream.input_finished()
        return [float(v) for v in extractor.compute(stream)]

    @staticmethod
    def embedding_to_base64(embedding: list[float]) -> str:
        import base64

        return base64.b64encode(struct.pack(f"<{len(embedding)}f", *embedding)).decode("ascii")

    def verify(self, pcm: Any) -> tuple[float, bool]:
        """与缓存向量比对；无缓存时返回 (1.0, True)（未启用声纹）。"""
        if not self._cached:
            return 1.0, True
        extractor = self._ensure_extractor()
        stream = extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, pcm)
        stream.input_finished()
        vec = extractor.compute(stream)
        score = _cosine(self._cached, [float(v) for v in vec])
        return score, score >= self.threshold


def _decode_wav(wav_bytes: bytes) -> Any:
    """WAV → float32 单声道 16k；格式不符抛可读错误。"""
    import numpy as np

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        if wf.getframerate() != SAMPLE_RATE or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise ValueError(
                f"音频格式需为 16kHz/单声道/16bit（实际 {wf.getframerate()}Hz/"
                f"{wf.getnchannels()}ch/{wf.getsampwidth() * 8}bit）"
            )
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _cosine(a: list[float], b: list[float]) -> float:
    import numpy as np

    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom <= 0:
        return 0.0
    return float(np.dot(va, vb) / denom)


# ---------------------------------------------------------------------------
# 唤醒事件
# ---------------------------------------------------------------------------
def _notify_wake(config: dict[str, Any], score: float | None = None) -> bool:
    """向本机 bridge 通知唤醒事件。"""
    endpoint = config.get("endpoint") or ""
    if not endpoint:
        logger.info("检测到唤醒词：%s（未配置 WAKE_WORD_ENDPOINT，仅记录日志）", config.get("keyword"))
        return True
    payload = {
        "event": "wake",
        "keyword": config.get("keyword"),
        "engine": config.get("engine"),
        "voiceprint_score": score,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if config.get("token"):
        headers["Authorization"] = f"Bearer {config['token']}"
    request = urllib.request.Request(endpoint, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10):
            return True
    except Exception as exc:
        logger.warning("唤醒事件通知失败: %s", exc)
        return False


# ---------------------------------------------------------------------------
# 麦克风监听
# ---------------------------------------------------------------------------
class _RingBuffer:
    """保存最近 N 秒音频（唤醒命中时用于声纹校验）。"""

    def __init__(self, seconds: float) -> None:
        import numpy as np

        self._np = np
        self._max = int(SAMPLE_RATE * seconds)
        self._data = np.zeros(0, dtype="float32")

    def append(self, chunk: Any) -> None:
        np = self._np
        self._data = np.concatenate([self._data, chunk])[-self._max :]

    def snapshot(self) -> Any:
        return self._data.copy()


def _listen_sherpa_kws(
    config: dict[str, Any], voiceprint: VoiceprintEngine | None, stop_event: threading.Event
) -> None:
    import time

    import numpy as np
    import sherpa_onnx
    import sounddevice as sd

    kws_dir = str(config.get("kws_dir") or "")
    spotter = sherpa_onnx.KeywordSpotter(
        tokens=os.path.join(kws_dir, "tokens.txt"),
        encoder=os.path.join(kws_dir, _KWS_ENCODER),
        decoder=os.path.join(kws_dir, _KWS_DECODER),
        joiner=os.path.join(kws_dir, _KWS_JOINER),
        keywords_file=str(config.get("kws_keywords_file")),
        num_threads=1,
        keywords_score=1.0,
        keywords_threshold=0.25,
        provider="cpu",
    )
    stream = spotter.create_stream()
    keyword = str(config.get("keyword") or DEFAULT_KEYWORD)
    ring = _RingBuffer(PREROLL_SECONDS)
    last_fired = 0.0
    logger.info("开始监听唤醒词（sherpa_kws）：%s", keyword)

    def callback(indata, frames, time_info, status):  # noqa: ARG001
        nonlocal last_fired
        chunk = np.frombuffer(indata.tobytes(), dtype=np.int16).astype(np.float32) / 32768.0
        ring.append(chunk)
        stream.accept_waveform(SAMPLE_RATE, chunk)
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            result = spotter.get_result(stream)
            if not result:
                continue
            # keywords 文件含多个候选词：只认用户当前选中的那个
            if str(result).strip() != keyword:
                continue
            now = time.time()
            if now - last_fired < COOLDOWN_SECONDS:
                continue
            last_fired = now
            score: float | None = None
            if voiceprint is not None and voiceprint.cached:
                try:
                    score, passed = voiceprint.verify(ring.snapshot())
                except Exception:
                    logger.warning("声纹校验失败（按未通过处理）", exc_info=True)
                    passed = False
                if not passed:
                    logger.info("唤醒词命中但声纹不匹配（score=%.3f），忽略", score or 0.0)
                    continue
                logger.info("唤醒词命中且声纹通过（score=%.3f）", score or 0.0)
            else:
                logger.info("唤醒词命中：%s（未启用声纹）", result)
            _notify_wake(config, score=score)

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=int(SAMPLE_RATE * CHUNK_SECONDS),
        callback=callback,
    ):
        while not stop_event.wait(0.5):
            pass


def _listen_vosk(
    config: dict[str, Any], voiceprint: VoiceprintEngine | None, stop_event: threading.Event
) -> None:
    """Vosk 全量 ASR 子串匹配（回退引擎，精度一般但可用）。"""
    import json as _json
    import time

    import numpy as np
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model, SetLogLevel

    SetLogLevel(-1)
    model = Model(str(config.get("vosk_model")))
    recognizer = KaldiRecognizer(model, SAMPLE_RATE)
    keyword = str(config.get("keyword") or DEFAULT_KEYWORD).replace(" ", "")
    ring = _RingBuffer(PREROLL_SECONDS)
    last_fired = 0.0
    logger.info("开始监听唤醒词（vosk）：%s", keyword)

    def callback(indata, frames, time_info, status):  # noqa: ARG001
        nonlocal last_fired
        raw = indata.tobytes()
        ring.append(np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0)
        text = ""
        if recognizer.AcceptWaveform(raw):
            text = str(_json.loads(recognizer.Result()).get("text") or "")
        else:
            text = str(_json.loads(recognizer.PartialResult()).get("partial") or "")
        normalized = str(text).replace(" ", "")
        if keyword and keyword in normalized and time.time() - last_fired >= COOLDOWN_SECONDS:
            last_fired = time.time()
            score: float | None = None
            if voiceprint is not None and voiceprint.cached:
                score, passed = voiceprint.verify(ring.snapshot())
                if not passed:
                    logger.info("唤醒词命中但声纹不匹配（score=%.3f），忽略", score)
                    return
            _notify_wake(config, score=score)

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=int(SAMPLE_RATE * CHUNK_SECONDS),
        callback=callback,
    ):
        while not stop_event.wait(0.5):
            pass


def _listen_openwakeword(
    config: dict[str, Any], voiceprint: VoiceprintEngine | None, stop_event: threading.Event
) -> None:
    import time

    import numpy as np
    import sounddevice as sd
    from openwakeword.model import Model

    model = Model()
    keyword = str(config.get("keyword") or "").lower()
    ring = _RingBuffer(PREROLL_SECONDS)
    last_fired = 0.0
    normalized = keyword.replace(" ", "")
    logger.info("开始监听唤醒词（openwakeword）：%s", keyword)

    def callback(indata, frames, time_info, status):  # noqa: ARG001
        nonlocal last_fired
        audio = np.frombuffer(indata, dtype=np.int16).reshape(-1, 1)
        ring.append((audio.astype(np.float32) / 32768.0).reshape(-1))
        prediction = model.predict(audio)
        for key, score in prediction.items():
            if score > 0.5 and normalized in key.replace("_", "").replace(" ", ""):
                if time.time() - last_fired < COOLDOWN_SECONDS:
                    continue
                last_fired = time.time()
                vp_score: float | None = None
                if voiceprint is not None and voiceprint.cached:
                    vp_score, passed = voiceprint.verify(ring.snapshot())
                    if not passed:
                        continue
                _notify_wake(config, score=vp_score)
                break

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=int(SAMPLE_RATE * CHUNK_SECONDS),
        callback=callback,
    ):
        while not stop_event.wait(0.5):
            pass


# ---------------------------------------------------------------------------
# 本机 HTTP（录入 / 缓存 / 状态 / 试比对）
# ---------------------------------------------------------------------------
def _build_http_server(
    config: dict[str, Any], voiceprint: VoiceprintEngine | None
) -> ThreadingHTTPServer | None:
    port = int(config.get("http_port") or 0)
    if port <= 0:
        return None
    expected = str(config.get("http_token") or "")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # noqa: A003
            logger.debug("voiceprint http: " + fmt, *args)

        def _authorized(self) -> bool:
            if not expected:
                return False
            auth = str(self.headers.get("Authorization") or "")
            supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            return supplied == expected

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length > 0 else b""

        def do_GET(self):  # noqa: N802
            if not self._authorized():
                return self._json(401, {"ok": False, "error": "unauthorized"})
            if self.path.split("?")[0] != "/status":
                return self._json(404, {"ok": False, "error": "not_found"})
            return self._json(
                200,
                {
                    "ok": True,
                    "engine": config.get("engine"),
                    "keyword": config.get("keyword"),
                    "voiceprint_cached": bool(voiceprint and voiceprint.cached),
                },
            )

        def do_POST(self):  # noqa: N802
            if not self._authorized():
                return self._json(401, {"ok": False, "error": "unauthorized"})
            path = self.path.split("?")[0]
            body = self._read()
            if path == "/enroll":
                if voiceprint is None:
                    return self._json(503, {"ok": False, "error": "voiceprint_unavailable"})
                try:
                    embedding = voiceprint.wav_to_embedding(body)
                    return self._json(
                        200,
                        {
                            "ok": True,
                            "embedding": voiceprint.embedding_to_base64(embedding),
                            "dimension": len(embedding),
                            "model_name": VOICEPRINT_MODEL_NAME,
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    return self._json(400, {"ok": False, "error": str(exc)})
            if path == "/verify":
                if voiceprint is None:
                    return self._json(503, {"ok": False, "error": "voiceprint_unavailable"})
                try:
                    pcm = _decode_wav(body)
                    score, passed = voiceprint.verify(pcm)
                    return self._json(200, {"ok": True, "score": score, "pass": passed})
                except Exception as exc:  # noqa: BLE001
                    return self._json(400, {"ok": False, "error": str(exc)})
            if path == "/cache":
                if voiceprint is None:
                    return self._json(503, {"ok": False, "error": "voiceprint_unavailable"})
                try:
                    import base64 as _b64

                    payload = json.loads(body.decode("utf-8") or "{}")
                    raw = _b64.b64decode(str(payload.get("embedding") or ""), validate=True)
                    if len(raw) != VOICEPRINT_DIMENSION * 4:
                        raise ValueError("向量长度不匹配")
                    values = list(struct.unpack(f"<{VOICEPRINT_DIMENSION}f", raw))
                    voiceprint.save_cache(values, VOICEPRINT_MODEL_NAME, VOICEPRINT_DIMENSION)
                    return self._json(200, {"ok": True, "voiceprint_cached": True})
                except Exception as exc:  # noqa: BLE001
                    return self._json(400, {"ok": False, "error": str(exc)})
            return self._json(404, {"ok": False, "error": "not_found"})

        def do_DELETE(self):  # noqa: N802
            if not self._authorized():
                return self._json(401, {"ok": False, "error": "unauthorized"})
            if self.path.split("?")[0] != "/cache":
                return self._json(404, {"ok": False, "error": "not_found"})
            if voiceprint is not None:
                voiceprint.clear_cache()
            return self._json(200, {"ok": True, "voiceprint_cached": False})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, name="voiceprint-http", daemon=True).start()
    logger.info("声纹接口监听 127.0.0.1:%s", port)
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Desktop wake word + voiceprint worker")
    parser.add_argument("--keyword", default="")
    parser.add_argument("--endpoint", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--engine", default="")
    parser.add_argument("--kws-dir", default="", dest="kws_dir")
    parser.add_argument("--kws-keywords-file", default="", dest="kws_keywords_file")
    parser.add_argument("--vosk-model", default="", dest="vosk_model")
    parser.add_argument("--voiceprint-model", default="", dest="voiceprint_model")
    parser.add_argument("--voiceprint-cache", default="", dest="voiceprint_cache")
    parser.add_argument("--check", action="store_true", help="检查依赖并退出")
    parser.add_argument("--json", action="store_true", help="与 --check 连用：输出 JSON 状态")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    config = _resolve_config(args)
    status = probe(config)
    # 桌面端设置页探测入口：`WAKE_WORD_PROBE=1` 直接输出 JSON 就绪状态后退出。
    # 走环境变量而不是命令行参数，是因为打包后经 worker_super 透传不到这里
    # （worker_super 只按服务白名单注入 host/port）。
    if _env("WAKE_WORD_PROBE") in ("1", "true", "json"):
        print(json.dumps(status, ensure_ascii=False), flush=True)
        return
    if args.check:
        if args.json:
            print(json.dumps(status, ensure_ascii=False), flush=True)
        else:
            logger.info("唤醒词就绪状态：%s", json.dumps(status, ensure_ascii=False))
        return
    if not status.get("ready"):
        logger.error(str(status.get("reason") or "唤醒词未就绪"))
        raise SystemExit(1)

    voiceprint: VoiceprintEngine | None = None
    if status.get("voiceprint_ready"):
        try:
            voiceprint = VoiceprintEngine(
                str(config.get("voiceprint_model")),
                str(config.get("voiceprint_cache")),
                float(config.get("voiceprint_threshold") or DEFAULT_VOICEPRINT_THRESHOLD),
            )
            # 已录入声纹的用户：后台预加载模型（避免第一次唤醒时多等 1-2s）；
            # 未录入的用户不加载（省 ~185MB）
            if voiceprint.cached:
                threading.Thread(
                    target=voiceprint._ensure_extractor, name="voiceprint-preload", daemon=True
                ).start()
        except Exception:
            logger.warning("声纹引擎初始化失败（唤醒仍可用，不校验声纹）", exc_info=True)

    # 录入/缓存接口不依赖唤醒开关：只要 worker 在跑就可用
    _build_http_server(config, voiceprint)

    stop_event = threading.Event()
    # 只做声纹录入/同步时不打开麦克风（避免用户没开唤醒词却常驻监听）
    if _env("WAKE_LISTEN", "1") in ("0", "false", "off"):
        logger.info("WAKE_LISTEN=0：仅提供声纹接口，不监听麦克风")
        try:
            while True:
                stop_event.wait(1)
        except KeyboardInterrupt:
            return
    try:
        if config.get("engine") == "vosk":
            _listen_vosk(config, voiceprint, stop_event)
        elif config.get("engine") == "openwakeword":
            _listen_openwakeword(config, voiceprint, stop_event)
        else:
            _listen_sherpa_kws(config, voiceprint, stop_event)
    except KeyboardInterrupt:
        logger.info("唤醒词监听已停止")
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
