"""口播视频工具：用**用户自己上传的视频素材** + 文稿生成口播成片（异步）。

与「素材拼接」的区别：不是把多段素材剪在一起，而是让视频里的人按新文稿配音说话。
支持小狐狸（WorkAI，整段 TTS + 单次对口型）与百炼（分段口型）双通道；TTS、字幕、
BGM 与成品入库由 `TalkingVideoService` 编排，完成后在对话中回填可播放成片。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# 口播通道：auto 按已配置凭证选择（小狐狸优先），也可显式指定
_PROVIDERS = ("auto", "workai", "bailian")
_ASPECTS = ("9:16", "16:9", "1:1", "4:3", "3:4")
_RESOLUTIONS = ("720P", "1080P")
_MAX_SCRIPT_CHARS = 800


def _load_task():
    from internal.task.talking_video_tasks import talking_video_generate_task

    return talking_video_generate_task


def _fail(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


class CreateTalkingVideoInput(BaseModel):
    """口播视频输入。"""

    script: str = Field(
        ...,
        description="口播文稿（中文，≤800 字）。系统会按句切成多段分别生成后无缝拼接。",
    )
    source_video: str = Field(
        ...,
        description=(
            "用户视频素材：文件中心 entry_id（必须是**含人物的视频**，不是图片；"
            "建议 5–15 秒、正面半身、光线稳定、人物位移不要过大）。"
            "先让用户把视频上传到文件中心，再用 file_center 的 list 拿到 entry_id。"
        ),
    )
    provider: str = Field(
        "auto",
        description=(
            "生成通道：auto（默认，小狐狸优先，未配置小狐狸时走百炼）/ "
            "workai（小狐狸：整段配音 + 单次对口型，画面跟随素材）/ "
            "bailian（百炼：分段口型，可控制画面比例/分辨率）"
        ),
    )
    voice: str = Field(
        "",
        description=(
            "配音音色，留空用通道默认。小狐狸系统音色：yunxuan（默认男声）/ yunfeng / "
            "yunfei / yunlong / xiaoling / xiaoying / xiaoning / aria / ana / "
            "christopher / tom / guy / jenny / michelle / roger / steffan；"
            "百炼音色：alex（默认）/ anna / bella / benjamin / charles / claire / david / diana"
        ),
    )
    aspect: str = Field("9:16", description="画面比例：9:16（竖屏，默认）/ 16:9 / 1:1")
    resolution: str = Field("720P", description="分辨率：720P（默认，省成本）或 1080P")
    bgm: str = Field("", description="可选：BGM 素材的 entry_id（自动循环并压低混音）")
    with_subtitles: bool = Field(True, description="是否烧录字幕（按语音时间轴精确对齐）")
    ai_label: bool = Field(
        True, description="是否叠加「AI 生成」标识（深度合成合规要求，建议保留）"
    )
    name: str = Field("", description="成品名称，可选")


class CreateTalkingVideoTool(BaseTool):
    """用用户视频素材 + 文稿生成口播视频并存入成品库。"""

    name: str = "create_talking_video"
    description: str = (
        "用**用户自己上传的视频素材**生成口播视频（数字人口型驱动）：把文稿转成配音，让视频里的"
        "人物按新配音说话，自动加字幕、可选 BGM，产物存入成品库并在对话中展示。"
        "适用：用户说「用我上传的视频做个口播」「把这段文案用我的形象念出来」「给我的视频换个配音」。"
        "注意：source_video 必须是文件中心里的**视频** entry_id（不是图片）；生成需数分钟（异步，"
        "完成后自动回填）。若用户要做的是素材裁剪/拼接/加字幕，请改用 video_trim / video_concat / "
        "video_subtitle。"
    )
    args_schema: type[BaseModel] = CreateTalkingVideoInput
    account_id: str = ""
    # 会话上下文：任务完成后据此把成片回填到原消息（与百炼文生视频同一模式）
    message_id: str = ""
    conversation_id: str = ""

    def _run(
        self,
        script: str = "",
        source_video: str = "",
        provider: str = "auto",
        voice: str = "",
        aspect: str = "9:16",
        resolution: str = "720P",
        bgm: str = "",
        with_subtitles: bool = True,
        ai_label: bool = True,
        name: str = "",
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法生成口播视频")

        normalized_script = str(script or "").strip()
        if not normalized_script:
            return _fail("口播文稿（script）不能为空")
        if len(normalized_script) > _MAX_SCRIPT_CHARS:
            return _fail(
                f"文稿过长（{len(normalized_script)} 字），请控制在 {_MAX_SCRIPT_CHARS} 字以内"
            )
        if not str(source_video or "").strip():
            return _fail(
                "请提供用户视频素材（source_video 传文件中心 entry_id，需先上传视频）"
            )
        provider_value = str(provider or "auto").strip().lower()
        if provider_value not in _PROVIDERS:
            return _fail(f"生成通道仅支持 {' / '.join(_PROVIDERS)}")
        voice_value = str(voice or "").strip()
        aspect_value = str(aspect or "9:16").strip()
        if aspect_value not in _ASPECTS:
            return _fail(f"画面比例仅支持 {' / '.join(_ASPECTS)}")
        resolution_value = str(resolution or "720P").strip().upper()
        if resolution_value not in _RESOLUTIONS:
            return _fail("分辨率仅支持 720P 或 1080P")

        # 按秒预扣：异步任务提交前先冻结算力，余额不足直接拒单（防无限白嫖）。
        # 完成后由 Celery 任务按真实 duration_sec 多退少补，失败全额退回。
        from uuid import uuid4

        from internal.service.talking_video_billing_service import precharge

        billing_task_id = str(
            kwargs.get("task_id") or kwargs.get("message_id") or uuid4()
        )
        pre = precharge(account_id, task_id=billing_task_id, script=normalized_script)
        if not pre.get("allowed"):
            return _fail(
                "算力不足：口播视频按秒计费，当前算力不足以支付本次预扣，请充值后重试"
            )

        try:
            async_result = _load_task().delay(
                account_id,
                {
                    "script": normalized_script,
                    "source_entry_id": str(source_video).strip(),
                    "provider": provider_value,
                    "voice": voice_value,
                    "aspect": aspect_value,
                    "resolution": resolution_value,
                    "bgm_entry_id": str(bgm or "").strip(),
                    "with_subtitles": bool(with_subtitles),
                    "ai_label": bool(ai_label),
                    "name": str(name or "").strip(),
                    "message_id": str(
                        kwargs.get("message_id") or self.message_id or ""
                    ),
                    "conversation_id": str(
                        kwargs.get("conversation_id") or self.conversation_id or ""
                    ),
                    "billing_task_id": billing_task_id,
                    "billing_resource_id": str(pre.get("resource_id") or ""),
                    "precharged_credits": int(pre.get("precharged_credits") or 0),
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "口播视频任务提交失败 account_id=%s", account_id, exc_info=True
            )
            return _fail(f"口播任务提交失败：{exc}")

        return json.dumps(
            {
                "ok": True,
                "dispatched": True,
                "task_id": str(getattr(async_result, "id", "")),
                "message": (
                    "口播视频已提交（异步）：系统会分段生成口型视频并合成字幕，数分钟内完成，"
                    "成品自动存入成品库并在对话中展示；失败会给出原因"
                ),
            },
            ensure_ascii=False,
        )

    async def _arun(
        self,
        script: str = "",
        source_video: str = "",
        provider: str = "auto",
        voice: str = "",
        aspect: str = "9:16",
        resolution: str = "720P",
        bgm: str = "",
        with_subtitles: bool = True,
        ai_label: bool = True,
        name: str = "",
        **kwargs: Any,
    ) -> str:
        return self._run(
            script=script,
            source_video=source_video,
            provider=provider,
            voice=voice,
            aspect=aspect,
            resolution=resolution,
            bgm=bgm,
            with_subtitles=with_subtitles,
            ai_label=ai_label,
            name=name,
            **kwargs,
        )


def create_talking_video(**kwargs: Any) -> BaseTool:
    """工厂函数：返回口播视频工具。

    message_id / conversation_id 必须一并透传：任务完成后要据此把成品
    回填到原对话消息（遗漏则对话内成片预览静默失效）。
    """
    return CreateTalkingVideoTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )
