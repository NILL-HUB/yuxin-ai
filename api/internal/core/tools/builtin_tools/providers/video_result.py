"""视频类工具的统一产物回传信封（与 `image_result.build_image_result` 同约定）。

**为什么需要**：atlascloud 视频工具此前返回**纯文本行**（"✓ 成功生成视频 / 视频 1: URL: …"），
既不满足前端「JSON + ok=true + artifacts」的产物约定（用户看不到视频卡片），
也没有持久化记录 id（`file_id`）——产物无法进文件中心、更无法被后续引用
（如建档入知识库后当剪辑素材）。本模块是该约定的唯一构造入口，视频类工具一律走这里。
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


def build_video_result(
    videos: list[dict[str, Any]],
    *,
    model: str = "",
    message: str = "",
    extra: dict[str, Any] | None = None,
    error: str = "",
) -> str:
    """构造视频类工具的返回值（统一 JSON 信封）。

    Args:
        videos: 已持久化的视频，每项至少含 `url`，可选 `id` / `name` / `mime_type` / `extension`
        model: 模型标识（如 `bytedance/seedance-2.0/text-to-video`），仅作展示与排障
        message: 给用户/模型的可读结论
        extra: 额外字段（时长、尺寸等），平铺进返回体
        error: 失败原因；非空时返回 `ok=false`
    """
    if error:
        payload: dict[str, Any] = {"ok": False, "error": error}
        if model:
            payload["model"] = model
        return json.dumps(payload, ensure_ascii=False)

    artifacts: list[dict[str, Any]] = []
    for index, video in enumerate(videos or [], start=1):
        url = str((video or {}).get("url") or "").strip()
        if not url:
            logger.warning("视频产物缺少 url，已跳过回传（第 %s 个）", index)
            continue
        artifact: dict[str, Any] = {
            "name": str((video or {}).get("name") or "").strip() or f"video-{index}.mp4",
            "url": url,
        }
        for key in ("id", "size", "mime_type", "extension"):
            value = (video or {}).get(key)
            if value not in (None, "", 0):
                artifact[key] = value
        artifacts.append(artifact)

    if not artifacts:
        return json.dumps(
            {"ok": False, "error": error or "视频生成完成但没有可用的视频地址"},
            ensure_ascii=False,
        )

    payload = {
        "ok": True,
        "model": model,
        "count": len(artifacts),
        "message": message or f"已生成 {len(artifacts)} 个视频，可直接查看或下载。",
        "artifacts": artifacts,
    }
    if len(artifacts) == 1:
        payload["artifact"] = artifacts[0]
    if extra:
        payload.update({key: value for key, value in extra.items() if value is not None})
    return json.dumps(payload, ensure_ascii=False)


__all__ = ["build_video_result"]
