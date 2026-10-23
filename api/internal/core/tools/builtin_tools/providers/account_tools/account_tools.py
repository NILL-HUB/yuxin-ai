"""账号设置类内置工具（小钰代改主题 / 昵称 / 头像 / 邮箱 / 密码）。

设计边界：
- 只作用于**当前登录账号**，不接受 account_id 入参；
- 全部复用 `AccountService` / `AccountSettingService` 既有方法，不直接改表；
- 邮箱/密码属高风险：由 ToolPolicy 强制逐次确认；密码/验证码在确认记录、
  审计与前端工具卡中由 `tool_input_redaction` 统一脱敏；
- 工具返回值只给“已发送/已更新”的可读结果，绝不回显密码或验证码。
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from internal.lib.runtime_context import app_session_scope

logger = logging.getLogger(__name__)


def _load_account(account_id: Any):
    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        account_uuid = UUID(normalized)
    except (ValueError, TypeError, AttributeError):
        return None
    try:
        from app.http.module import injector
        from internal.service.account_service import AccountService

        return injector.get(AccountService).get_account(account_uuid)
    except Exception:
        logger.warning("加载账号失败 account_id=%s", normalized, exc_info=True)
        return None


def _load_account_service():
    from app.http.module import injector
    from internal.service.account_service import AccountService

    return injector.get(AccountService)


def _load_setting_service():
    from app.http.module import injector
    from internal.service.account_setting_service import AccountSettingService

    return injector.get(AccountSettingService)


def _mask_email(email: str) -> str:
    text = str(email or "").strip()
    if "@" not in text:
        return text
    name, domain = text.split("@", 1)
    visible = name[:1] if name else ""
    return f"{visible}***@{domain}"


class _AccountToolBase(BaseTool):
    """所有账号工具的共同字段：运行时注入的当前账号 ID。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    account_id: Any = None

    def _with_account(self, handler):
        if self.account_id is None:
            return "账号设置不可用：缺少当前账号上下文"
        with app_session_scope():
            account = _load_account(self.account_id)
            if account is None:
                return "账号设置不可用：当前账号不存在或已失效"
            try:
                return handler(account)
            except Exception as exc:
                logger.warning("账号工具执行失败", exc_info=True)
                return f"操作失败：{exc}"


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


class AccountGetSettingsTool(_AccountToolBase):
    name: str = "account_get_settings"
    description: str = (
        "读取当前账号的基础设置（昵称、邮箱、头像、主题、是否设置隐私密码）。"
        "用户问“我现在用的什么主题/我叫什么/绑定了哪个邮箱”时调用。"
    )

    def _run(self, **kwargs: Any) -> str:
        def handler(account):
            setting = _load_setting_service().get_or_none(account)
            payload = {
                "name": account.name,
                "email": _mask_email(account.email),
                "avatar": account.avatar,
                "theme": getattr(setting, "theme", None) if setting is not None else None,
                "privacy_enabled": bool(
                    setting is not None
                    and getattr(setting, "privacy_pin_hash", None)
                    and getattr(setting, "privacy_pin_salt", None)
                ),
            }
            return json.dumps(payload, ensure_ascii=False)

        return self._with_account(handler)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


# ---------------------------------------------------------------------------
# 主题
# ---------------------------------------------------------------------------


class AccountSetThemeInput(BaseModel):
    theme: str = Field(description="主题：barbie（芭比粉/浅色）或 barbie-dark（芭比暗夜/深色）")


class AccountSetThemeTool(_AccountToolBase):
    name: str = "account_set_theme"
    description: str = (
        "把当前账号的界面主题切换为浅色（barbie）或深色（barbie-dark）。"
        "用户说“换成暗色/夜间模式/粉色主题”时调用；变更后主题会随账号跨设备生效。"
    )
    args_schema: type[BaseModel] = AccountSetThemeInput

    def _run(self, theme: str, **kwargs: Any) -> str:
        def handler(account):
            setting_service = _load_setting_service()
            setting = setting_service.get_or_none(account)
            previous_theme = getattr(setting, "theme", None) if setting is not None else None
            saved = setting_service.set_theme(account, theme)
            # B-7 单槽撤销：改前主题入快照，一键恢复
            from internal.service.agent_undo_service import register_best_effort

            register_best_effort(
                account.id,
                action_type="account_update",
                target_type="account_setting",
                target_id=str(account.id),
                summary="切换了界面主题",
                before_snapshot={"theme": previous_theme},
            )
            label = "芭比暗夜（深色）" if saved == "barbie-dark" else "芭比粉（浅色）"
            return f"主题已切换为{label}，其它设备登录后也会保持一致。"

        return self._with_account(handler)

    async def _arun(self, theme: str, **kwargs: Any) -> str:
        return self._run(theme, **kwargs)


# ---------------------------------------------------------------------------
# 昵称 / 头像
# ---------------------------------------------------------------------------


class AccountUpdateProfileInput(BaseModel):
    name: str | None = Field(default=None, description="新的账号昵称；不修改时不传")
    avatar_url: str | None = Field(
        default=None,
        description="新的头像 URL（必须是平台已上传/已生成的图片地址）；不修改时不传",
    )


