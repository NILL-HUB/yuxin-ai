"""平台草稿与发布工具（save / list / publish）。

产品语义（用户 2026-10-14）：
- 成片默认落用户本机并以**草稿**形式存在 → `platform_save_draft`（可反复改进）；
- 用户确认后**通过审批弹窗**发布 → `platform_publish`（高风险 + **每次必确认**，
  同意发 A 不等于同意发 B）；
- 默认**半自动**：桌面端打开发布页、上传本机成片、填好标题/正文/话题，**停在发布按钮前**；
  用户可在桌面端设置里开"确认后自动点发布"。

**执行位置**：发布必须在用户电脑上（登录态在 Electron persist 分区；数据中心 IP 是风控高危）。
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


def _load_draft_service():
    from app.http.module import injector
    from internal.service.platform_draft_service import PlatformDraftService

    return injector.get(PlatformDraftService)


# ── 保存/更新草稿 ────────────────────────────────────────────────────────────


class SaveDraftInput(BaseModel):
    """草稿入参。"""

    platform: str = Field("xhs", description="目标平台（xhs=小红书）")
    document_id: str = Field("", description="成片文档 id（成品库里的成片；与 local_path 至少给一个）")
    local_path: str = Field("", description="成片在用户本机上的路径（本地库成片）")
    title: str = Field("", description="标题（小红书 ≤20 字最佳，工具上限 60）")
    caption: str = Field("", description="正文文案（可含话题，话题另填 topics 更规范）")
    topics: list[str] = Field(default_factory=list, description="话题标签（不带 #，最多 10 个）")
    cover_document_id: str = Field("", description="封面图文档 id（可选）")
    draft_id: str = Field("", description="给 id 即更新既有草稿（改标题/正文/话题）")


class SaveDraftTool(BaseTool):
    """保存/更新平台发布草稿。"""

    name: str = "platform_save_draft"
    description: str = (
        "把成片保存为**待发布草稿**（可反复修改）。成片默认存在用户本机，草稿只记录"
        "发布要用的内容：标题、正文、话题、封面。改标题/正文/话题时带上 draft_id 更新即可。"
        "草稿确认无误后，用 platform_publish 发起发布（会弹审批确认）。"
    )
    args_schema: type[BaseModel] = SaveDraftInput
    account_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        account = _load_account(account_id)
        if account is None:
            return json.dumps({"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False)

        from internal.exception import ValidateErrorException

        document_id = str(kwargs.get("document_id") or "").strip()
        cover_id = str(kwargs.get("cover_document_id") or "").strip()
        draft_id = str(kwargs.get("draft_id") or "").strip()
        service = _load_draft_service()
        try:
            draft = service.save_draft(
                account_id=account.id,
                platform=str(kwargs.get("platform") or "xhs"),
                document_id=UUID(document_id) if document_id else None,
                local_path=str(kwargs.get("local_path") or ""),
                title=str(kwargs.get("title") or ""),
                caption=str(kwargs.get("caption") or ""),
                topics=list(kwargs.get("topics") or []),
                cover_document_id=UUID(cover_id) if cover_id else None,
                draft_id=UUID(draft_id) if draft_id else None,
            )
        except ValidateErrorException as exc:
            return json.dumps({"ok": False, "error": str(exc.message)}, ensure_ascii=False)
        except (ValueError, TypeError) as exc:
            return json.dumps({"ok": False, "error": f"参数不合法：{exc}"}, ensure_ascii=False)
        return json.dumps(
            {
                "ok": True,
                "draft": draft,
                "message": "草稿已保存（成片仍在你的电脑上，未发布）",
                "next_step": "确认内容无误后调用 platform_publish 发起发布（会弹审批确认）",
            },
            ensure_ascii=False,
        )


def platform_save_draft(**kwargs: Any) -> BaseTool:
    """工厂函数：返回草稿工具。"""
    return SaveDraftTool(account_id=str(kwargs.get("account_id") or "").strip())


# ── 列出草稿 ────────────────────────────────────────────────────────────────


class ListDraftsInput(BaseModel):
    """草稿列表入参。"""

    platform: str = Field("", description="按平台过滤（留空=全部）")
    status: str = Field("", description="按状态过滤：draft/published/failed（留空=全部）")
    limit: int = Field(20, description="返回条数上限（1~100）")


class ListDraftsTool(BaseTool):
    """列出平台发布草稿。"""

    name: str = "platform_list_drafts"
    description: str = (
        "查看用户的平台发布草稿（标题/话题/状态/本机路径）。用于「我有哪些待发布的视频」"
        "「上次那条发出去了吗」这类询问，也用于发布前确认目标草稿。"
    )
    args_schema: type[BaseModel] = ListDraftsInput
    account_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        account = _load_account(account_id)
        if account is None:
            return json.dumps({"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False)

        drafts = _load_draft_service().list_drafts(
            account_id=account.id,
            platform=str(kwargs.get("platform") or ""),
            status=str(kwargs.get("status") or ""),
            limit=int(kwargs.get("limit") or 20),
        )
        return json.dumps({"ok": True, "count": len(drafts), "drafts": drafts}, ensure_ascii=False)


def platform_list_drafts(**kwargs: Any) -> BaseTool:
    """工厂函数：返回草稿列表工具。"""
    return ListDraftsTool(account_id=str(kwargs.get("account_id") or "").strip())


# ── 发布（高风险 + 每次必确认） ───────────────────────────────────────────────


class PublishInput(BaseModel):
    """发布入参。"""

    draft_id: str = Field(..., description="要发布的草稿 id（先用 platform_list_drafts 确认）")
    auto_submit: bool = Field(
        False,
        description=(
            "是否在填好内容后自动点「发布」：默认 false（半自动，停在发布按钮前由用户点）"
        ),
    )


class PublishTool(BaseTool):
    """把草稿发布到平台（用户电脑上执行，审批后）。"""

    name: str = "platform_publish"
    description: str = (
        "把草稿发布到平台（如小红书）。**必须经用户审批**：调用会弹出确认，展示将发布的"
        "标题/话题/封面与目标平台，用户确认后才执行。默认**半自动**：在你的电脑上打开发布页、"
        "上传成片、填好内容，停在发布按钮前由你点；可在桌面端设置里开启自动点发布。"
        "发布前请确认该平台已登录（platform_login）。"
    )
    args_schema: type[BaseModel] = PublishInput
    account_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        account = _load_account(account_id)
        if account is None:
            return json.dumps({"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False)

        draft_id = str(kwargs.get("draft_id") or "").strip()
        if not draft_id:
            return json.dumps({"ok": False, "error": "需要 draft_id"}, ensure_ascii=False)

        from internal.exception import NotFoundException, ValidateErrorException

        service = _load_draft_service()
        try:
            draft = service.get_draft(account_id=account.id, draft_id=UUID(draft_id))
        except (NotFoundException, ValueError, TypeError) as exc:
            return json.dumps({"ok": False, "error": f"草稿不可用：{exc}"}, ensure_ascii=False)

        # 登录态前置：未登录直接给可执行指引（不进入发布流程）
        from internal.service.platform_session_service import PlatformSessionService

        from app.http.module import injector

        session = injector.get(PlatformSessionService).get_session(
            account_id=account.id, platform=draft["platform"]
        )
        if not session.get("logged_in"):
            return json.dumps(
                {
                    "ok": False,
                    "error": (
                        f"{session.get('name') or draft['platform']} 尚未登录，无法发布："
                        "请先在桌面客户端扫码登录（platform_login 可查状态）"
                    ),
                    "user_action": {"type": "platform_login", "platform": draft["platform"]},
                },
                ensure_ascii=False,
            )

        from internal.service.platform_publish_service import publish_draft

        result = publish_draft(
            account_id=account.id,
            draft=draft,
            auto_submit=bool(kwargs.get("auto_submit")),
        )
        if not result.get("ok"):
            try:
                service.mark_failed(
                    account_id=account.id, draft_id=UUID(draft_id),
                    reason=str(result.get("error") or "发布失败"),
                )
            except Exception:  # noqa: BLE001
                logger.warning("标记草稿发布失败状态时出错", exc_info=True)
            return json.dumps(result, ensure_ascii=False)

        if result.get("submitted"):
            try:
                service.mark_published(
                    account_id=account.id, draft_id=UUID(draft_id),
                    published_url=str(result.get("published_url") or ""),
                )
            except Exception:  # noqa: BLE001
                logger.warning("标记草稿已发布时出错", exc_info=True)
        return json.dumps(result, ensure_ascii=False)


def platform_publish(**kwargs: Any) -> BaseTool:
    """工厂函数：返回发布工具。"""
    return PublishTool(account_id=str(kwargs.get("account_id") or "").strip())
