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


def _load_account(account_id: Any):
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService

    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        return injector.get(AccountService).get_account(UUID(normalized))
    except Exception:
        logger.warning("加载账号失败 account_id=%s", normalized, exc_info=True)
        return None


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
    )
    args_schema: type[BaseModel] = VideoFinishInput
    account_id: str = ""
    # 会话上下文：产物回填到原对话消息（与其它剪辑工具一致）
    message_id: str = ""
    conversation_id: str = ""

    def _run(
        self,
        knowledge_base_id: str = "",
        plan: dict | None = None,
        name: str = "",
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        account = _load_account(account_id)
        if account is None:
            return json.dumps(
                {"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False
            )
        if not isinstance(plan, dict):
            return json.dumps(
                {"ok": False, "error": "plan 必须是编辑计划对象"}, ensure_ascii=False
            )

        from internal.core.tools.builtin_tools.providers.video_render_tools.local_render_runner import (
            fetch_local_artifact,
            finish_on_local_device,
        )
        from internal.service.video_edit_service import VideoEditError, VideoEditService

        service = VideoEditService()
        try:
            # 服务端只做编排：解析引用、签名素材直链、渲染 ASS 字幕
            finish_payload = service.build_finish_payload(
                account=account,
                knowledge_base_id=str(knowledge_base_id or "").strip(),
                plan=plan,
                name=str(name or "").strip(),
            )
        except VideoEditError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        except ValueError as exc:  # normalize_plan 的可读校验错误
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

        # 目标库是本地库时：先取设备上的本地库根目录，作为 persist_dir 交给 worker，
        # 让产物**落到稳定目录**（worker 的临时工作目录会被清扫，不能作为长期路径）。
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.local_kb_storage_service import resolve_local_kb_root
        from app.http.module import injector as _injector

        persist_dir = ""
        local_device_id = ""
        try:
            target_base = _injector.get(KnowledgeBaseService).get_or_create_render_output_base(account)
            if str(getattr(target_base, "storage_location", "") or "cloud") == "local":
                root_result = resolve_local_kb_root(account_id=account_id)
                if not root_result.get("ok"):
                    return json.dumps(
                        {
                            "ok": False,
                            "error": (
                                f"{root_result.get('error')}。"
                                "（本地知识库的成片保存在你的电脑上，需要桌面客户端在线）"
                            ),
                        },
                        ensure_ascii=False,
                    )
                persist_dir = str(root_result.get("root") or "")
                local_device_id = str(root_result.get("device_id") or "")
        except Exception:  # noqa: BLE001 - 解析失败按云端路径处理
            logger.warning("解析本地库根目录失败（按云端路径处理）", exc_info=True)

        # **本机执行**（与 composition 渲染同通道）：重活不上服务器
        local = finish_on_local_device(
            finish_payload=finish_payload,
            account_id=account_id,
            name=finish_payload["name"],
            persist_dir=persist_dir,
        )
        if not local.get("ok"):
            if local.get("unavailable"):
                return json.dumps(
                    {
                        "ok": False,
                        "error": (
                            f"{local.get('error')}。成片精修是重任务，默认只在你自己的电脑上执行"
                            "（避免占满服务器）；请在电脑上打开桌面客户端后重试，"
                            "或先用 video_trim / video_concat 做轻量剪辑。"
                        ),
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"ok": False, "error": local.get("error") or "本机成片精修失败"},
                ensure_ascii=False,
            )

        # **本地库**（成品库/目标库 storage_location=local）：成片本来就在用户电脑上，
        # 直接登记本机路径——不取回字节、不上传云端（用户要的「存本地不占云端容量」，
        # 大文件也免去一次上传+一次下载）。
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from app.http.module import injector as _injector
        from internal.service.desktop_device_service import DesktopDeviceService

        target_base = None
        try:
            target_base = _injector.get(KnowledgeBaseService).get_or_create_render_output_base(account)
        except Exception:  # noqa: BLE001 - 解析失败按云端路径处理
            logger.warning("解析成品库失败（按云端路径处理）", exc_info=True)
        if target_base is not None and str(getattr(target_base, "storage_location", "") or "cloud") == "local":
            device = None
            try:
                device = _injector.get(DesktopDeviceService).resolve_active_device(account.id)
            except Exception:  # noqa: BLE001
                logger.warning("解析本机设备失败（device_id 留空）", exc_info=True)
            try:
                stored = service.store_local_artifact(
                    account=account,
                    name=finish_payload["name"],
                    base=target_base,
                    device_local_path=str(local.get("path") or ""),
                    device_id=local_device_id or str(getattr(device, "device_id", "") or ""),
                    size_bytes=int(local.get("size_bytes") or 0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("本机成片登记到本地库失败", exc_info=True)
                return json.dumps(
                    {"ok": False, "error": f"成片已在本机生成，但登记到本地库失败：{exc}"},
                    ensure_ascii=False,
                )
            payload = {"ok": True, "document_id": stored.get("document_id")}
            if stored.get("artifact"):
                payload["artifact"] = stored["artifact"]
            payload["message"] = (
                "成片已在你的电脑上完成，并作为**本地文件**登记（未上传云端，不占云端容量）"
            )
            payload["local_path"] = str(local.get("path") or "")
            return json.dumps(payload, ensure_ascii=False)

        fetched = fetch_local_artifact(
            account_id=account_id, artifact_path=str(local.get("path") or "")
        )
        if not fetched.get("ok"):
            return json.dumps(
                {"ok": False, "error": f"取回本机成片失败：{fetched.get('error')}"},
                ensure_ascii=False,
            )
        try:
            stored = service.store_local_artifact(
                account=account, content=fetched["content"], name=finish_payload["name"]
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("本机成片落库失败", exc_info=True)
            return json.dumps(
                {"ok": False, "error": f"成片已在本机生成，但存入成品库失败：{exc}"},
                ensure_ascii=False,
            )

        payload = {"ok": True, "document_id": stored.get("document_id")}
        if stored.get("artifact"):
            payload["artifact"] = stored["artifact"]
        payload["message"] = "成片已在你的电脑上完成并存入成品库"
        return json.dumps(payload, ensure_ascii=False)


def video_finish(**kwargs: Any) -> BaseTool:
    """工厂函数：返回成片精修工具（account_id 必须显式透传）。"""
    return VideoFinishTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )
