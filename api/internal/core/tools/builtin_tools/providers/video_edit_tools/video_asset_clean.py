"""video_asset_clean 工具（素材加工：去水印 / 提清晰度 / 抽音频）。

为什么需要（用户原话）：「网上找到的素材需要去水印，然后提升清晰度」，
「音频也需要根据视频长度进行选择性片段裁剪使用」（音频侧由 video_finish 的 BGM
按成片长度裁剪/循环，本工具负责**把音频从素材里取出来**）。

执行位置：与成片精修同通道——**在用户电脑上跑**。放大与去水印都要重编码整条素材
（分钟级、吃 CPU），属重任务，一律外部化到用户设备；服务端只解析引用与签名直链。

分工纪律（写进描述，模型每次都会读到）：
- 水印在画面**内部** → 用 delogo（需要大致坐标，可先抽帧/视觉分析定位）；
- 水印**贴边** → 用 crop 裁掉边条（delogo 不能抹贴边水印，工具会直接报可读错误）；
- 提清晰度 = 放大（lanczos）+ 锐化；不放大时只做锐化（更省时间）。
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


def _load_knowledge_base(account: Any, kb_ref: str):
    """把知识库引用（名称或 UUID）解析成 KnowledgeBase 模型（产物落库目标）。"""
    from uuid import UUID

    from app.http.module import injector
    from internal.service.knowledge_base_service import KnowledgeBaseService

    service = injector.get(KnowledgeBaseService)
    kb_uuid = service.resolve_knowledge_base_ref(account, str(kb_ref or "").strip())
    return service.get_user_content_base(UUID(str(kb_uuid)), account)


class VideoAssetCleanInput(BaseModel):
    """素材加工的输入模型。"""

    knowledge_base_id: str = Field(..., description="素材所在知识库（名称或 UUID）")
    document_id: str = Field(..., description="要加工的素材（文件名或 UUID）")
    ops: str = Field(
        "{}",
        description=(
            '加工计划 JSON 字符串，例如 {"crop":{"bottom":120},"delogo":[{"x":20,"y":40,"w":260,"h":90}],'
            '"width":1080,"height":1920,"sharpen":true}。'
            "crop 四边裁切（贴边水印用它）；delogo 抹除画面内水印（坐标以裁切后画面为准，不能贴边）；"
            "width/height 放大目标尺寸或 scale 放大倍率（二选一，lanczos）；sharpen 默认 true"
        ),
    )
    extract_audio: bool = Field(
        False, description="同时抽取音频（48kHz m4a），产出可直接当 BGM 用"
    )
    target_knowledge_base_id: str = Field(
        "", description="产物落哪个知识库（名称或 UUID）；默认与素材同库"
    )
    name: str = Field("", description="产物名称，可选（默认取原素材名 + 后缀）")


class VideoAssetCleanTool(BaseTool):
    """素材加工：去水印（delogo/crop）+ 提清晰度（lanczos 放大 + 锐化）+ 抽音频。"""

    name: str = "video_asset_clean"
    description: str = (
        "素材加工（**在你自己的电脑上执行**，重任务不占服务器）：去水印、提升清晰度、抽取音频。"
        "去水印两条路——水印在画面内部用 delogo（给大致坐标），水印贴边用 crop 裁边；"
        "提清晰度是 lanczos 放大 + 锐化（不放大则只锐化）；extract_audio 会把音频单独抽出来"
        "（48kHz），供成片当 BGM 使用。加工后的素材存入指定知识库（默认与素材同库）。"
    )
    args_schema: type[BaseModel] = VideoAssetCleanInput
    account_id: str = ""
    message_id: str = ""
    conversation_id: str = ""

    def _run(
        self,
        knowledge_base_id: str = "",
        document_id: str = "",
        ops: str = "{}",
        extract_audio: bool = False,
        target_knowledge_base_id: str = "",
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

        try:
            ops_payload = json.loads(ops) if isinstance(ops, str) and ops.strip() else (ops or {})
        except (TypeError, ValueError) as exc:
            return json.dumps(
                {"ok": False, "error": f"ops 不是合法 JSON：{exc}"}, ensure_ascii=False
            )
        if not isinstance(ops_payload, dict):
            return json.dumps(
                {"ok": False, "error": "ops 必须是对象（见工具描述）"}, ensure_ascii=False
            )

        from internal.core.tools.builtin_tools.providers.video_render_tools.local_render_runner import (
            clean_on_local_device,
            fetch_local_artifact,
        )
        from internal.service.video_edit_service import VideoEditError, VideoEditService

        service = VideoEditService()
        try:
            clean_payload = service.build_clean_payload(
                account=account,
                knowledge_base_id=str(knowledge_base_id or "").strip(),
                document_id=str(document_id or "").strip(),
                ops=ops_payload,
                extract_audio=bool(extract_audio),
                name=str(name or "").strip(),
            )
        except VideoEditError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        except ValueError as exc:  # normalize_clean_ops 的可读校验错误
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

        # 产物落库目标库先解析（**必须在本地库判断之前**：顺序反了会因 base 未定义
        # 被下面的 except 静默吞掉，导致本地库静默回退云端）
        try:
            base = _load_knowledge_base(
                account, target_knowledge_base_id or knowledge_base_id
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("解析产物落库知识库失败", exc_info=True)
            return json.dumps(
                {"ok": False, "error": f"产物落库知识库不可用：{exc}"}, ensure_ascii=False
            )

        # 目标库是本地库时：先取设备上的本地库根目录，作为 persist_dir 交给 worker，
        # 让产物落到**稳定目录**（worker 临时工作目录会被清扫，不能作为长期路径）。
        from internal.service.local_kb_storage_service import resolve_local_kb_root

        persist_dir = ""
        local_device_id = ""
        try:
            if str(getattr(base, "storage_location", "") or "cloud") == "local":
                root_result = resolve_local_kb_root(
                    account_id=account_id,
                    explicit_root=str(getattr(base, "local_root", "") or ""),
                )
                if not root_result.get("ok"):
                    return json.dumps(
                        {
                            "ok": False,
                            "error": (
                                f"{root_result.get('error')}。"
                                "（本地知识库的素材保存在你的电脑上，需要桌面客户端在线）"
                            ),
                        },
                        ensure_ascii=False,
                    )
                persist_dir = str(root_result.get("root") or "")
                local_device_id = str(root_result.get("device_id") or "")
        except Exception as exc:  # noqa: BLE001
            # 本地库场景下取不到根目录 = 无法保证产物长期可用 → 如实报错，不静默回退云端
            logger.warning("解析本地库根目录失败", exc_info=True)
            return json.dumps(
                {
                    "ok": False,
                    "error": f"本地知识库需要桌面客户端在线（取本机目录失败：{exc}）",
                },
                ensure_ascii=False,
            )

        local = clean_on_local_device(
            clean_payload=clean_payload,
            account_id=account_id,
            name=clean_payload["name"],
            persist_dir=persist_dir,
        )
        if not local.get("ok"):
            if local.get("unavailable"):
                return json.dumps(
                    {
                        "ok": False,
                        "error": (
                            f"{local.get('error')}。素材加工是重任务（重编码整条素材），"
                            "默认只在你自己的电脑上执行；请打开桌面客户端后重试。"
                        ),
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"ok": False, "error": local.get("error") or "本机素材加工失败"},
                ensure_ascii=False,
            )

        # **本地库**（目标库 storage_location=local）：加工产物已在本机，直接登记本机路径，
        # 不取回字节、不上传云端（省云端容量；大文件免去上传+下载往返）。
        if str(getattr(base, "storage_location", "") or "cloud") == "local":
            from app.http.module import injector as _injector
            from internal.service.desktop_device_service import DesktopDeviceService

            device = None
            try:
                device = _injector.get(DesktopDeviceService).resolve_active_device(account.id)
            except Exception:  # noqa: BLE001
                logger.warning("解析本机设备失败（device_id 留空）", exc_info=True)
            try:
                stored = service.store_local_artifact(
                    account=account,
                    name=clean_payload["name"],
                    base=base,
                    device_local_path=str(local.get("path") or ""),
                    device_id=local_device_id or str(getattr(device, "device_id", "") or ""),
                    size_bytes=int(local.get("size_bytes") or 0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("加工产物登记到本地库失败", exc_info=True)
                return json.dumps(
                    {"ok": False, "error": f"产物已在本机生成，但登记到本地库失败：{exc}"},
                    ensure_ascii=False,
                )
            payload_local: dict[str, Any] = {
                "ok": True,
                "document_id": stored.get("document_id"),
                "message": "素材已加工完成并登记为**本地文件**（未上传云端，不占云端容量）",
                "local_path": str(local.get("path") or ""),
            }
            if stored.get("artifact"):
                payload_local["artifact"] = stored["artifact"]
            if local.get("audio_path"):
                payload_local["audio_local_path"] = str(local["audio_path"])
                payload_local["audio_hint"] = (
                    "音频也在本机（未上传）：需要当 BGM 时，把该路径作为本机任务输入即可"
                )
            return json.dumps(payload_local, ensure_ascii=False)

        audio_path = str(local.get("audio_path") or "")
        fetched = fetch_local_artifact(
            account_id=account_id,
            artifact_path=str(local.get("path") or ""),
            # 还有音频要取时**先不清理**工作目录（否则音频会被一起删掉）
            cleanup=not audio_path,
        )
        if not fetched.get("ok"):
            return json.dumps(
                {"ok": False, "error": f"取回本机加工产物失败：{fetched.get('error')}"},
                ensure_ascii=False,
            )
        try:
            stored = service.store_local_artifact(
                account=account,
                content=fetched["content"],
                name=clean_payload["name"],
                base=base,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("加工产物落库失败", exc_info=True)
            return json.dumps(
                {"ok": False, "error": f"产物已在本机生成，但存入知识库失败：{exc}"},
                ensure_ascii=False,
            )

        payload: dict[str, Any] = {
            "ok": True,
            "document_id": stored.get("document_id"),
            "message": "素材已加工完成并存入知识库",
        }
        if stored.get("artifact"):
            payload["artifact"] = stored["artifact"]

        # 抽音频（可选）：失败不否定素材加工本身，但如实回报原因
        if audio_path:
            audio_fetched = fetch_local_artifact(
                account_id=account_id, artifact_path=audio_path, cleanup=True
            )
            if not audio_fetched.get("ok"):
                payload["audio_error"] = f"取回音频失败：{audio_fetched.get('error')}"
            else:
                try:
                    audio_stored = service.store_local_artifact(
                        account=account,
                        content=audio_fetched["content"],
                        name=str(local.get("audio_name") or f"{clean_payload['name']}-音频"),
                        base=base,
                        # 音频必须标 audio：否则会被当视频素材（实测缺陷）
                        media_type="audio",
                    )
                    payload["audio_document_id"] = audio_stored.get("document_id")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("音频落库失败", exc_info=True)
                    payload["audio_error"] = f"音频存入知识库失败：{exc}"
        elif local.get("audio_error"):
            payload["audio_error"] = local["audio_error"]

        return json.dumps(payload, ensure_ascii=False)


def video_asset_clean(**kwargs: Any) -> BaseTool:
    """工厂函数：返回素材加工工具（account_id 必须显式透传）。"""
    return VideoAssetCleanTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )
