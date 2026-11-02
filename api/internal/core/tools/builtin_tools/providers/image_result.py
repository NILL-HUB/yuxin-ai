"""图片类工具的统一产物回传信封。

**为什么需要**：图片生成/编辑工具此前各写一套返回值——有的只回「✓ 成功编辑图像」，
有的把 URL 拼成多行文本。前端只认「JSON 且 ok=true 且带 artifact/artifacts」的产物约定
（见 `internal/lib/helper.py::_extract_artifacts_from_observation`），于是图片虽然生成成功、
也持久化到了 COS，**用户侧却看不到图**（只有一段文字/链接，没有图片卡片，也无法进文件中心）。

本模块是该约定的**唯一构造入口**：图片类工具把已持久化的图片传进来，得到统一的 JSON 字符串。
新工具一律走这里，不要再各写返回值（否则「图片回传」会再次分叉）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


def build_image_result(
    images: list[dict[str, Any]],
    *,
    model: str = "",
    message: str = "",
    extra: dict[str, Any] | None = None,
    error: str = "",
) -> str:
    """构造图片类工具的返回值（统一 JSON 信封）。

    Args:
        images: 已持久化的图片，每项至少含 `url`，可选 `name` / `size` / `mime_type` / `extension`
        model: 模型标识（仅记日志，**不进入返回体**——用户面保持黑盒）
        message: 给用户/模型的可读结论（缺省时按图片数生成）
        extra: 额外字段（耗时、种子等），平铺进返回体
        error: 失败原因；非空时返回 `ok=false`（不构造 artifacts）
    """
    if model:
        logger.debug("图片生成结果 model=%s", model)
    if error:
        payload: dict[str, Any] = {"ok": False, "error": error}
        return json.dumps(payload, ensure_ascii=False)

    artifacts: list[dict[str, Any]] = []
    for index, image in enumerate(images or [], start=1):
        url = str((image or {}).get("url") or "").strip()
        if not url:
            logger.warning("图片产物缺少 url，已跳过回传（第 %s 张）", index)
            continue
        artifact: dict[str, Any] = {
            "name": str((image or {}).get("name") or "").strip() or f"image-{index}.png",
            "url": url,
        }
        for key in ("id", "size", "mime_type", "extension"):
            value = (image or {}).get(key)
            if value not in (None, "", 0):
                artifact[key] = value
        artifacts.append(artifact)

    if not artifacts:
        return json.dumps(
            {"ok": False, "error": error or "图片生成完成但没有可用的图片地址"},
            ensure_ascii=False,
        )

    payload = {
        "ok": True,
        "count": len(artifacts),
        "message": message or f"已生成 {len(artifacts)} 张图片，可直接查看或下载。",
        "artifacts": artifacts,
    }
    # 单图场景同时给 artifact（既有约定优先读 artifact，双写保证两条提取路径都能命中）
    if len(artifacts) == 1:
        payload["artifact"] = artifacts[0]
    if extra:
        payload.update({key: value for key, value in extra.items() if value is not None})
    return json.dumps(payload, ensure_ascii=False)


def persist_and_build_result(
    image_urls: list[str],
    *,
    source: str,
    model: str = "",
    message: str = "",
    account_id: Any = None,
    extra: dict[str, Any] | None = None,
    error: str = "",
) -> str:
    """先逐张持久化（统一走 generated_asset_persistence）再构造回传信封。

    产物必须带 `id`（UploadFile 主键）：小钰要把它建档入知识库当画中画/贴纸素材，
    而 `upload_to_knowledge_base` 只认 file_id——丢 id 会让「生成的图用不上」。
    """
    from internal.core.backend_privacy import neutral_asset_source

    from .generated_asset_persistence import persist_remote_image

    fallback_prefix = neutral_asset_source(source, "image")
    persisted: list[dict[str, Any]] = []
    for index, raw_url in enumerate(image_urls or [], start=1):
        url = str(raw_url or "").strip()
        if not url:
            continue
        try:
            asset = persist_remote_image(url, source=source, account_id=account_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("图片持久化失败（第 %s 张），回退原始地址: %s", index, exc)
            asset = {"url": url, "name": f"{fallback_prefix}-{index}.png"}
        item: dict[str, Any] = {
            "url": str(asset.get("url") or url),
            "name": str(asset.get("name") or f"{fallback_prefix}-{index}.png"),
        }
        if asset.get("id"):
            item["id"] = str(asset["id"])
        for key in ("mime_type", "extension"):
            if asset.get(key):
                item[key] = asset[key]
        persisted.append(item)
    return build_image_result(
        persisted, model=model, message=message, extra=extra, error=error
    )
