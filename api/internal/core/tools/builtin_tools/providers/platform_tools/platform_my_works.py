"""platform_my_works 工具（抓用户自己账号的作品链接）。

**为什么需要**：用户要「学我自己账号的风格」。自己账号的作品在登录态后面（公开内容免登录
可解析，但账号维度的作品列表要登录）。浏览在**用户电脑上带登录态执行**（真实 IP + 真实
Chromium + Electron persist 分区），解析在服务端（客户端是编译产物，页面结构一变就要发包）。

拿到链接后的下一步：`video_style_learn(links=...)` 下载入库并产出风格画像——**本工具不重复
实现风格学习**。
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _load_account(account_id: Any):
    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        from app.http.module import injector
        from internal.service.account_service import AccountService

        return injector.get(AccountService).get_account(UUID(normalized))
    except Exception:
        logger.warning("加载账号失败 account_id=%s", normalized, exc_info=True)
        return None


class PlatformMyWorksInput(BaseModel):
    """抓取自己账号作品的入参。"""

    platform: str = Field(..., description="平台标识（xhs=小红书）")
    limit: int = Field(10, description="最多返回多少条作品（1~50，默认 10）")


class PlatformMyWorksTool(BaseTool):
    """抓取用户自己账号在某平台的作品链接（需该平台已登录）。"""

    name: str = "platform_my_works"
    description: str = (
        "读取用户**自己账号**在某平台（如小红书）的作品列表（标题 + 链接）。"
        "用于「学我自己账号的风格」：拿到链接后交给 video_style_learn(links=...) 产出风格画像。"
        "需要该平台已登录（先用 platform_login 查状态；未登录则请用户在桌面客户端扫码）。"
        "抓取在用户电脑上带登录态执行，不在服务器上做（平台风控会拦截数据中心 IP）。"
    )
    args_schema: type[BaseModel] = PlatformMyWorksInput
    account_id: str = ""

    def _run(self, platform: str = "", limit: int = 10, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        account = _load_account(account_id)
        if account is None:
            return json.dumps(
                {"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False
            )

        from internal.exception import ValidateErrorException
        from internal.service.platform_works_service import fetch_platform_works

        try:
            result = fetch_platform_works(account_id=account.id, platform=platform)
        except ValidateErrorException as exc:
            return json.dumps(
                {"ok": False, "error": str(exc.message)}, ensure_ascii=False
            )

        if not result.get("ok"):
            # 未登录：带上 user_action，让对话内直接出现「打开登录」卡片（无需用户找入口）
            if result.get("login_required"):
                result["user_action"] = {
                    "type": "platform_login",
                    "platform": str(result.get("platform") or platform or "").strip(),
                }
            return json.dumps(result, ensure_ascii=False)

        works = list(result.get("works") or [])[: max(1, min(50, int(limit or 10)))]
        result["works"] = works
        result["links"] = [item["url"] for item in works]
        result["note_count"] = len(works)
        result["hint"] = (
            "接下来用 video_style_learn(links=\"<链接1>,<链接2>\") 下载入库并产出风格画像；"
            "拿到画像后再按画像设定 video_finish 的节奏/画幅/字幕与调色。"
        )
        return json.dumps(result, ensure_ascii=False)


def platform_my_works(**kwargs: Any) -> BaseTool:
    """工厂函数：返回「我的作品」抓取工具（account_id 必须显式透传）。"""
    return PlatformMyWorksTool(account_id=str(kwargs.get("account_id") or "").strip())