class AccountUpdateProfileTool(_AccountToolBase):
    name: str = "account_update_profile"
    description: str = (
        "修改当前账号的昵称和/或头像。用户明确要求改昵称、换头像时调用。"
        "头像需要先有可用的图片 URL（用户上传或小钰生成），不能直接传二进制。"
    )
    args_schema: type[BaseModel] = AccountUpdateProfileInput

    def _run(self, name: str | None = None, avatar_url: str | None = None, **kwargs: Any) -> str:
        def handler(account):
            updates: dict[str, str] = {}
            if name is not None:
                normalized = str(name).strip()
                if not normalized:
                    return "昵称不能为空"
                updates["name"] = normalized
            if avatar_url is not None:
                normalized_avatar = str(avatar_url).strip()
                if not normalized_avatar:
                    return "头像地址不能为空"
                updates["avatar"] = normalized_avatar
            if not updates:
                return "没有需要修改的内容"
            # B-7 单槽撤销：只快照本次要改的字段，恢复时不碰其它资料
            before_snapshot = {
                key: getattr(account, key, None) for key in updates.keys()
            }
            _load_account_service().update_account(account, **updates)
            from internal.service.agent_undo_service import register_best_effort

            register_best_effort(
                account.id,
                action_type="account_update",
                target_type="account_profile",
                target_id=str(account.id),
                summary="修改了账号资料（" + "、".join(
                    "昵称" if key == "name" else "头像" for key in updates
                ) + "）",
                before_snapshot=before_snapshot,
            )
            changed = "、".join("昵称" if key == "name" else "头像" for key in updates)
            return f"已更新{changed}。"

        return self._with_account(handler)

    async def _arun(
        self,
        name: str | None = None,
        avatar_url: str | None = None,
        **kwargs: Any,
    ) -> str:
        return self._run(name, avatar_url, **kwargs)


# ---------------------------------------------------------------------------
# 邮箱
# ---------------------------------------------------------------------------


class AccountChangeEmailInput(BaseModel):
    op: str = Field(description="操作：send_code=向新邮箱发送验证码；confirm=用验证码完成换绑")
    new_email: str = Field(description="要换绑的新邮箱地址")
    code: str = Field(default="", description="邮箱验证码（仅 confirm 时必填）")
    current_password: str = Field(
        default="",
        description="当前登录密码（账号已设置密码时 confirm 必填，用于二次确认）",
    )


class AccountChangeEmailTool(_AccountToolBase):
    name: str = "account_change_email"
    description: str = (
        "帮用户换绑登录邮箱，分两步：先 op=send_code 向新邮箱发送验证码；"
        "用户提供验证码后 op=confirm 完成换绑（账号已设置密码时还需要当前密码）。"
        "不要回显验证码或密码；每次调用都会要求用户确认。"
    )
    args_schema: type[BaseModel] = AccountChangeEmailInput

    def _run(
        self,
        op: str,
        new_email: str,
        code: str = "",
        current_password: str = "",
        **kwargs: Any,
    ) -> str:
        def handler(account):
            service = _load_account_service()
            action = str(op or "").strip().lower()
            email = str(new_email or "").strip()
            if not email:
                return "新邮箱不能为空"
            if action in {"send_code", "send", "request"}:
                service.send_change_email_code(account, email)
                return f"验证码已发送到新邮箱 {email}，请把收到的验证码告诉小钰，或直接在账号设置里完成换绑。"
            if action in {"confirm", "update"}:
                if not str(code or "").strip():
                    return "请提供新邮箱收到的验证码"
                service.update_email(
                    account,
                    email,
                    str(code or "").strip(),
                    str(current_password or ""),
                )
                return f"登录邮箱已换绑为 {email}。"
            return "op 只能是 send_code 或 confirm"

        return self._with_account(handler)

    async def _arun(
        self,
        op: str,
        new_email: str,
        code: str = "",
        current_password: str = "",
        **kwargs: Any,
    ) -> str:
        return self._run(op, new_email, code, current_password, **kwargs)


# ---------------------------------------------------------------------------
# 密码
# ---------------------------------------------------------------------------


class AccountChangePasswordInput(BaseModel):
    current_password: str = Field(
        default="",
        description="当前登录密码（账号已设置密码时必填；首次设置密码可不传）",
    )
    new_password: str = Field(description="新密码（至少包含字母和数字，长度 6-32 位）")


class AccountChangePasswordTool(_AccountToolBase):
    name: str = "account_change_password"
    description: str = (
        "修改当前账号的登录密码。账号已设置密码时需要当前密码；新密码需至少包含"
        "一个字母和一个数字、长度 6-32 位。成功后其它设备的登录会话可能失效。"
        "不要回显密码；每次调用都会要求用户确认。"
    )
    args_schema: type[BaseModel] = AccountChangePasswordInput

    def _run(
        self,
        current_password: str = "",
        new_password: str = "",
        **kwargs: Any,
    ) -> str:
        def handler(account):
            from pkg.password import validate_password

            new_value = str(new_password or "")
            validate_password(new_value)
            _load_account_service().change_password(
                account,
                str(current_password or ""),
                new_value,
            )
            return "登录密码已更新。其它设备上的旧登录会话可能失效，需要用新密码重新登录。"

        return self._with_account(handler)

    async def _arun(
        self,
        current_password: str = "",
        new_password: str = "",
        **kwargs: Any,
    ) -> str:
        return self._run(current_password, new_password, **kwargs)


def account_get_settings(account_id: str = "", **kwargs: Any) -> BaseTool:
    return AccountGetSettingsTool(account_id=account_id)


def account_set_theme(account_id: str = "", **kwargs: Any) -> BaseTool:
    return AccountSetThemeTool(account_id=account_id)


def account_update_profile(account_id: str = "", **kwargs: Any) -> BaseTool:
    return AccountUpdateProfileTool(account_id=account_id)


def account_change_email(account_id: str = "", **kwargs: Any) -> BaseTool:
    return AccountChangeEmailTool(account_id=account_id)


def account_change_password(account_id: str = "", **kwargs: Any) -> BaseTool:
    return AccountChangePasswordTool(account_id=account_id)
