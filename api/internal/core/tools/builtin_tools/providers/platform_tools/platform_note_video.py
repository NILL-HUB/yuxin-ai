"""platform_note_video 工具：把单条笔记链接解析成可下载的视频直链。

**为什么需要**：用户给一条对标笔记链接（小红书 xhslink 短链/笔记页），想「拆解这条视频
怎么做的」或「照同款」时，先要拿到可下载的视频文件。小红书必须登录才能看笔记页，
而登录态就在桌面端 Electron 的 `persist:platform-xhs` 分区里——因此浏览在用户电脑上
带登录态执行（平台风控拦数据中心 IP），解析逻辑在桌面主进程，服务端只收视频直链。

拿到直链后的下一步：`video_deconstruct`（逐镜头拆解）或 `video_style_learn`（学风格）。
本工具不重复实现拆解/风格学习。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class PlatformNoteVideoInput(BaseModel):
    url: str = Field(..., description="笔记/视频链接（xhslink 短链或平台笔记页）")
    platform: str = Field(default="xhs", description="平台标识（默认 xhs=小红书）")


class PlatformNoteVideoTool(BaseTool):
    name: str = "platform_note_video"
    description: str = (
        "把一条平台笔记链接（小红书 xhslink 短链或笔记页）解析为**可下载的视频直链**。"
        "用户给出对标/参考笔记链接、要拆解或复刻时先用它；解析在用户电脑上带登录态执行。"
        "返回 video_url 后交给 video_deconstruct（逐镜头拆解）或 video_style_learn（学风格）。"
        "未登录/拿不到视频（图文笔记）/桌面端未开时返回可读错误，不要编造直链。"
    )
    args_schema: type[BaseModel] = PlatformNoteVideoInput
    account_id: str = ""

    def _run(self, url: str = "", platform: str = "xhs", **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        try:
            from uuid import UUID

            from app.http.module import injector
            from internal.service.account_service import AccountService
            from internal.service.platform_works_service import fetch_platform_note_video

            account = injector.get(AccountService).get_account(UUID(account_id))
            if account is None:
                return json.dumps(
                    {"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False
                )
            result = fetch_platform_note_video(
                account_id=account.id, url=url, platform=platform
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("解析笔记视频直链失败", exc_info=True)
            return json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False)

        if not result.get("ok"):
            if result.get("error") == "video_not_found":
                result["hint"] = (
                    "页面里没有找到可下载的视频：可能是图文笔记，或需要登录/登录已失效。"
                    "请确认链接是视频笔记，或让用户在桌面端重新扫码登录小红书。"
                )
            return json.dumps(result, ensure_ascii=False)

        result["hint"] = (
            "拿到 video_url 后：拆解用 video_deconstruct(video=video_url)；"
            "学风格用 video_style_learn(link=原笔记链接)。"
        )
        return json.dumps(result, ensure_ascii=False)

    async def _arun(self, url: str = "", platform: str = "xhs", **kwargs: Any) -> str:
        return self._run(url=url, platform=platform, **kwargs)


def platform_note_video(**kwargs: Any) -> BaseTool:
    return PlatformNoteVideoTool(account_id=str(kwargs.get("account_id") or "").strip())
