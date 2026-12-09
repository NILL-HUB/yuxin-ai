"""桌面端唤醒词 worker。

在桌面端本地监听麦克风，检测到唤醒词后通知本机 bridge（Electron 主进程再
转给渲染层启动实时语音）。Web 端无常驻麦克风，该能力只在桌面端启用。

## 引擎（2026-12-10）

| 引擎 | 说明 |
| --- | --- |
| `vosk`（默认） | 离线中文流式识别，**支持「小钰小钰」这类中文唤醒词**；需要模型目录（`WAKE_WORD_VOSK_MODEL`）。模型体积约 42MB（vosk-model-small-cn-0.22），由桌面端安装包/首次配置提供 |
| `openwakeword` | 预训练英文唤醒词（如 "hey jarvis"），**不能识别中文自定义词**；仅作为英文场景回退 |

依赖（按引擎）：
- vosk：`pip install vosk sounddevice numpy`
- openwakeword：`pip install sounddevice numpy openwakeword`

`--check --json` 输出就绪状态（引擎/缺什么），供设置页展示「未就绪」原因，
避免开关打开了却静默没反应。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import urllib.request
from typing import Any


logger = logging.getLogger("wake_word_worker")

#: 默认唤醒词：产品口径「小钰小钰」，与手机语音助手一致。
#: 注意 openwakeword 只认英文预训练词，中文必须走 vosk。
DEFAULT_KEYWORD = "小钰小钰"
DEFAULT_ENGINE = "vosk"
CHUNK_SECONDS = 0.5
SAMPLE_RATE = 16000
#: 同一唤醒词的冷却时间（秒）：连续命中时不重复触发（实时语音启动本身需要 1-2s）
COOLDOWN_SECONDS = 3.0


def _env(key: str, default: str = "") -> str:
    return str(os.environ.get(key, default) or "").strip()


def _resolve_config(args: argparse.Namespace) -> dict[str, Any]:
    """从命令行参数与环境变量解析唤醒词配置。"""
    keyword = str(args.keyword or _env("WAKE_WORD_KEYWORD", DEFAULT_KEYWORD)).strip()
    endpoint = str(args.endpoint or _env("WAKE_WORD_ENDPOINT", "")).strip()
    token = str(args.token or _env("WAKE_WORD_TOKEN", "")).strip()
    engine = str(args.engine or _env("WAKE_WORD_ENGINE", DEFAULT_ENGINE)).strip().lower()
    vosk_model = str(
        args.vosk_model or _env("WAKE_WORD_VOSK_MODEL", "")
    ).strip()
    return {
        "keyword": keyword or DEFAULT_KEYWORD,
        "endpoint": endpoint,
        "token": token,
        "engine": engine or DEFAULT_ENGINE,
        "vosk_model": vosk_model,
    }


def _common_dependency_error() -> str:
    missing: list[str] = []
    try:
        import sounddevice  # noqa: F401
    except ImportError:
        missing.append("sounddevice")
    try:
        import numpy  # noqa: F401
    except ImportError:
        missing.append("numpy")
    return ("缺少依赖: " + ", ".join(missing)) if missing else ""


def probe(config: dict[str, Any]) -> dict[str, Any]:
    """返回就绪状态（可供 `--check --json` 与设置页使用）。"""
    base = {
        "engine": config.get("engine"),
        "keyword": config.get("keyword"),
        "ready": False,
        "reason": "",
        "vosk_model": config.get("vosk_model") or "",
    }
    common = _common_dependency_error()
    if common:
        base["reason"] = common
        return base

    if config.get("engine") == "vosk":
        try:
            import vosk  # noqa: F401
        except ImportError:
            base["reason"] = "缺少 vosk 依赖（pip install vosk）"
            return base
        model_dir = str(config.get("vosk_model") or "")
        if not model_dir:
            base["reason"] = "未配置中文语音模型目录（WAKE_WORD_VOSK_MODEL）"
            return base
        if not os.path.isdir(model_dir):
            base["reason"] = f"语音模型目录不存在：{model_dir}"
            return base
        base["ready"] = True
        return base

    # openwakeword：只能识别内置英文词，中文唤醒词直接判定不可用
    try:
        import openwakeword  # noqa: F401
    except ImportError:
        base["reason"] = "缺少 openwakeword 依赖（pip install openwakeword）"
        return base
    keyword = str(config.get("keyword") or "").lower()
    if any("\u4e00" <= ch <= "\u9fff" for ch in keyword):
        base["reason"] = "openwakeword 不支持中文唤醒词，请改用 vosk 引擎"
        return base
    base["ready"] = True
    base["reason"] = "openwakeword 仅支持英文预训练词"
    return base


def _notify_wake(config: dict[str, Any]) -> bool:
    """向本机 bridge 通知唤醒事件。"""
    endpoint = config.get("endpoint") or ""
    if not endpoint:
        logger.info("检测到唤醒词：%s（未配置 WAKE_WORD_ENDPOINT，仅记录日志）", config.get("keyword"))
        return True
    payload = json.dumps(
        {"event": "wake", "keyword": config.get("keyword"), "engine": config.get("engine")},
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if config.get("token"):
        headers["Authorization"] = f"Bearer {config['token']}"
    request = urllib.request.Request(endpoint, data=payload, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10):
            return True
    except Exception as exc:
        logger.warning("唤醒事件通知失败: %s", exc)
        return False


def _listen_vosk(config: dict[str, Any]) -> None:
    """Vosk 中文流式识别 + 关键词匹配（阻塞）。"""
    import json as _json
    import time

    import numpy as np
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model, SetLogLevel

    SetLogLevel(-1)
    model = Model(str(config.get("vosk_model")))
    recognizer = KaldiRecognizer(model, SAMPLE_RATE)
    keyword = str(config.get("keyword") or DEFAULT_KEYWORD).replace(" ", "")
    logger.info("开始监听唤醒词（vosk）：%s", keyword)
    last_fired = 0.0

    def match(text: str) -> bool:
        return keyword and keyword in str(text or "").replace(" ", "")

    def callback(indata, frames, time_info, status):
        nonlocal last_fired
        audio = indata.tobytes() if isinstance(indata, np.ndarray) else bytes(indata)
        text = ""
        if recognizer.AcceptWaveform(audio):
            try:
                text = str(_json.loads(recognizer.Result()).get("text") or "")
            except Exception as exc:  # noqa: BLE001
                logger.debug("vosk result 解析失败: %s", exc)
        else:
            try:
                text = str(_json.loads(recognizer.PartialResult()).get("partial") or "")
            except Exception as exc:  # noqa: BLE001
                logger.debug("vosk partial 解析失败: %s", exc)
        if match(text) and (time.time() - last_fired) >= COOLDOWN_SECONDS:
            last_fired = time.time()
            logger.info("唤醒词命中：%s", text)
            _notify_wake(config)

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=int(SAMPLE_RATE * CHUNK_SECONDS),
        callback=callback,
    ):
        while True:
            try:
                time.sleep(1)
            except KeyboardInterrupt:
                logger.info("唤醒词监听已停止")
                return


def _listen_openwakeword(config: dict[str, Any]) -> None:
    """openwakeword 英文预训练词检测（阻塞）。"""
    import time

    import numpy as np
    import sounddevice as sd
    from openwakeword.model import Model

    model = Model()
    keyword = str(config.get("keyword") or "").lower()
    logger.info("开始监听唤醒词（openwakeword）：%s", keyword)
    last_fired = 0.0

    def callback(indata, frames, time_info, status):
        nonlocal last_fired
        audio = np.frombuffer(indata, dtype=np.int16).reshape(-1, 1)
        prediction = model.predict(audio)
        normalized = keyword.replace(" ", "")
        for key, score in prediction.items():
            if score > 0.5 and normalized in key.replace("_", "").replace(" ", ""):
                now = time.time()
                if now - last_fired >= COOLDOWN_SECONDS:
                    last_fired = now
                    _notify_wake(config)
                break

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=int(SAMPLE_RATE * CHUNK_SECONDS),
        callback=callback,
    ):
        while True:
            try:
                time.sleep(1)
            except KeyboardInterrupt:
                logger.info("唤醒词监听已停止")
                return


def _listen(config: dict[str, Any]) -> None:
    if config.get("engine") == "vosk":
        _listen_vosk(config)
    else:
        _listen_openwakeword(config)


def main() -> None:
    parser = argparse.ArgumentParser(description="Desktop wake word worker")
    parser.add_argument("--keyword", default="")
    parser.add_argument("--endpoint", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--engine", default="")
    parser.add_argument("--vosk-model", default="", dest="vosk_model")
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
        print(json.dumps(status, ensure_ascii=False))
        return
    if args.check:
        if args.json:
            print(json.dumps(status, ensure_ascii=False))
        else:
            logger.info("唤醒词就绪状态：%s", json.dumps(status, ensure_ascii=False))
        return
    if not status.get("ready"):
        logger.error(str(status.get("reason") or "唤醒词未就绪"))
        raise SystemExit(1)
    if not config.get("endpoint"):
        logger.warning("未配置 WAKE_WORD_ENDPOINT，唤醒事件只写日志")
    _listen(config)


if __name__ == "__main__":
    main()
