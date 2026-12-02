"""通用视频生成工具（按能力场景从模型池选模型，**异步提交**）。

## 为什么必须异步（2026-12-02 修复）

上一版把提交与出片放在同一个 HTTP 请求里同步等待。视频生成要 1~30 分钟，
而工具运行时给内联工具 **120s 上限**（`tool_runtime._DEFAULT_INLINE_TIMEOUT_MS`）——
同步路径**必然超时**，且超时后结果标 `uncertain`、产物彻底丢失。

现在改为「提交拿 task_id → 落 `ai_video_job` → beat 每分钟轮询推进」，
与既有百炼视频链路**同一张作业表、同一个轮询器**：
- 提交任务：`submit_video_job_task`（按通道分派：bailian CLI / ark / siliconflow）
- 轮询推进：`poll_ai_video_jobs`（已支持多通道）
- 出片回填：成功后下载 → 成品库 → 回填原对话消息（用户无需去成品库翻）

## 场景（模型池 `scene:*` 标签）

| scene | 用户意图 |
|---|---|
| `text_to_video` | 文生视频（只给描述） |
| `image_to_video` | 图生视频（首帧/首尾帧） |
| `video_reference` | 多素材参考生视频（图/视频/音频参考） |

模型选择走 `generation/scene_router.py`；请求方言走 `generation/dialects.py`。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from internal.exception import FailException
from internal.lib.helper import add_attribute

from ..generation import dialects, scene_router

logger = logging.getLogger(__name__)


class VideoGenerateArgsSchema(BaseModel):
    """通用视频生成参数。"""

    scene: str = Field(
        default="text_to_video",
        description=(
            "生成场景：\n"
            "- text_to_video：文生视频（默认，只给描述）\n"
            "- image_to_video：图生视频（给 1 张首帧图；给 2 张则按首尾帧）\n"
            "- video_reference：多素材参考生视频（给多张参考图）"
        ),
    )
    prompt: str = Field(
        description="画面描述（镜头、动作、风格、对白越具体越好；有对白请放双引号内）"
    )
    image_urls: list[str] = Field(
        default_factory=list,
        description="参考图/首帧 URL（图生视频必填；多素材参考生成传多张）",
    )
    duration: int = Field(default=0, description="视频时长（秒）；留 0 用模型默认（通常 5 秒）")
    resolution: str = Field(
        default="", description="分辨率：480p / 720p / 1080p / 4k；留空用模型默认（720p）"
    )
    ratio: str = Field(
        default="", description="画面比例：16:9 / 9:16 / 1:1 / 4:3 / 3:4 / 21:9；留空自适应"
    )
    name: str = Field(default="", description="成品名称（可选，留空自动命名）")
    extra_params: str = Field(
        default="",
        description=(
            '模型专有参数（JSON 字符串，如 {"generate_audio":true,"watermark":false,"seed":42}）。'
            "不适用于当前模型的会自动忽略。留空即可。"
        ),
    )


def _parse_extra(raw: Any) -> dict[str, Any]:
    """把 ``extra_params`` 归一为 dict（YAML 只允许 string 类型）。"""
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


def _pick_channel(candidates: list[dict[str, str]]) -> tuple[str, dict[str, str]]:
    """从场景候选里挑出**第一个可提交**的通道与凭证。

    候选已按模型池 priority 排序；这里只做「通道能否提交」的判定：
    视频并非所有 provider 都接入了异步接口，未接入的跳过而非报错
    （否则一个未接通道的模型排在最前会让整个场景不可用）。
    """
    for creds in candidates:
        provider = dialects.provider_of(
            creds.get("base_url", ""), creds.get("provider", "")
        )
        if provider == "ark":
            channel = "ark"
        elif provider == "siliconflow":
            channel = "siliconflow"
        else:
            # AtlasCloud / Stability 等：视频异步通道尚未接入（专用工具仍可用）
            logger.info(
                "video_generate: 跳过未接入视频异步通道的 provider=%s model=%s",
                provider, creds.get("model"),
            )
            continue
        return channel, creds
    raise FailException(
        "没有可用于自动生成的视频模型（候选里没有已接入异步通道的供应商）。"
        "请在管理后台「模型池」启用火山方舟 Seedance 或 SiliconFlow 视频模型；"
        "若要使用 AtlasCloud 等专用模型，请改用对应的专用视频工具。"
    )


def _submit(
    *,
    scene: str,
    prompt: str,
    image_urls: list[str],
    duration: int,
    resolution: str,
    ratio: str,
    name: str,
    extra: dict[str, Any],
    account_id: Any,
    message_id: str,
    conversation_id: str,
) -> str:
    """按场景选模型 → 派发提交任务 → 立即返回任务号（秒级）。"""
    from app.http.celery_app import celery_app

    candidates = scene_router.resolve_candidates("video_generation", scene)
    channel, creds = _pick_channel(candidates)
    model = str(creds.get("model") or "").strip()
    if not model:
        raise FailException("视频模型候选缺少模型名，请在管理后台检查模型池配置")

    sent = celery_app.send_task(
        "internal.task.bailian_video_tasks.submit_video_job_task",
        kwargs={
            "channel": channel,
            "model": model,
            "prompt": prompt,
            "image_urls": image_urls,
            "duration": int(duration or 0),
            "resolution": resolution,
            "ratio": ratio,
            "extra": extra,
            "account_id": str(account_id or ""),
            "name": name,
            "message_id": str(message_id or ""),
            "conversation_id": str(conversation_id or ""),
        },
        queue="celery",
    )
    job_task_id = str(getattr(sent, "id", "") or "")
    if not job_task_id:
        raise FailException("视频生成任务派发失败（消息队列未确认），请稍后重试")

    payload = {
        "ok": True,
        "dispatched": True,
        "scene": scene,
        "channel": channel,
        "task_id": job_task_id,
        "message": (
            f"视频生成已提交（场景：{scene}）。视频需要几分钟到半小时出片，"
            "完成后会自动存入成品库并显示在对话里；失败也会在这里给出原因。"
        ),
    }
    return json.dumps(payload, ensure_ascii=False)


@add_attribute("args_schema", VideoGenerateArgsSchema)
def video_generate(**kwargs: Any) -> Tool:
    """通用视频生成工具（按 scene 自动选模型，异步出片）。

    **上下文必须从工厂 kwargs 捕获**（2026-12-02 修正）：`account_id` /
    `message_id` / `conversation_id` 由 `build_builtin_tool` 在**实例化时**注入，
    而 `_run` 的 `**inner` 只收到**工具调用参数**——早前从 `inner` 里取
    `account_id` 恒为空，表现为「每次生成都报缺少账号」。
    """
    # 工厂期上下文（实例化时注入，调用期不可得）
    factory_account = str(kwargs.get("account_id") or kwargs.get("requester") or "").strip()
    factory_message_id = str(kwargs.get("message_id") or "").strip()
    factory_conversation_id = str(kwargs.get("conversation_id") or "").strip()

    def _run(
        prompt: str,
        scene: str = "text_to_video",
        image_urls: list[str] | None = None,
        duration: int = 0,
        resolution: str = "",
        ratio: str = "",
        name: str = "",
        extra_params: str | dict[str, Any] | None = None,
        **inner: Any,
    ) -> str:
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            raise FailException("视频生成失败：prompt 不能为空")

        normalized_scene = scene_router.normalize_scene("video_generation", scene)
        urls = [str(u).strip() for u in (image_urls or []) if str(u).strip()]
        if normalized_scene == "image_to_video" and not urls:
            raise FailException(
                "场景「image_to_video」需要参考图：请在 image_urls 里传首帧图片地址"
            )
        if normalized_scene == "video_reference" and len(urls) < 2:
            raise FailException(
                "场景「video_reference」是多素材参考生成：请在 image_urls 里传至少 2 张参考图"
            )

        resolution_value = str(resolution or "").strip().lower()
        duration_value = int(duration or 0)
        if duration_value < 0 or duration_value > 30:
            raise FailException("视频时长需在 0-30 秒之间（0 表示用模型默认）")

        account_id = factory_account or str(
            inner.get("account_id") or inner.get("requester") or ""
        ).strip()
        if not account_id:
            raise FailException("缺少当前账号信息，无法生成视频")

        return _submit(
            scene=normalized_scene,
            prompt=normalized_prompt,
            image_urls=urls,
            duration=duration_value,
            resolution=resolution_value,
            ratio=str(ratio or "").strip(),
            name=str(name or "").strip(),
            extra=_parse_extra(extra_params),
            account_id=account_id,
            message_id=factory_message_id or str(inner.get("message_id") or ""),
            conversation_id=factory_conversation_id
            or str(inner.get("conversation_id") or ""),
        )

    return StructuredTool.from_function(
        func=_run,
        name="video_generate",
        description=(
            "生成视频（自动选择最合适的模型，异步出片）。\n"
            "scene 决定用途：text_to_video（文生视频，默认）/ image_to_video（图生视频，给首帧）"
            "/ video_reference（多素材参考生成，给多张参考图）。\n"
            "调用后立即返回任务号，几分钟到半小时出片，完成后自动入库并显示在对话里——"
            "不要重复调用等待结果。\n"
            "模型专有参数放 extra_params（JSON 字符串），不适用的会自动忽略。"
        ),
        args_schema=VideoGenerateArgsSchema,
    )


__all__ = ["video_generate", "VideoGenerateArgsSchema"]
