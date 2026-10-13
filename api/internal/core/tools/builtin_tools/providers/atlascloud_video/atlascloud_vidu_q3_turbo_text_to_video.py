from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from internal.exception import FailException
from internal.lib.helper import add_attribute

from ..atlascloud_shared import persist_remote_video, submit_generation_task, wait_for_prediction
from ..video_result import build_video_result


class AtlasCloudViduQ3TurboTextToVideoArgsSchema(BaseModel):
    """Atlas Cloud Vidu Q3 Turbo 文生视频参数。"""

    prompt: str = Field(description="用于生成视频的文本提示(prompt)")
    resolution: str = Field(default="720p", description="输出分辨率")
    duration: int = Field(default=5, ge=1, le=16, description="视频时长，单位为秒")
    aspect_ratio: str = Field(default="16:9", description="视频宽高比")
    movement_amplitude: str = Field(default="auto", description="运动幅度")
    generate_audio: bool = Field(default=True, description="是否生成音频")
    bgm: bool = Field(default=True, description="是否生成背景音乐")
    seed: int = Field(default=-1, description="随机种子，-1 表示随机")


def _normalize_resolution(resolution: str) -> str:
    allowed_resolutions = {"540p", "720p", "1080p"}
    normalized = str(resolution or "").strip().lower()
    return normalized if normalized in allowed_resolutions else "720p"


def _normalize_duration(duration: int) -> int:
    try:
        normalized = int(duration)
    except Exception:
        return 5
    return normalized if 1 <= normalized <= 16 else 5


def _normalize_aspect_ratio(aspect_ratio: str) -> str:
    allowed_ratios = {"16:9", "4:3", "9:16"}
    normalized = str(aspect_ratio or "").strip()
    return normalized if normalized in allowed_ratios else "16:9"


def _normalize_movement_amplitude(movement_amplitude: str) -> str:
    allowed_levels = {"auto", "small", "medium", "large"}
    normalized = str(movement_amplitude or "").strip().lower()
    return normalized if normalized in allowed_levels else "auto"


def _normalize_seed(seed: int) -> int:
    try:
        return int(seed)
    except Exception:
        return -1


def _generate_video(
    prompt: str,
    resolution: str = "720p",
    duration: int = 5,
    aspect_ratio: str = "16:9",
    movement_amplitude: str = "auto",
    generate_audio: bool = True,
    bgm: bool = True,
    seed: int = -1,
    **kwargs,
) -> str:
    """使用 Atlas Cloud Vidu Q3 Turbo 生成视频。"""
    normalized_prompt = str(prompt or "").strip()
    if not normalized_prompt:
        raise FailException("视频生成失败：prompt 不能为空")

    model = "vidu/q3-turbo/text-to-video"
    normalized_resolution = _normalize_resolution(resolution)
    normalized_duration = _normalize_duration(duration)
    normalized_aspect_ratio = _normalize_aspect_ratio(aspect_ratio)
    normalized_movement_amplitude = _normalize_movement_amplitude(movement_amplitude)
    normalized_seed = _normalize_seed(seed)
    payload = {
        "model": model,
        "prompt": normalized_prompt,
        "resolution": normalized_resolution,
        "duration": normalized_duration,
        "aspect_ratio": normalized_aspect_ratio,
        "movement_amplitude": normalized_movement_amplitude,
        "generate_audio": bool(generate_audio),
        "bgm": bool(bgm),
        "seed": normalized_seed,
    }

    prediction_id = submit_generation_task("generateVideo", payload)
    outputs = wait_for_prediction(
        prediction_id,
        timeout_seconds=900,
        poll_interval_seconds=3,
    )
    if not outputs:
        raise FailException("视频生成失败：未返回视频结果")

    assets = [
        persist_remote_video(
            video_url,
            source="atlascloud-vidu-q3-turbo",
            account_id=kwargs.get("account_id"),
        )
        for video_url in outputs
    ]
    return build_video_result(
        assets,
        model=model,
        message=(
            f"已生成视频（{normalized_resolution}，{normalized_duration} 秒，"
            f"{normalized_aspect_ratio}）。"
        ),
        extra={
            "resolution": normalized_resolution,
            "duration": normalized_duration,
            "aspect_ratio": normalized_aspect_ratio,
            "seed": normalized_seed,
        },
    )


@add_attribute("args_schema", AtlasCloudViduQ3TurboTextToVideoArgsSchema)
def atlascloud_vidu_q3_turbo_text_to_video(**kwargs) -> StructuredTool:
    """Atlas Cloud Vidu Q3 Turbo 文生视频工具。"""
    return StructuredTool.from_function(
        name="atlascloud_vidu_q3_turbo_text_to_video",
        description="使用 Atlas Cloud 的 Vidu Q3 Turbo 生成视频，支持分辨率、比例、运动幅度和音频控制。",
        func=lambda prompt, resolution="720p", duration=5, aspect_ratio="16:9", movement_amplitude="auto", generate_audio=True, bgm=True, seed=-1: _generate_video(**{
            **kwargs,
            "prompt": prompt,
            "resolution": resolution,
            "duration": duration,
            "aspect_ratio": aspect_ratio,
            "movement_amplitude": movement_amplitude,
            "generate_audio": generate_audio,
            "bgm": bgm,
            "seed": seed,
        }),
        args_schema=AtlasCloudViduQ3TurboTextToVideoArgsSchema,
    )
