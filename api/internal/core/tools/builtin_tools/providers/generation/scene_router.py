"""按「能力场景」从模型池选模型——生成类工具的唯一路由入口。

## 为什么（2026-12-02 架构重构）

改造前每个能力都有多个专用工具，模型名硬编码在工具内部：

```python
# atlascloud_seedance_2_0_text_to_video.py
model = "bytedance/seedance-2.0/text-to-video"
```

后果：
- 加一个模型要新写工具（py + yaml + positions + providers 四件套）；
- Agent 面对 18 个同质工具，按 `task_keywords` 自然语言匹配，**选错概率高**；
- 同一能力的能力边界（能不能做编辑/PSD/透明背景）无法程序判定。

现在收敛为「工具传 scene，本模块从模型池选模型」，复用既有
`list_provider_credentials(scenes=...)`（2026-12-02 已支持场景过滤）。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


#: 各能力域的合法场景（与 `LanguageModelService.KNOWN_SCENES` 对齐）
SCENES_BY_MODEL_TYPE: dict[str, tuple[str, ...]] = {
    "image_generation": (
        "text_to_image",
        "image_edit",
        "image_to_image",
        "layer_split",
        "transparent",
        "text_render",
    ),
    "video_generation": (
        "text_to_video",
        "image_to_video",
        "video_reference",
    ),
    "tts": (
        "text_to_audio",
        "voice_reference",
        "video_dub",
        "audio_track_split",
    ),
}


class SceneNotSupportedError(Exception):
    """模型池里没有任何模型声明支持该场景。

    错误信息必须**可操作**：告诉调用方去后台给模型打 scene 标签，
    而不是只说「不支持」。
    """


def normalize_scene(model_type: str, scene: str) -> str:
    """校验并归一场景名（大小写/空格），非法场景直接报错。

    Raises:
        ValueError: 场景不在该 model_type 的合法集合内。
    """
    normalized = str(scene or "").strip().lower()
    allowed = SCENES_BY_MODEL_TYPE.get(str(model_type or "").strip(), ())
    if not allowed:
        raise ValueError(f"未知 model_type：{model_type!r}（可用：{sorted(SCENES_BY_MODEL_TYPE)}）")
    if not normalized:
        raise ValueError(f"scene 不能为空（{model_type} 可用：{list(allowed)}）")
    if normalized not in allowed:
        raise ValueError(
            f"场景 {normalized!r} 不适用于 {model_type}（可用：{list(allowed)}）"
        )
    return normalized


def resolve_candidates(
    model_type: str,
    scene: str,
    *,
    require_all: bool = False,
) -> list[dict[str, str]]:
    """按场景返回可用模型凭证候选（按模型池优先级排序）。

    Args:
        model_type: ``image_generation`` / ``video_generation`` / ``tts``
        scene: 能力场景（见 `SCENES_BY_MODEL_TYPE`）
        require_all: 需要模型**同时**支持该场景（用于复合需求；
            目前只传一个 scene，保留参数以兼容未来多场景组合）

    Returns:
        凭证候选列表，每项含 ``provider`` / ``model`` / ``api_key`` / ``base_url``。

    Raises:
        SceneNotSupportedError: 模型池里没有任何模型声明支持该场景。
            错误信息会提示管理员去后台补 `scene:<name>` 标签。
    """
    from internal.service.language_model_service import LanguageModelService

    scene_name = normalize_scene(model_type, scene)
    try:
        candidates = LanguageModelService.list_provider_credentials(
            model_type, scenes=(scene_name,), match_all_scenes=require_all
        )
    except Exception:
        logger.warning(
            "resolve_candidates: 读取模型池失败 model_type=%s scene=%s",
            model_type,
            scene_name,
            exc_info=True,
        )
        candidates = []

    if candidates:
        return candidates

    # 没有任何模型声明该场景：给可操作的指引
    hint = (
        f"没有模型声明支持「{scene_name}」场景（{model_type}）。"
        f"请在管理后台「模型池」给相应模型的能力标签加上 `scene:{scene_name}`"
        f"（例如：[\"文生图\", \"scene:{scene_name}\"]）。"
    )
    raise SceneNotSupportedError(hint)


def describe_available_scenes() -> dict[str, list[str]]:
    """返回「当前模型池里每个场景实际有哪些模型可用」——供工具描述与排障。

    Returns:
        ``{"image_generation": ["text_to_image", ...], "tts": [...]}`` 只列出
        **至少有一个模型支持**的场景。
    """
    from internal.service.language_model_service import LanguageModelService

    available: dict[str, list[str]] = {}
    for model_type, scenes in SCENES_BY_MODEL_TYPE.items():
        hit: list[str] = []
        for scene in scenes:
            try:
                if LanguageModelService.list_provider_credentials(
                    model_type, scenes=(scene,)
                ):
                    hit.append(scene)
            except Exception:
                continue
        if hit:
            available[model_type] = hit
    return available


__all__ = [
    "SCENES_BY_MODEL_TYPE",
    "SceneNotSupportedError",
    "normalize_scene",
    "resolve_candidates",
    "describe_available_scenes",
]
