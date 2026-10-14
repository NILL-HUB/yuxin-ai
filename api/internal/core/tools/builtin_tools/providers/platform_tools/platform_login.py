"""platform_login 工具（内容平台登录态：查状态 / 指引用户扫码登录）。

**为什么需要**：小红书/抖音的「自己账号作品」与「发布」都要登录态；公开内容免登录可解析。
小钰在需要登录时**不能干等**，也不能假装能拿到——本工具让她能查清「哪些平台已登录」，
并在未登录时给出**可执行的下一步**（让用户在桌面客户端点「登录」并扫码）。

登录态由**桌面端**采集（真实 IP + 真实 Chromium + persist 分区），服务端只做加密存储与
状态管理；本工具不采集、不返回任何 cookie。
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


class PlatformLoginInput(BaseModel):
    """平台登录态查询入参。"""

    platform: str = Field(
        "",
        description="平台标识（如 xhs=小红书）；留空则返回全部平台的登录状态",
    )


class PlatformLoginTool(BaseTool):
    """查询/引导内容平台登录态（小红书等）。"""

    name: str = "platform_login"
    description: str = (
        "查看内容平台（小红书等）的登录状态，并在未登录时告诉用户怎么登录。"
        "需要「学用户自己账号的风格」「把成片发布到平台」时，先用本工具确认登录态；"
        "未登录就让用户**在桌面客户端点『平台登录』扫码**（不要在服务器上尝试登录，"
        "平台风控会拦截；也不要把公开内容当成用户自己账号的内容）。"
    )
    args_schema: type[BaseModel] = PlatformLoginInput
    account_id: str = ""

    def _run(self, platform: str = "", **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        account = _load_account(account_id)
        if account is None:
            return json.dumps(
                {"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False
            )

        from app.http.module import injector
        from internal.service.platform_session_service import (
            PlatformSessionService,
            public_platform_catalog,
        )

        service = injector.get(PlatformSessionService)
        catalog = public_platform_catalog()
        sessions = service.list_sessions(account_id=account.id)

        wanted = str(platform or "").strip().lower()
        if wanted:
            matched = [item for item in sessions if item["platform"] == wanted]
            if not matched:
                return json.dumps(
                    {
                        "ok": False,
                        "error": f"平台 {platform} 未接入（可选："
                        + "/".join(item["key"] for item in catalog)
                        + "）",
                    },
                    ensure_ascii=False,
                )
            sessions = matched

        logged_in = [item for item in sessions if item["logged_in"]]
        pending = [item for item in sessions if not item["logged_in"] and item["enabled"]]

        payload: dict[str, Any] = {
            "ok": True,
            "sessions": sessions,
            "logged_in_platforms": [item["platform"] for item in logged_in],
        }
        if pending:
            names = "、".join(item["name"] for item in pending)
            # 声明「需要用户当场做一个动作」：前端在**对话内**渲染成可点击卡片
            # （不必让用户自己去面板里找入口）。首个未登录平台即动作目标。
            payload["user_action"] = {
                "type": "platform_login",
                "platform": pending[0]["platform"],
                "platform_name": pending[0]["name"],
            }
            payload["action_required"] = (
                f"{names} 尚未登录：请在**桌面客户端**打开「平台登录」并扫码（手机 App 扫码即可），"
                "登录态会保存在你的电脑上并复用；登录完成后再让我继续。"
                "（服务端不代登录：平台风控会拦截数据中心 IP 的登录。）"
            )
        elif logged_in:
            payload["message"] = "登录态就绪，可以直接读取该平台账号的作品或发布成片。"
        else:
            payload["message"] = "当前没有可用的平台登录态。"
        return json.dumps(payload, ensure_ascii=False)


def platform_login(**kwargs: Any) -> BaseTool:
    """工厂函数：返回平台登录态工具（account_id 必须显式透传）。"""
    return PlatformLoginTool(account_id=str(kwargs.get("account_id") or "").strip())
