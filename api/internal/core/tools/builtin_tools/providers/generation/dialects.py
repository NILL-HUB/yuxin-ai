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


# ---------------------------------------------------------------------------
# 方舟尺寸约束（实测得出的硬边界，见 _ark_safe_size 说明）

#: 方舟对 `size` 的最小面积要求（像素）。实测 1024x768=786432 被拒、
#: 1200x900=1080000 通过，说明边界高于 786432；按官方文案取 921600
#: （=1280x720，恰好是常见 720p 面积）作为下限最稳妥。
ARK_MIN_AREA = 921600


def _ark_safe_size(size: str) -> str:
    """把尺寸收敛到方舟**能接受**的范围；无法判定时原样返回（交给服务端校验）。

    为什么需要：方舟对 `size` 有两个硬约束，违反即 **400 且不进入生成**
    （所以失败耗时只有 0.1~0.2 秒，看起来像"没发出去"）：

    1. ``image area must be at least 921600 pixels``；
    2. 宽高比不能过极端（官方 1:4 ~ 4:1）。

    历史事故（2026-12-03）：模型按"海报"语义随手给了 ``1024x768``，
    面积不足直接 400，而响应体被丢弃，线上只看到"参数不被支持"。

    策略：**只修明显违规的面积**，按原宽高比等比放大到下限之上（保持构图意图），
    而不是硬塞一个标准尺寸——用户/模型选的 4:3、16:9 应该被尊重。
    解析失败（非 ``WxH`` 形式，如 ``2K``）原样返回，交由服务端判断。
    """
    text = str(size or "").strip().lower()
    if not text or "x" not in text:
        return size

    try:
        width_text, height_text = text.split("x", 1)
        width = int(float(width_text.strip()))
        height = int(float(height_text.strip()))
    except (TypeError, ValueError):
        return size
    if width <= 0 or height <= 0:
        return size

    area = width * height
    if area >= ARK_MIN_AREA:
        return size

    # 等比放大到刚好满足面积下限（向上取整，再补到 8 的倍数——多为扩散模型的
    # 常见对齐要求，避免出现奇数尺寸被再次拒绝）。
    scale = (ARK_MIN_AREA / float(area)) ** 0.5
    scaled_w = int(width * scale + 0.999)
    scaled_h = int(height * scale + 0.999)
    scaled_w = ((scaled_w + 7) // 8) * 8
    scaled_h = ((scaled_h + 7) // 8) * 8
    return f"{scaled_w}x{scaled_h}"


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
            body["size"] = _ark_safe_size(size)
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


def extract_error_message(response: Any, *, limit: int = 400) -> str:
    """从失败响应里提取**可归因**的错误信息（单一权威，勿在各工具里各写一套）。

    为什么需要：`requests.raise_for_status()` 抛出的异常只有 "400 Client Error"，
    真正原因在响应体里——各家结构还不一样：

    - OpenAI / 方舟（ark）：``{"error": {"message": ..., "param": ...}}``
    - SiliconFlow：``{"code": ..., "message": ...}`` 或 ``{"error": "..."}``
    - 部分网关直接返回纯文本 / HTML

    历史事故（2026-12-03）：图片生成 400 只记了 "HTTP 400"，线上看到的提示是
    「本次请求的参数不被支持」，但没人知道是哪个参数——实际是方舟的
    "image area must be at least 921600 pixels"。响应体一丢，排障只能靠猜。

    Args:
        response: ``requests.Response``（或任何有 ``text`` / ``json()`` 的对象）
        limit: 返回文本上限，避免整段 HTML 进日志

    Returns:
        一行可读错误信息；无法解析时回退为响应正文片段（去换行）。
    """
    status = getattr(response, "status_code", "")
    text = str(getattr(response, "text", "") or "")

    parsed: Any = None
    try:
        parsed = response.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应走文本兜底
        parsed = None

    message = ""
    if isinstance(parsed, Mapping):
        error = parsed.get("error")
        if isinstance(error, Mapping):
            message = str(error.get("message") or error.get("msg") or "")
            param = str(error.get("param") or error.get("code") or "")
            if param and message:
                message = f"{message}（param={param}）"
            elif param and not message:
                message = f"param={param}"
        elif isinstance(error, str):
            message = error
        if not message:
            message = str(parsed.get("message") or parsed.get("msg") or "")

    if not message:
        # 非 JSON / 无标准字段：用正文，压缩空白便于单行日志
        message = " ".join(text.split())[:limit]

    return message or f"HTTP {status}（响应体为空）"


# ---------------------------------------------------------------------------
# 视频生成（异步任务式：提交 → 轮询 → 取结果）
# ---------------------------------------------------------------------------
#
# 为什么不能复用图片的同步路径（2026-12-02）：
# 视频生成要 1~30 分钟，而工具运行时给内联工具 120s 上限（tool_runtime
# `_DEFAULT_INLINE_TIMEOUT_MS`）。同步等结果**必然超时**，且超时后结果标记
# uncertain、产物丢失。所以视频一律走「提交拿 task_id → 由 beat 分钟级轮询
# 推进」，与既有 `ai_video_job` 链路一致（百炼已在用，这里补方舟/SiliconFlow）。

#: 各家「提交任务」的路径与鉴权形态
#: - ark:        POST {base}/contents/generations/tasks（content[] 富结构）
#: - siliconflow: POST {base}/video/submit（扁平字段 + image_size 方言）
_VIDEO_SUBMIT_PATHS: dict[str, str] = {
    "ark": "/contents/generations/tasks",
    "siliconflow": "/video/submit",
}

#: 各家「查询任务」的路径
_VIDEO_QUERY_PATHS: dict[str, str] = {
    "ark": "/contents/generations/tasks/{task_id}",
    "siliconflow": "/video/status",
}

#: 任务状态 → 统一语义（`pending` / `running` / `succeeded` / `failed` / `expired`）
_STATUS_ALIASES: dict[str, str] = {
    "queued": "pending",
    "pending": "pending",
    "submitted": "pending",
    "waiting": "pending",
    "in_progress": "running",
    "processing": "running",
    "running": "running",
    "succeeded": "succeeded",
    "success": "succeeded",
    "completed": "succeeded",
    "done": "succeeded",
    "failed": "failed",
    "error": "failed",
    "cancelled": "failed",
    "canceled": "failed",
    "expired": "expired",
    "timeout": "expired",
}


def video_submit_path(provider: str) -> str:
    """该 provider 提交视频任务的相对路径（未知 provider 抛错，不猜）。"""
    prov = str(provider or "").lower()
    path = _VIDEO_SUBMIT_PATHS.get(prov)
    if not path:
        raise ValueError(
            f"视频生成暂不支持 provider {prov!r}"
            f"（已支持：{sorted(_VIDEO_SUBMIT_PATHS)}）"
        )
    return path


def build_video_submit_request(
    *,
    provider: str,
    model: str,
    prompt: str,
    image_urls: list[str] | None = None,
    duration: int = 0,
    resolution: str = "",
    ratio: str = "",
    **extra: Any,
) -> dict[str, Any]:
    """按 provider 方言构造「提交视频生成任务」请求体。

    两家的差异是结构级的（不是字段改名）：

    | provider | 结构 |
    |---|---|
    | ark | `content: [{type:text,text}, {type:image_url,image_url:{url},role}]` |
    | siliconflow | `prompt` / `image` 扁平字段 + `image_size` |

    Args:
        provider: ``provider_of()`` 的返回值
        model: 模型名（方舟用 Model ID，如 ``doubao-seedance-2-5-260628``）
        prompt: 画面描述
        image_urls: 首帧 / 参考图
        duration: 时长（秒），0 = 用模型默认
        resolution: 480p / 720p / 1080p / 4k，空 = 默认
        ratio: 16:9 / 9:16 / 1:1 ...，空 = adaptive
        **extra: 专有参数（方舟 generate_audio / watermark / seed / camera_fixed 等）

    Returns:
        可直接 JSON 序列化的请求体。

    Raises:
        ValueError: provider 不支持（不静默回落，避免把 openai 风格发给视频端点）。
    """
    prov = str(provider or "").lower()
    urls = [str(u).strip() for u in (image_urls or []) if str(u).strip()]
    eps = {k: v for k, v in extra.items() if v is not None and v != ""}

    if prov == "ark":
        content: list[dict[str, Any]] = []
        if prompt:
            content.append({"type": "text", "text": prompt})
        for index, url in enumerate(urls):
            item: dict[str, Any] = {"type": "image_url", "image_url": {"url": url}}
            # 方舟的 role 语义（互斥场景）：
            # - 1 张 → 首帧（first_frame，可省略）
            # - 2 张 → 首尾帧（必须显式 first_frame / last_frame）
            # - ≥3 张 → 全模态参考（必须全部 reference_image）
            if len(urls) == 2:
                item["role"] = "first_frame" if index == 0 else "last_frame"
            elif len(urls) > 2:
                item["role"] = "reference_image"
            content.append(item)

        body: dict[str, Any] = {"model": model, "content": content}
        if duration:
            body["duration"] = int(duration)
        if resolution:
            body["resolution"] = str(resolution)
        if ratio:
            body["ratio"] = str(ratio)
        # 方舟专有：只放白名单键，避免把 siliconflow 的 cfg/steps 发过去
        for key in ("generate_audio", "watermark", "seed", "camera_fixed",
                    "omni_reference_task_type", "execution_expires_after"):
            if key in eps:
                body[key] = eps[key]
        return body

    if prov == "siliconflow":
        body = {"model": model, "prompt": prompt}
        if urls:
            body["image"] = urls[0] if len(urls) == 1 else urls
        if duration:
            body["duration"] = int(duration)
        if resolution:
            body["image_size"] = str(resolution)
        if ratio:
            body["aspect_ratio"] = str(ratio)
        for key in ("seed", "negative_prompt"):
            if key in eps:
                body[key] = eps[key]
        return body

    raise ValueError(
        f"视频生成暂不支持 provider {prov!r}（已支持：{sorted(_VIDEO_SUBMIT_PATHS)}）"
    )


def extract_task_id(provider: str, payload: Mapping[str, Any]) -> str:
    """从提交响应里取任务 id（各家字段名不同）。找不到返回空串。"""
    data = payload or {}
    prov = str(provider or "").lower()

    candidates: list[Any] = []
    if prov == "siliconflow":
        inner = data.get("data")
        if isinstance(inner, dict):
            candidates.extend([inner.get("requestId"), inner.get("task_id"), inner.get("id")])
    # 通用：顶层 id / task_id / requestId，以及 data.id 嵌套
    candidates.extend([data.get("id"), data.get("task_id"), data.get("requestId")])
    nested = data.get("data")
    if isinstance(nested, dict):
        candidates.extend([nested.get("id"), nested.get("task_id"), nested.get("requestId")])

    for value in candidates:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def normalize_task_status(payload: Mapping[str, Any]) -> str:
    """把各家状态归一为 ``pending/running/succeeded/failed/expired/unknown``。

    方舟：顶层 ``status``（queued/running/succeeded/failed/expired）
    SiliconFlow：``data.status``（Waiting/InQueue/Generating/Succeed/Failed）
    """
    data = payload or {}
    raw = ""
    inner = data.get("data")
    if isinstance(inner, dict) and inner.get("status") is not None:
        raw = str(inner.get("status"))
    if not raw and data.get("status") is not None:
        raw = str(data.get("status"))
    key = raw.strip().lower()
    if key == "succeed":  # SiliconFlow 用 Succeed（少个 ed）
        return "succeeded"
    if key == "inqueue":
        return "pending"
    if key == "generating":
        return "running"
    return _STATUS_ALIASES.get(key, "unknown")


def parse_video_task_result(provider: str, payload: Mapping[str, Any]) -> list[str]:
    """从任务查询响应里取视频 URL 列表（成功态才调用）。

    - 方舟：``content.video_url``
    - SiliconFlow：``data.results[].url`` / ``data.video_url``
    - AtlasCloud：``outputs[]``
    """
    data = payload or {}
    prov = str(provider or "").lower()
    urls: list[str] = []

    if prov == "ark":
        content = data.get("content")
        if isinstance(content, dict):
            value = content.get("video_url")
            if isinstance(value, str) and value.strip():
                urls.append(value.strip())
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    value = item.get("video_url") or item.get("url")
                    if isinstance(value, str) and value.strip():
                        urls.append(value.strip())

    inner = data.get("data")
    nested = inner if isinstance(inner, dict) else data
    for key in ("video_url", "url", "output_url"):
        value = nested.get(key)
        if isinstance(value, str) and value.strip():
            urls.append(value.strip())
    for key in ("results", "outputs", "videos"):
        items = nested.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str) and item.strip():
                urls.append(item.strip())
            elif isinstance(item, dict):
                for k in ("url", "video_url", "output_url"):
                    value = item.get(k)
                    if isinstance(value, str) and value.strip():
                        urls.append(value.strip())
                        break

    deduped: list[str] = []
    seen: set[str] = set()
    for url in urls:
        if url not in seen:
            seen.add(url)
            deduped.append(url)
    return deduped


def task_error_message(payload: Mapping[str, Any]) -> str:
    """从失败态响应里取可读原因（用户可见，不要只给状态码）。"""
    data = payload or {}
    for holder in (data, data.get("data") if isinstance(data.get("data"), dict) else {}):
        if not isinstance(holder, dict):
            continue
        for key in ("error", "message", "msg", "reason", "failure_reason"):
            value = holder.get(key)
            if isinstance(value, dict):
                detail = value.get("message") or value.get("code") or value.get("type")
                if detail:
                    return str(detail)[:300]
            elif value:
                return str(value)[:300]
    return ""


def video_capabilities(provider: str) -> dict[str, Any]:
    """该 provider 对视频参数的约束（供工具侧提前校验与错误提示）。"""
    prov = str(provider or "").lower()
    if prov == "ark":
        return {
            "resolutions": ("480p", "720p", "1080p", "4k"),
            "ratios": ("16:9", "4:3", "1:1", "3:4", "9:16", "21:9", "adaptive"),
            "max_duration": 30,
            "supports_audio": True,
            "supports_watermark": True,
        }
    if prov == "siliconflow":
        return {
            "resolutions": (),
            "ratios": (),
            "max_duration": 10,
            "supports_audio": False,
            "supports_watermark": False,
        }
    return {
        "resolutions": (),
        "ratios": (),
        "max_duration": 30,
        "supports_audio": False,
        "supports_watermark": False,
    }


__all__ = [
    "PROVIDERS",
    "PROVIDER_PARAMS",
    "provider_of",
    "supported_params",
    "build_image_request",
    "parse_image_response",
    "expected_response_shape",
    # 视频（异步任务式）
    "video_submit_path",
    "build_video_submit_request",
    "extract_task_id",
    "normalize_task_status",
    "parse_video_task_result",
    "task_error_message",
    "video_capabilities",
]
