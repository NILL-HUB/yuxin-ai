"""video_finish 工具（成片精修：编辑计划 → 一次编码出合格成片）。

为什么需要：`video_concat` 只是「原样拼接」，实测交付的成片不可发布——
首帧虚焦、尾帧无收束、段间响度差 30dB、字幕两侧被裁、无 BGM/调色/变速/防抖。
本工具把小钰写的**编辑计划**（掐头去尾/变速/调色/防抖/转场/字幕/混音）交给
确定性引擎一次编码完成，与 `render_video`（composition）同一哲学：
**模型只写结构化计划，不拼 ffmpeg 命令**。

成片规范（写进描述，模型每次考虑本工具都会读到）：
- 掐头去尾：每段取「画面稳定、动作完整」的 2–5 秒，首帧不虚焦、尾帧有收束
- 转场 0.3–0.5s；整片 20–40 秒（视频号/小红书）
- 字幕 ≤14 字/行（工具按输出尺寸自动设置安全区与自动换行，不会出框）
- 音频：整轨 -14 LUFS；BGM -18dB 且默认 ducking（原声出现自动压低）
- 调色：同片统一用一个预设（warm_soft / clean_cool / vivid / none）
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class VideoFinishInput(BaseModel):
    """成片精修的输入模型。"""

    knowledge_base_id: str = Field(
        ..., description="素材所在知识库（名称或 UUID；可被 plan 内逐项覆盖）"
    )
    plan: dict = Field(
        ...,
        description=(
            "编辑计划：{clips:[{document_id,in_sec,out_sec,speed,stabilize,denoise,grade}],"
            " transitions:{type,duration_sec},"
            " overlays:[{document_id,start,end,width,anchor,margin,opacity}]"
            "（画中画/贴纸层；anchor 取 top_left/top_right/bottom_left/bottom_right/center）,"
            " audio:{loudness_lufs,denoise,highpass_hz,bgm:{document_id,gain_db,duck,loop,in_sec,fade_out_sec}},"
            " subtitles:{cues:[{start,end,text,role}],safe_area}"
            "（role=title 的条目渲染为开场大标题，其余为底部字幕）,"
            " output:{width,height,fps,name}}"
        ),
    )
    name: str = Field("", description="成品名称，可选（默认取 plan.output.name）")
    force: bool = Field(
        default=False,
        description=(
            "确认再次出片。本工具在同一会话第 2 次及以后调用时默认拦截（返回警告），"
            "要求先走草稿迭代（video_edit_draft 调整已有草稿）而不是重新剪整条。"
            "确实需要另一条**不同的**成片时传 true。"
        ),
    )


class VideoFinishTool(BaseTool):
    """按编辑计划精修出片（掐头去尾/降噪/响度归一/调色/转场/防抖/变速/安全区字幕/BGM 混音）。"""

    name: str = "video_finish"
    description: str = (
        "成片精修：按编辑计划把多段素材剪成一条**可发布**的短视频，一次编码完成"
        "掐头去尾、变速、调色、防抖、转场、降噪、段间响度对齐（-14 LUFS）、"
        "BGM 混音（含原声侧链压低）与安全区字幕，产物存入成品库。"
        "计划里只写「用哪段、取哪几秒、什么风格」，不要写 ffmpeg 命令。"
        "成片规范：每段 2–5 秒且首尾干净；转场 0.3–0.5 秒；字幕每行 ≤14 字；"
        "全片统一调色预设；BGM 默认 -18dB + ducking；整片 20–40 秒。"
        "**合格成片还应包含**：① 开场 3 秒内的大标题（subtitles.cues 里给该条加 role=title，"
        "顶部大字带底框）；② BGM（用户没说不要就必须有；可用 video_asset_clean 从素材抽音频）；"
        "③ 需要贴纸/画中画/表情包时用 overlays 叠加（anchor 指定位置、width 指定宽度、"
        "start/end 指定出现时间窗）。"
        "**剪辑流程纪律**：先建草稿（video_create_draft）→ 调整草稿（video_edit_draft，"
        "可反复改）→ 用户确认后才出片。不要把本工具当试剪手段——同一会话出第 2 条成片"
        "会被拦截，引导改草稿。"
    )
    args_schema: type[BaseModel] = VideoFinishInput
    account_id: str = ""
    # 会话上下文：产物回填到原对话消息（与其它剪辑工具一致）
    message_id: str = ""
    conversation_id: str = ""
    # 主 run 的停止令牌（FunctionCallAgent 注入）：用户已终止就不再白跑一次渲染
    cancel_token: Any = None

    def _run(
        self,
        knowledge_base_id: str = "",
        plan: dict | None = None,
        name: str = "",
        force: bool = False,
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            _load_account,
        )

        account, account_err = _load_account(account_id)
        if account_err is not None:
            return account_err
        token = getattr(self, "cancel_token", None)
        if token is not None:
            try:
                if token.is_cancelled():
                    return json.dumps(
                        {
                            "ok": False,
                            "cancelled": True,
                            "error": "已按用户请求停止（未启动渲染）",
                        },
                        ensure_ascii=False,
                    )
            except Exception:  # noqa: BLE001 - 令牌异常不阻断正常出片
                logger.debug("读取停止令牌失败（继续出片）", exc_info=True)
        if not isinstance(plan, dict):
            return json.dumps(
                {"ok": False, "error": "plan 必须是编辑计划对象"}, ensure_ascii=False
            )

        # 出片守卫：剪辑迭代必须走「改草稿」，不是每轮重新剪一条导出一条。
        # 实测（2026-11-22 会话 5aa4cd6d）：模型把 video_finish 当试剪手段，
        # 9 次出片塞进知识库 12 条近似成片，烧了 2 小时。第 2 次起默认拦截，
        # 引导改草稿；确实要另一条不同的成片时传 force=true。
        conversation_id = str(self.conversation_id or kwargs.get("conversation_id") or "").strip()
        if conversation_id and not force:
            try:
                from app.http.module import injector
                from pkg.sqlalchemy import SQLAlchemy
                from sqlalchemy import text as _text

                db = injector.get(SQLAlchemy)
                prior = int(
                    db.session.execute(
                        _text(
                            "select count(*) from message_agent_thought t"
                            " join message m on m.id = t.message_id"
                            " where m.conversation_id = :c and t.tool = 'video_finish'"
                        ),
                        {"c": conversation_id},
                    ).scalar()
                    or 0
                )
            except Exception:  # noqa: BLE001 - 守卫失败不阻断正常出片
                logger.warning("出片守卫查询失败（放行本次调用）", exc_info=True)
                prior = 0
            if prior >= 1:
                return json.dumps(
                    {
                        "ok": False,
                        "blocked_by": "finish_guard",
                        "error": (
                            f"本会话已经出过 {prior} 条成片。剪辑调整请走草稿迭代："
                            "用 video_create_draft / video_edit_draft 在已有草稿上改"
                            "（改段落取舍、字幕、BGM、时长），确认后再用"
                            " video_render_draft 渲染同一草稿。不要每轮重新剪一条新成片"
                            "——那只会烧钱和往知识库塞近似产物。"
                            "如果你确实要出另一条**内容不同**的成片，传 force=true。"
                        ),
                        "prior_finish_count": prior,
                    },
                    ensure_ascii=False,
                )

        from internal.service.video_edit_service import VideoEditService

        # 渲染编排收敛在 VideoEditService.render_finish_plan（与出片草稿链共用，单一权威）
        result = VideoEditService().render_finish_plan(
            account=account,
            knowledge_base_id=str(knowledge_base_id or "").strip(),
            plan=plan,
            name=str(name or "").strip(),
        )
        return json.dumps(result, ensure_ascii=False)


def video_finish(**kwargs: Any) -> BaseTool:
    """工厂函数：返回成片精修工具（account_id 必须显式透传）。"""
    return VideoFinishTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )
