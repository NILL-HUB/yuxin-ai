"""视频作业**通道适配**：把「百炼 CLI」与「HTTP 异步视频供应商」收敛成同一接口。

## 为什么需要（2026-12-02）

`video_generate` 通用工具按场景从模型池选模型，候选可能来自不同供应商：

| 供应商 | 通道 | 提交 | 查询 | 取件 |
|---|---|---|---|---|
| 百炼（通义万相） | `bl` CLI | `bl video generate --async` | `bl video task get` | `bl video download` |
| 火山方舟（Seedance） | HTTP | `POST /contents/generations/tasks` | `GET .../tasks/{id}` | HTTP GET |
| SiliconFlow | HTTP | `POST /video/submit` | `POST /video/status` | HTTP GET |

**关键约束**：视频生成 1~30 分钟，而工具运行时给内联工具 120s 上限
（`tool_runtime._DEFAULT_INLINE_TIMEOUT_MS`）。同步等结果必然超时，且超时后
结果标 uncertain、产物丢失。所以视频一律走「提交拿 task_id → beat 分钟级轮询」。

本模块只提供**HTTP 通道**的提交/查询/下载；百炼已有 `BailianVideoService`
（CLI 封装），本模块不重复实现，只做**按通道分派**，让轮询器
（`bailian_video_tasks._advance_job`）不必关心是哪家。

## 单一权威声明

- 作业表：`ai_video_job`（唯一）
- 轮询器：`bailian_video_tasks.poll_ai_video_jobs`（唯一，beat 每分钟）
- 通道分派：本模块 `query_video_job()` / `download_video_job()`（唯一）
- 供应商 HTTP 方言：`generation/dialects.py`（唯一）

禁止为某个供应商另写一套作业表或轮询循环。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from internal.lib import http_compat as requests

logger = logging.getLogger(__name__)

#: 走 HTTP 异步任务接口的通道（其余视为 CLI 通道，由百炼服务处理）
HTTP_CHANNELS = frozenset({"ark", "siliconflow"})

_MAX_ERROR_TEXT = 300


class VideoJobChannelError(RuntimeError):
    """通道调用失败。消息面向用户可读，**不进重试**（重试会重复提交、重复计费）。"""


def is_http_channel(provider: str) -> bool:
    """该作业通道是否走 HTTP 异步任务接口。"""
    return str(provider or "").strip().lower() in HTTP_CHANNELS


def _resolve_credentials(model: str) -> tuple[str, str]:
    """按模型名从模型池解析 `(base_url, api_key)`。

    为什么按模型名而不是按 provider：`ai_video_job.provider` 存的是**通道**
    （`ark`/`siliconflow`），而模型池里的 provider 是 `VolcanoArk`/`SiliconFlow`；
    模型名在模型池内唯一，用它找凭证最稳，也兼容同一通道下多账号/多 endpoint。
    """
    from internal.service.language_model_service import LanguageModelService

    wanted = str(model or "").strip()
    if not wanted:
        raise VideoJobChannelError("作业缺少模型名，无法解析供应商凭证")

    try:
        candidates = LanguageModelService.list_provider_credentials("video_generation")
    except Exception as exc:  # noqa: BLE001
        raise VideoJobChannelError(f"读取视频模型凭证失败：{exc}") from exc

    for creds in candidates or []:
        if str(creds.get("model") or "").strip() != wanted:
            continue
        base_url = str(creds.get("base_url") or "").rstrip("/")
        api_key = str(creds.get("api_key") or "")
        if base_url and api_key:
            return base_url, api_key
        raise VideoJobChannelError(
            f"模型 {wanted} 的凭证不完整（缺少 base_url 或 api_key），"
            "请在管理后台「模型池」补全"
        )

    raise VideoJobChannelError(
        f"模型 {wanted} 已不在可用的视频模型池中（可能被停用或删除），"
        "作业无法继续查询；请重新发起生成或在后台恢复该模型"
    )


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _error_text(response: Any) -> str:
    """提取可读错误（供应商返回结构不一，尽力取 message/code）。"""
    try:
        payload = response.json()
    except Exception:
        return str(getattr(response, "text", "") or "")[:_MAX_ERROR_TEXT]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            detail = error.get("message") or error.get("code") or error.get("type")
            if detail:
                return str(detail)[:_MAX_ERROR_TEXT]
        elif error:
            return str(error)[:_MAX_ERROR_TEXT]
        for key in ("message", "msg", "detail"):
            value = payload.get(key)
            if value:
                return str(value)[:_MAX_ERROR_TEXT]
    return str(getattr(response, "text", "") or "")[:_MAX_ERROR_TEXT]


def submit_http_video_task(
    *,
    provider: str,
    model: str,
    prompt: str,
    image_urls: list[str] | None = None,
    duration: int = 0,
    resolution: str = "",
    ratio: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, str]:
    """提交 HTTP 通道视频任务，返回 ``{task_id, model, provider}``（秒级，不等待出片）。"""
    from internal.core.tools.builtin_tools.providers.generation import dialects

    channel = str(provider or "").strip().lower()
    if not is_http_channel(channel):
        raise VideoJobChannelError(f"通道 {channel!r} 不是 HTTP 视频通道")

    base_url, api_key = _resolve_credentials(model)
    body = dialects.build_video_submit_request(
        provider=channel,
        model=model,
        prompt=prompt,
        image_urls=image_urls or [],
        duration=duration,
        resolution=resolution,
        ratio=ratio,
        **(extra or {}),
    )
    url = f"{base_url}{dialects.video_submit_path(channel)}"

    try:
        response = requests.post(url, headers=_headers(api_key), json=body, timeout=120)
    except Exception as exc:  # noqa: BLE001
        raise VideoJobChannelError(f"提交视频任务失败（网络）：{exc}") from exc

    if response.status_code >= 400:
        raise VideoJobChannelError(
            f"提交视频任务失败：HTTP {response.status_code} - {_error_text(response)}"
        )

    try:
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise VideoJobChannelError("提交视频任务失败：响应不是有效 JSON") from exc

    task_id = dialects.extract_task_id(channel, payload)
    if not task_id:
        raise VideoJobChannelError(
            "提交视频任务失败：响应里没有任务 id"
            f"（返回字段：{sorted(payload.keys())[:8] if isinstance(payload, dict) else type(payload)}）"
        )

    logger.info(
        "视频任务已提交 channel=%s model=%s task_id=%s", channel, model, task_id
    )
    return {"task_id": task_id, "model": model, "provider": channel}


def query_http_video_job(*, provider: str, model: str, task_id: str) -> dict[str, Any]:
    """查询 HTTP 通道视频任务状态（秒级）。

    Returns:
        ``{status, video_url, message, raw}``；status 归一为
        ``pending/running/succeeded/failed/expired/unknown``。
    """
    from internal.core.tools.builtin_tools.providers.generation import dialects

    channel = str(provider or "").strip().lower()
    if not is_http_channel(channel):
        raise VideoJobChannelError(f"通道 {channel!r} 不是 HTTP 视频通道")

    base_url, api_key = _resolve_credentials(model)
    template = dialects._VIDEO_QUERY_PATHS.get(channel, "")
    if not template:
        raise VideoJobChannelError(f"通道 {channel!r} 没有查询路径配置")

    if channel == "siliconflow":
        url = f"{base_url}{template}"
        response = requests.post(
            url,
            headers=_headers(api_key),
            json={"task_id": task_id},
            timeout=60,
        )
    else:
        url = f"{base_url}{template.format(task_id=task_id)}"
        response = requests.get(url, headers=_headers(api_key), timeout=60)

    if response.status_code >= 400:
        raise VideoJobChannelError(
            f"查询视频任务失败：HTTP {response.status_code} - {_error_text(response)}"
        )

    try:
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise VideoJobChannelError("查询视频任务失败：响应不是有效 JSON") from exc

    status = dialects.normalize_task_status(payload)
    urls = dialects.parse_video_task_result(channel, payload) if status == "succeeded" else []
    return {
        "status": status,
        "video_url": urls[0] if urls else "",
        "video_urls": urls,
        "message": dialects.task_error_message(payload) if status in {"failed", "expired"} else "",
        "raw": payload,
    }


def download_video_url(video_url: str, dest: str | Path) -> Path:
    """把成品视频下载到本地（仅在**已确认成功**后调用）。"""
    url = str(video_url or "").strip()
    if not url:
        raise VideoJobChannelError("缺少视频地址，无法下载成品")

    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with requests.get(url, stream=True, timeout=900) as response:
            if response.status_code >= 400:
                raise VideoJobChannelError(
                    f"下载视频失败：HTTP {response.status_code}"
                )
            with target.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        handle.write(chunk)
    except VideoJobChannelError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VideoJobChannelError(f"下载视频失败：{exc}") from exc

    if not target.exists() or target.stat().st_size < 1024:
        raise VideoJobChannelError("下载视频失败：产物为空或过小")
    return target


__all__ = [
    "HTTP_CHANNELS",
    "VideoJobChannelError",
    "is_http_channel",
    "submit_http_video_task",
    "query_http_video_job",
    "download_video_url",
]
