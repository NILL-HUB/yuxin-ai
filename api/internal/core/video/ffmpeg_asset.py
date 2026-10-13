"""素材加工的 ffmpeg 命令构造（纯函数，便于单测）。

职责边界与 ``ffmpeg_finish`` / ``ffmpeg_edit`` 一致：**只构造命令与文本，不碰
subprocess / 文件系统**。执行侧在用户设备（``scripts/render_worker._run_clean``，
重算力外部化），服务端只编排与落库。

覆盖三类需求（用户原话：「网上找到的素材需要去水印，然后提升清晰度」，
「音频也需要根据视频长度进行选择性片段裁剪使用」）：

1. **去水印**：`delogo`（画面内水印，插值抹除）+ `crop`（贴边水印，裁掉边条）双通道。
   delogo 要求水印框**不贴边**（贴边时 ffmpeg 直接报 `Logo area is outside of the
   frame`）——校验层会给出可读错误并建议改用 crop。
2. **提升清晰度**：`scale`（lanczos 放大）+ `unsharp`（锐化）。放大是重活，默认只做
   同尺寸锐化，需要放大时由计划显式给出目标尺寸或倍率。
3. **抽音频**：`-vn` 转出 m4a（48kHz/192k），供 ``video_finish`` 当 BGM 用
   （BGM 侧再按成片长度 atrim/循环，见 ffmpeg_finish.build_finish_command）。
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "build_clean_command",
    "build_extract_audio_command",
    "normalize_clean_ops",
]

_VIDEO_ENCODER = "libx264"
_AUDIO_ENCODER = "aac"
_CLEAN_PRESET = "veryfast"
_CLEAN_CRF = "18"  # 比出片更保守：素材加工要尽量少损失，后续还要再进一次成片编码
_AUDIO_BITRATE = "192k"
_SAMPLE_RATE = 48000

_MIN_SIDE = 64  # 裁切/缩放后的最小边（低于此几乎必然出错，提前拦下）
_MAX_SCALE = 3.0
_MIN_SCALE = 0.25


def _as_int(value: Any, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 必须是整数，收到 {value!r}") from None
    if number < 0:
        raise ValueError(f"{label} 不能为负，收到 {number}")
    return number


def normalize_clean_ops(ops: Any) -> dict[str, Any]:
    """校验并规范化素材加工计划；返回 ``{crop, delogo, width, height, scale, sharpen}``。

    坐标语义（与 ffmpeg 一致，均为**像素**）：
    - ``crop``: 四边各裁多少（top/bottom/left/right）；
    - ``delogo``: 水印框 ``{x, y, w, h}``，以**裁切后**的画面为坐标系；
    - ``width``/``height``: 目标尺寸（成对给出）；``scale``: 放大倍率（与尺寸二选一）。
    """
    if ops is None:
        ops = {}
    if not isinstance(ops, dict):
        raise ValueError("ops 必须是对象")

    crop_raw = ops.get("crop") or {}
    if not isinstance(crop_raw, dict):
        raise ValueError("crop 必须是对象（top/bottom/left/right）")
    crop = {
        "top": _as_int(crop_raw.get("top", 0), "crop.top"),
        "bottom": _as_int(crop_raw.get("bottom", 0), "crop.bottom"),
        "left": _as_int(crop_raw.get("left", 0), "crop.left"),
        "right": _as_int(crop_raw.get("right", 0), "crop.right"),
    }

    delogo_raw = ops.get("delogo") or []
    if isinstance(delogo_raw, dict):
        delogo_raw = [delogo_raw]
    if not isinstance(delogo_raw, list):
        raise ValueError("delogo 必须是数组（每项 {x,y,w,h}）")
    delogo: list[dict[str, int]] = []
    for index, box in enumerate(delogo_raw):
        if not isinstance(box, dict):
            raise ValueError(f"delogo[{index}] 必须是对象 {{x,y,w,h}}")
        item = {
            "x": _as_int(box.get("x", 0), f"delogo[{index}].x"),
            "y": _as_int(box.get("y", 0), f"delogo[{index}].y"),
            "w": _as_int(box.get("w", 0), f"delogo[{index}].w"),
            "h": _as_int(box.get("h", 0), f"delogo[{index}].h"),
        }
        if item["w"] < 2 or item["h"] < 2:
            raise ValueError(f"delogo[{index}] 的宽高至少 2 像素（收到 {item['w']}x{item['h']}）")
        delogo.append(item)

    width = ops.get("width")
    height = ops.get("height")
    if (width is None) != (height is None):
        raise ValueError("width 与 height 必须成对给出")
    if width is not None:
        width = _as_int(width, "width")
        height = _as_int(height, "height")
        if width < _MIN_SIDE or height < _MIN_SIDE:
            raise ValueError(f"目标尺寸过小（至少 {_MIN_SIDE}px）")

    scale = ops.get("scale")
    if scale is not None:
        try:
            scale = float(scale)
        except (TypeError, ValueError):
            raise ValueError(f"scale 必须是数字，收到 {scale!r}") from None
        if not (_MIN_SCALE <= scale <= _MAX_SCALE):
            raise ValueError(f"scale 需在 {_MIN_SCALE}~{_MAX_SCALE} 之间，收到 {scale}")
        if width is not None:
            raise ValueError("width/height 与 scale 只能给一个（尺寸优先，二选一即可）")

    return {
        "crop": crop,
        "delogo": delogo,
        "width": width,
        "height": height,
        "scale": scale,
        "sharpen": bool(ops.get("sharpen", True)),
    }


def validate_against_frame(
    ops: dict[str, Any], *, src_width: int, src_height: int
) -> tuple[int, int]:
    """按源尺寸校验裁切/水印框是否越界；返回**裁切后**的 (width, height)。

    delogo 贴边是 ffmpeg 的硬限制（会报 `Logo area is outside of the frame`），
    这里提前拦下并给出可读建议，避免用户拿到一句 ffmpeg 原始报错。
    """
    crop = ops["crop"]
    width = int(src_width) - crop["left"] - crop["right"]
    height = int(src_height) - crop["top"] - crop["bottom"]
    if width < _MIN_SIDE or height < _MIN_SIDE:
        raise ValueError(
            f"裁切过多：源 {src_width}x{src_height} 裁后仅剩 {width}x{height}"
            f"（至少需 {_MIN_SIDE}px）"
        )
    for index, box in enumerate(ops["delogo"]):
        if box["x"] < 1 or box["y"] < 1:
            raise ValueError(
                f"delogo[{index}] 贴边（x={box['x']}, y={box['y']}）："
                "delogo 不能抹除贴边水印，请改用 crop 裁掉该边条"
            )
        if box["x"] + box["w"] > width - 1 or box["y"] + box["h"] > height - 1:
            raise ValueError(
                f"delogo[{index}] 超出画面（框 {box['w']}x{box['h']} 于 {box['x']},{box['y']}，"
                f"裁切后画面 {width}x{height}）：贴边水印请改用 crop"
            )
    return width, height


def build_clean_command(
    ffmpeg_exe: str,
    *,
    source: str,
    output: str,
    ops: dict[str, Any],
    src_width: int,
    src_height: int,
) -> list[str]:
    """素材加工（一次编码）：crop → delogo → scale(lanczos) → unsharp。

    音频原样保留（`-c:a copy`）：素材加工不改声音，避免无谓的有损重编码；
    需要音频请用 `build_extract_audio_command` 单独抽取。
    """
    normalized = normalize_clean_ops(ops)
    validate_against_frame(normalized, src_width=src_width, src_height=src_height)

    filters: list[str] = []
    crop = normalized["crop"]
    if any(crop.values()):
        filters.append(
            f"crop=iw-{crop['left']}-{crop['right']}:ih-{crop['top']}-{crop['bottom']}"
            f":{crop['left']}:{crop['top']}"
        )
    for box in normalized["delogo"]:
        filters.append(f"delogo=x={box['x']}:y={box['y']}:w={box['w']}:h={box['h']}")
    if normalized["width"]:
        # 保比例缩放 + 补边（与出片管线的「统一规格」同一惯例）：直接 scale=W:H 会拉伸
        # ——实测 1440x2560 裁掉下边 90 后为 1440x2470，硬缩到 1080x1920 会横向压 3.5%。
        filters.append(
            f"scale={normalized['width']}:{normalized['height']}"
            ":force_original_aspect_ratio=decrease:flags=lanczos"
        )
        filters.append(
            f"pad={normalized['width']}:{normalized['height']}:(ow-iw)/2:(oh-ih)/2"
        )
    elif normalized["scale"]:
        filters.append(f"scale=iw*{normalized['scale']:.4f}:ih*{normalized['scale']:.4f}:flags=lanczos")
    if normalized["sharpen"]:
        filters.append("unsharp=5:5:0.8")

    command = [ffmpeg_exe, "-y", "-i", str(source)]
    if filters:
        command += ["-vf", ",".join(filters)]
    command += [
        "-c:v", _VIDEO_ENCODER, "-preset", _CLEAN_PRESET, "-crf", _CLEAN_CRF,
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(output),
    ]
    return command


def build_extract_audio_command(ffmpeg_exe: str, *, source: str, output: str) -> list[str]:
    """抽音频（供成片当 BGM 用）：48kHz 立体声 AAC，`-vn` 丢弃画面。"""
    return [
        ffmpeg_exe, "-y", "-i", str(source),
        "-vn",
        "-c:a", _AUDIO_ENCODER, "-b:a", _AUDIO_BITRATE, "-ar", str(_SAMPLE_RATE), "-ac", "2",
        str(output),
    ]
