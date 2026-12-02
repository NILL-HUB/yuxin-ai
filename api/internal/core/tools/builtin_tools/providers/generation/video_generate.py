"""通用视频生成工具（按能力场景从模型池选模型）。

## 为什么（2026-12-02 架构重构，方案 C）

现状：13 个 AtlasCloud 视频工具各自写死模型，`task_keywords` 里
「文生视频」被 **7 个工具**共享——用户说「做个视频」时 Agent 面对 7 个候选，
**没有任何依据选**（模型名对用户无意义）。

本工具作为**默认入口**：Agent 只表达「要什么场景」，模型选择交给
`scene_router`（读模型池的 `scene:*` 标签）。

专用工具（`atlascloud_seedance_*` 等）保留——它们有通用工具表达不了的
独有参数（多图参考、特定时长档等），但描述里已标注「默认不走本工具」。

## 场景

| scene | 用户意图 |
|---|---|
| `text_to_video` | 文生视频（只给描述） |
| `image_to_video` | 图生视频（首帧/参考图） |
| `video_reference` | 多素材参考生视频 |
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import Tool
from pydantic import BaseModel, Field

from internal.exception import FailException
from internal.lib import http_compat as requests
from internal.lib.helper import add_attribute

from ..generated_asset_persistence import persist_remote_image
from ..generation import dialects, scene_router
from ..image_result import build_image_result

logger = logging.getLogger(__name__)


class VideoGenerateArgsSchema(BaseModel):
    """通用视频生成参数。"""

    scene: str = Field(
        default="text_to_video",
        description=(
            "生成场景：\n"
            "- text_to_video：文生视频（默认，只给描述）\n"
            "- image_to_video：图生视频（需给 image_urls 作为首帧/参考）\n"
            "- video_reference：多素材参考生视频（需给 image_urls）"
        ),
    )
    prompt: str = Field(description="画面描述（镜头、动作、风格越具体越好）")
    image_urls: list[str] = Field(
        default_factory=list,
        description="参考图/首帧 URL（图生视频、参考生视频必填；文生视频留空）",
    )
    duration: int = Field(
        default=0, description="视频时长（秒）；留 0 用模型默认"
    )
    resolution: str = Field(
        default="", description="分辨率，如 720p / 1080p；留空用模型默认"
    )
    extra_params: str = Field(
        default="",
        description='模型专有参数（JSON 字符串，如 {"seed":42,"camera_fixed":true}）。留空即可。',
    )


def _parse_extra(raw: Any) -> dict[str, Any]:
    """把 extra_params 归一为 dict（YAML 只允许 string 类型）。"""
    if isinstance(raw, dict):
        return dict(raw)
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return dict(parsed) if isinstance(parsed, dict) else {}
    except Exception:
        logger.warning("video_generate: extra_params 不是合法 JSON，已忽略：%s", text[:80])
        return {}


def _build_video_body(
    *,
    provider: str,
    model: str,
    prompt: str,
    image_urls: list[str],
    duration: int,
    resolution: str,
    extra: dict[str, Any],
) -> dict[str, Any]:
    """按 provider 方言构造视频生成请求体。

    视频生成各家差异极大（AtlasCloud 走 `/generateVideo` + 轮询，方舟走
    `contents/generations`），这里只覆盖当前已接入的形态；未知 provider
    按 OpenAI 风格拼装（多数网关兼容）。
    """
    body: dict[str, Any] = {"model": model, "prompt": prompt}
    if duration:
        body["duration"] = int(duration)
    if resolution:
        body["resolution"] = resolution
    urls = [u for u in image_urls if u]
    if urls:
        # 图生视频：首帧字段名各家不同，主流用 image（单图）/ images（多图）
        body["image"] = urls[0] if len(urls) == 1 else urls
    body.update(extra)
    return body


def _parse_video_response(provider: str, payload: dict) -> list[str]:
    """解析视频结果 URL（各家结构不同，尽力兼容）。"""
    if not isinstance(payload, dict):
        return []
    # 直接给 url
    for key in ("video_url", "url", "output_url"):
        if isinstance(payload.get(key), str) and payload[key]:
            return [payload[key]]
    # 列表形态：outputs / data / videos
    for key in ("outputs", "data", "videos"):
        items = payload.get(key)
        if not isinstance(items, list):
            continue
        urls: list[str] = []
        for item in items:
            if isinstance(item, str) and item:
                urls.append(item)
            elif isinstance(item, dict):
                for k in ("url", "video_url", "output_url"):
                    if isinstance(item.get(k), str) and item[k]:
                        urls.append(item[k])
                        break
        if urls:
            return urls
    return []


def _run_generate(
    *,
    scene: str,
    prompt: str,
    image_urls: list[str],
    duration: int,
    resolution: str,
    extra: dict[str, Any],
    account_id: Any = None,
) -> str:
    candidates = scene_router.resolve_candidates("video_generation", scene)
    if not candidates:
        raise FailException(f"没有可用的视频模型支持场景「{scene}」")

    last_error: Exception | None = None
    for creds in candidates:
        provider = dialects.provider_of(creds.get("base_url", ""), creds.get("provider", ""))
        model_name = str(creds.get("model") or "").strip()
        api_key = str(creds.get("api_key") or "").strip()
        base_url = str(creds.get("base_url") or "").rstrip("/")
        if not (model_name and api_key and base_url):
            continue
        try:
            body = _build_video_body(
                provider=provider,
                model=model_name,
                prompt=prompt,
                image_urls=image_urls,
                duration=duration,
                resolution=resolution,
                extra=extra,
            )
            response = requests.post(
                f"{base_url}/videos/generations",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=300,
            )
            response.raise_for_status()
            payload = response.json()

            urls = _parse_video_response(provider, payload)
            if not urls:
                raise FailException(
                    "模型返回成功但没解析到视频地址"
                    f"（返回字段：{sorted(payload.keys())[:8]}）"
                )
            assets = [
                persist_remote_image(
                    url, source=f"video_generate/{scene}", account_id=account_id
                )
                for url in urls
            ]
            return build_image_result(
                assets,
                model=model_name,
                message=f"已生成 {len(assets)} 个视频（场景：{scene}）。",
                extra={"scene": scene, "media": "video"},
            )
        except Exception as error:  # noqa: BLE001
            last_error = error
            logger.warning(
                "视频生成候选失败 provider=%s model=%s scene=%s: %s",
                provider, model_name, scene, error,
            )

    raise FailException(f"视频生成失败（所有候选均失败）：{last_error}")


@add_attribute("args_schema", VideoGenerateArgsSchema)
def video_generate(**kwargs: Any) -> Tool:
    """通用视频生成工具（按 scene 自动选模型）。"""

    def _run(
        prompt: str,
        scene: str = "text_to_video",
        image_urls: list[str] | None = None,
        duration: int = 0,
        resolution: str = "",
        extra_params: str | dict[str, Any] | None = None,
        **inner: Any,
    ) -> str:
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            raise FailException("视频生成失败：prompt 不能为空")
        normalized_scene = scene_router.normalize_scene("video_generation", scene)
        urls = [str(u).strip() for u in (image_urls or []) if str(u).strip()]
        if normalized_scene in {"image_to_video", "video_reference"} and not urls:
            raise FailException(
                f"场景「{normalized_scene}」需要参考图：请在 image_urls 里传图片地址"
            )
        return _run_generate(
            scene=normalized_scene,
            prompt=normalized_prompt,
            image_urls=urls,
            duration=int(duration or 0),
            resolution=str(resolution or "").strip(),
            extra=_parse_extra(extra_params),
            account_id=inner.get("account_id"),
        )

    return Tool(
        name="video_generate",
        description=(
            "生成视频（自动选择最合适的模型）。\n"
            "scene 决定用途：text_to_video（文生视频，默认）/ image_to_video（图生视频，给首帧）"
            "/ video_reference（多素材参考生成）。\n"
            "图生/参考场景必须传 image_urls。\n"
            "模型专有参数放 extra_params（JSON 字符串），不适用的会自动忽略。"
        ),
        func=_run,
        args_schema=VideoGenerateArgsSchema,
    )


__all__ = ["video_generate", "VideoGenerateArgsSchema"]
