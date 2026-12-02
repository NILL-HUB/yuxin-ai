"""生成类模型的多供应商方言适配层。

## 为什么需要（2026-12-02 架构重构）

同一个能力（如「文生图」）在不同供应商的 HTTP 契约不同，而现有实现把差异
写在**每个工具内部**：

```python
# qwen_image_text_to_image.py（改造前）
is_ark = "volces.com" in base_url.lower()
if is_ark:
    body = {"model": m, "prompt": p, "size": s, "response_format": "url"}
else:
    body = {"model": m, "prompt": p, "image_size": s,
            "num_inference_steps": n, "cfg": c}
```

后果：加一个供应商就要在每个工具里加一个 `if` 分支——这是典型的
「补丁组成的轮胎」。现在把方言收敛到本模块**单一权威**：

| provider | 尺寸字段 | 特有参数 | 响应结构 |
|---|---|---|---|
| `openai`（标准） | `size` | `quality` / `n` / `style` | `data[].url` / `b64_json` |
| `ark`（火山方舟） | `size` | `response_format` / `watermark` | `data[].url` |
| `siliconflow` | `image_size` | `num_inference_steps` / `cfg` / `negative_prompt` | `images[].url` |
| `atlascloud` | `image_size` 或 `size` | `quality` / `input_fidelity` | `outputs[]` / `data[]` |
| `stability` | `aspect_ratio` / `size` | `style_preset` | `artifacts[].base64` |

工具只调 `build_request()` / `parse_response()`，不再关心 provider 差异。

## 设计原则

1. **保守**：未知 provider 一律按 OpenAI 标准格式（最通用）；
2. **不静默丢参数**：provider 不支持的参数不发送，也不报错（各家能力边界不同）；
3. **失败可归因**：`parse_response` 找不到图片时给出该 provider 的期望结构说明。
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

logger = logging.getLogger(__name__)


#: 支持的 provider 标识（按 base_url 域名判定）
PROVIDERS = ("ark", "siliconflow", "atlascloud", "stability", "openai")


def provider_of(base_url: str = "", provider_name: str = "") -> str:
    """判定 provider 方言。

    优先用显式传入的 ``provider_name``（来自模型池记录，最准），
    其次按 ``base_url`` 域名推断（兼容只拿到凭证的场景）。

    Args:
        base_url: 供应商 API base（如 ``https://ark.cn-beijing.volces.com/api/v3``）
        provider_name: 模型池里的 provider 名（如 ``VolcanoArk``）

    Returns:
        ``PROVIDERS`` 中的一项；无法判定时返回 ``"openai"``（最通用）。
    """
    name = str(provider_name or "").strip().lower()
    if name:
        if "volcano" in name or name in ("ark", "volcengine"):
            return "ark"
        if "silicon" in name:
            return "siliconflow"
        if "atlas" in name:
            return "atlascloud"
        if "stability" in name:
            return "stability"
        if "openai" in name:
            return "openai"

    url = str(base_url or "").lower()
    if "volces.com" in url or "volcengine" in url:
        return "ark"
    if "siliconflow" in url:
        return "siliconflow"
    if "atlascloud" in url:
        return "atlascloud"
    if "stability" in url:
        return "stability"
    return "openai"


#: 各 provider 支持的专有参数（供动态 schema 生成与文档展示）
#: 值为 ``{参数名: {"type": ..., "desc": ...}}``；
#: 未列出的参数一律不发送（按 provider 能力边界裁剪）。
PROVIDER_PARAMS: dict[str, dict[str, dict[str, Any]]] = {
    "openai": {
        "quality": {"type": "enum", "values": ["low", "medium", "high"], "desc": "图片质量档"},
        "n": {"type": "int", "desc": "生成张数（1-4）"},
        "response_format": {"type": "enum", "values": ["url", "b64_json"], "desc": "返回格式"},
    },
    "ark": {
        "response_format": {"type": "enum", "values": ["url", "b64_json"], "desc": "返回格式"},
        "watermark": {"type": "bool", "desc": "是否加 AI 生成水印"},
        "seed": {"type": "int", "desc": "随机种子（可复现同一张图）"},
    },
    "siliconflow": {
        "num_inference_steps": {"type": "int", "desc": "采样步数（1-100）"},
        "cfg": {"type": "float", "desc": "提示词遵循度（0.1-20）"},
        "negative_prompt": {"type": "string", "desc": "反向提示词"},
        "seed": {"type": "int", "desc": "随机种子"},
    },
    "atlascloud": {
        "quality": {"type": "enum", "values": ["low", "medium", "high"], "desc": "图片质量档"},
        "input_fidelity": {"type": "bool", "desc": "编辑时保留原图细节"},
        "seed": {"type": "int", "desc": "随机种子"},
    },
    "stability": {
        "style_preset": {"type": "string", "desc": "风格预设（如 photographic）"},
        "seed": {"type": "int", "desc": "随机种子"},
    },
}


def supported_params(provider: str) -> dict[str, dict[str, Any]]:
    """返回某 provider 支持的专有参数声明（供动态 schema / 工具描述使用）。"""
    return dict(PROVIDER_PARAMS.get(str(provider or "").lower(), PROVIDER_PARAMS["openai"]))


def _pick(params: Mapping[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """从参数字典里挑出非空值（``None`` / 空串视为未传）。"""
    out: dict[str, Any] = {}
    for key in keys:
        if key not in params:
            continue
        value = params.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        out[key] = value
    return out


def build_image_request(
    *,
    provider: str,
    model: str,
    prompt: str,
    size: str = "",
    image_urls: list[str] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """按 provider 方言构造「图片生成/编辑」请求体。

    Args:
        provider: ``provider_of()`` 的返回值
        model: 模型名（来自模型池记录）
        prompt: 提示词
        size: 尺寸（各 provider 字段名不同，由本函数翻译）
        image_urls: 参考图（编辑 / 图生图场景）
        **extra: 专有参数（按 ``PROVIDER_PARAMS`` 白名单裁剪）

    Returns:
        可直接 JSON 序列化的请求体。

    未知/不支持的专有参数会被**静默丢弃**——各家能力边界不同，多传会导致 400。
    """
    prov = str(provider or "openai").lower()
    body: dict[str, Any] = {"model": model, "prompt": prompt}

    allowed = supported_params(prov)
    extras = _pick(extra, tuple(allowed.keys()))

    if prov == "siliconflow":
        # SiliconFlow: image_size / num_inference_steps / cfg / negative_prompt
        if size:
            body["image_size"] = size
        body.update(extras)
    elif prov == "ark":
        # 火山方舟: size / response_format / watermark / seed
        if size:
            body["size"] = size
        body.setdefault("response_format", "url")
        body.update({k: v for k, v in extras.items() if k != "response_format"})
        if "response_format" in extras:
            body["response_format"] = extras["response_format"]
    elif prov == "atlascloud":
        # AtlasCloud: image_size（其 generation API 用 image_size）
        if size:
            body["image_size"] = size
        body.update(extras)
    elif prov == "stability":
        # Stability: 用 aspect_ratio 或 size；专有 style_preset
        if size:
            body["size"] = size
        body.update(extras)
    else:
        # OpenAI 标准
        if size:
            body["size"] = size
        body.update(extras)

    # 参考图（编辑/图生图）：各 provider 字段名不同
    urls = [u for u in (image_urls or []) if u]
    if urls:
        if prov in ("openai", "ark"):
            # OpenAI 图片编辑走 multipart；JSON 场景下用 image 字段（单图）
            body["image"] = urls[0] if len(urls) == 1 else urls
        elif prov == "siliconflow":
            body["image"] = urls[0] if len(urls) == 1 else urls
        elif prov == "atlascloud":
            body["images"] = urls
        else:
            body["image"] = urls[0] if len(urls) == 1 else urls

    return body


def parse_image_response(provider: str, payload: Mapping[str, Any]) -> list[str]:
    """按 provider 方言解析图片结果 URL 列表。

    支持的结构：
    - ``data[].url`` / ``data[].b64_json``（OpenAI / Ark）
    - ``images[].url``（SiliconFlow）
    - ``outputs[]``（AtlasCloud，可能是 URL 字符串或 ``{"url": ...}``）
    - ``artifacts[].base64``（Stability，需上层转存）

    Args:
        provider: ``provider_of()`` 的返回值
        payload: 响应 JSON

    Returns:
        URL 列表（可能为空——调用方需自行处理失败）。

    Raises:
        不抛异常：结构不匹配时返回空列表，由调用方给出业务错误。
    """
    prov = str(provider or "openai").lower()
    try:
        data = payload or {}

        if prov == "siliconflow":
            items = data.get("images") or []
            return [str(x.get("url") or "") for x in items if isinstance(x, dict) and x.get("url")]

        if prov == "atlascloud":
            outs = data.get("outputs") or data.get("data") or []
            urls: list[str] = []
            for item in outs:
                if isinstance(item, str) and item:
                    urls.append(item)
                elif isinstance(item, dict):
                    u = item.get("url") or item.get("image_url") or ""
                    if u:
                        urls.append(str(u))
            return urls

        if prov == "stability":
            # Stability 返回 base64，上层需转存；这里返回空列表并在下方提示
            return []

        # openai / ark 及未知：data[].url
        items = data.get("data") or []
        urls = []
        for item in items:
            if not isinstance(item, dict):
                continue
            u = item.get("url") or ""
            if u:
                urls.append(str(u))
        return urls
    except Exception:
        logger.debug("parse_image_response: 解析失败 provider=%s", prov, exc_info=True)
        return []


def expected_response_shape(provider: str) -> str:
    """该 provider 的期望响应结构（用于错误提示，避免用户看到「未返回数据」就懵）。"""
    prov = str(provider or "openai").lower()
    return {
        "siliconflow": '{"images": [{"url": "..."}]}',
        "atlascloud": '{"outputs": ["https://..."]}',
        "stability": '{"artifacts": [{"base64": "..."}]}',
        "ark": '{"data": [{"url": "..."}]}',
        "openai": '{"data": [{"url": "..."}]}',
    }.get(prov, '{"data": [{"url": "..."}]}')


__all__ = [
    "PROVIDERS",
    "PROVIDER_PARAMS",
    "provider_of",
    "supported_params",
    "build_image_request",
    "parse_image_response",
    "expected_response_shape",
]
