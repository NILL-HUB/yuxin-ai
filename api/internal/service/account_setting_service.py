"""账号设置服务（主题 / 隐私密码）—— 单一权威入口。

主题：账号级持久化，跨设备跟随；前端 localStorage 只作为未登录/首屏缓存。
隐私密码：与登录密码相互独立的第二道本地验证，用于：
  - 进入记忆板块；
  - 查看机密记忆 / 会话机密内容的明文；
  - 允许小钰读取机密记忆。

密码哈希复用 `pkg.password`（PBKDF2 600k），不新建第二套哈希实现。
解锁令牌存 Redis，10 分钟过期，按 scope 区分（memory / secret_reveal）。
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from injector import inject

from internal.core.theme import ACCOUNT_THEME_IDS, DEFAULT_THEME as DEFAULT_THEME_ID
from internal.exception import FailException
from internal.extension.redis_extension import redis_client
from internal.model import Account, AccountSetting
from pkg.password import (
    PASSWORD_HASH_VERSION_CURRENT,
    compare_password,
    hash_password,
    password_iterations_for_version,
)
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .email_service import EmailService

logger = logging.getLogger(__name__)


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@inject
@dataclass
class AccountSettingService(BaseService):
    """账号级设置读写。"""

    db: SQLAlchemy
    email_service: EmailService

    THEME_IDS = ACCOUNT_THEME_IDS
    DEFAULT_THEME = DEFAULT_THEME_ID
    PRIVACY_PIN_PATTERN = re.compile(r"^\d{6}$")
    PRIVACY_MAX_FAILURES = 5
    PRIVACY_LOCK_MINUTES = 5
    PRIVACY_UNLOCK_TTL_SECONDS = 10 * 60
    PRIVACY_SCOPES = frozenset({"memory", "secret_reveal"})
    _UNLOCK_KEY_PREFIX = "privacy:unlock:"

    # ------------------------------------------------------------------
    # 基础读取
    # ------------------------------------------------------------------

    def _get_row(self, account: Account) -> Optional[AccountSetting]:
        return (
            self.db.session.query(AccountSetting)
            .filter(AccountSetting.account_id == account.id)
            .first()
        )

    def get_or_none(self, account: Account) -> Optional[AccountSetting]:
        """只读查询；不存在返回 None（`/account` 据此区分“从未选过主题”）。"""
        return self._get_row(account)

    def get_or_create(self, account: Account) -> AccountSetting:
        row = self._get_row(account)
        if row is not None:
            return row
        return self.create(AccountSetting, account_id=account.id)

    # ------------------------------------------------------------------
    # 主题
    # ------------------------------------------------------------------

    def set_theme(self, account: Account, theme: str) -> str:
        normalized = str(theme or "").strip()
        if normalized not in self.THEME_IDS:
            raise FailException("不支持的主题")
        row = self.get_or_create(account)
        self.update(row, theme=normalized, updated_at=_utcnow_naive())
        return normalized

    # ------------------------------------------------------------------
    # 生成内容水印（2026-12-03 用户需求）
    # ------------------------------------------------------------------

    def get_ai_watermark(self, account: Account) -> bool:
        """生成内容是否附 AI 水印。**默认 False**：商业素材不应带水印。"""
        row = self._get_row(account)
        return bool(getattr(row, "ai_watermark", False)) if row is not None else False

    def set_ai_watermark(self, account: Account, enabled: Any) -> bool:
        """设置 AI 水印开关；返回落定后的值。

        只接受布尔语义（``True``/``False``、``"true"``/``"false"``、``1``/``0``）。
        其它值一律拒绝——静默把非法值当成 True 会让用户莫名其妙多出「AI生成」角标。
        """
        if isinstance(enabled, bool):
            value = enabled
        elif isinstance(enabled, (int, float)) and enabled in (0, 1):
            value = bool(enabled)
        elif isinstance(enabled, str) and enabled.strip().lower() in ("true", "false"):
            value = enabled.strip().lower() == "true"
        else:
            raise FailException("ai_watermark 只接受布尔值")
        row = self.get_or_create(account)
        self.update(row, ai_watermark=value, updated_at=_utcnow_naive())
        return value

    # ------------------------------------------------------------------
    # 隐私密码
    # ------------------------------------------------------------------

    def is_privacy_enabled(self, account: Account) -> bool:
        row = self._get_row(account)
        return bool(row is not None and row.privacy_pin_hash and row.privacy_pin_salt)

    def privacy_status(self, account: Account) -> dict[str, Any]:
        row = self._get_row(account)
        enabled = bool(row is not None and row.privacy_pin_hash and row.privacy_pin_salt)
        return {
            "enabled": enabled,
            "pin_set_at": row.privacy_pin_set_at if row is not None else None,
            "locked_until": row.privacy_locked_until if row is not None else None,
        }

    @classmethod
    def _validate_pin(cls, pin: str) -> str:
        normalized = str(pin or "").strip()
        if not cls.PRIVACY_PIN_PATTERN.match(normalized):
            raise FailException("隐私密码必须是 6 位数字")
        return normalized

    def _set_pin_row(self, row: AccountSetting, pin: str) -> None:
        salt = secrets.token_bytes(16)
        hashed = hash_password(pin, salt)
        self.update(
            row,
            privacy_pin_hash=base64.b64encode(hashed).decode(),
            privacy_pin_salt=base64.b64encode(salt).decode(),
            privacy_pin_version=PASSWORD_HASH_VERSION_CURRENT,
            privacy_failed_count=0,
            privacy_locked_until=None,
            privacy_pin_set_at=_utcnow_naive(),
            updated_at=_utcnow_naive(),
        )

    def setup_privacy_pin(
        self,
        account: Account,
        pin: str,
        *,
        current_pin: str = "",
    ) -> dict[str, Any]:
        """首次设置（无需 current_pin）或已设置后修改（必须 current_pin）。"""
        normalized = self._validate_pin(pin)
        row = self.get_or_create(account)
        if row.privacy_pin_hash and row.privacy_pin_salt:
            self._verify_row_pin(row, current_pin)
        self._set_pin_row(row, normalized)
        return self.privacy_status(account)

    def change_privacy_pin(
        self,
        account: Account,
        current_pin: str,
        new_pin: str,
    ) -> dict[str, Any]:
        row = self._get_row(account)
        if row is None or not row.privacy_pin_hash or not row.privacy_pin_salt:
            raise FailException("尚未设置隐私密码")
        self._verify_row_pin(row, current_pin)
        self._set_pin_row(row, self._validate_pin(new_pin))
        return self.privacy_status(account)

    def disable_privacy(self, account: Account, pin: str) -> dict[str, Any]:
        row = self._get_row(account)
        if row is None or not row.privacy_pin_hash or not row.privacy_pin_salt:
            return self.privacy_status(account)
        self._verify_row_pin(row, pin)
        self.update(
            row,
            privacy_pin_hash=None,
            privacy_pin_salt=None,
            privacy_pin_version=PASSWORD_HASH_VERSION_CURRENT,
            privacy_failed_count=0,
            privacy_locked_until=None,
            privacy_pin_set_at=None,
            updated_at=_utcnow_naive(),
        )
        return self.privacy_status(account)

    def _verify_row_pin(self, row: AccountSetting, pin: str) -> None:
        now = _utcnow_naive()
        if row.privacy_locked_until and row.privacy_locked_until > now:
            remaining = max(1, int((row.privacy_locked_until - now).total_seconds() // 60) + 1)
            raise FailException(f"隐私密码已锁定，请 {remaining} 分钟后再试")

        normalized = str(pin or "").strip()
        valid = False
        if normalized and row.privacy_pin_hash and row.privacy_pin_salt:
            try:
                valid = compare_password(
                    normalized,
                    row.privacy_pin_hash,
                    row.privacy_pin_salt,
                    iterations=password_iterations_for_version(
                        getattr(row, "privacy_pin_version", 1)
                    ),
                )
            except Exception:
                logger.warning("隐私密码校验异常", exc_info=True)
                valid = False

        if valid:
            if row.privacy_failed_count or row.privacy_locked_until:
                self.update(
                    row,
                    privacy_failed_count=0,
                    privacy_locked_until=None,
                    updated_at=now,
                )
            return

        failed = int(row.privacy_failed_count or 0) + 1
        locked_until = None
        if failed >= self.PRIVACY_MAX_FAILURES:
            locked_until = now + timedelta(minutes=self.PRIVACY_LOCK_MINUTES)
        self.update(
            row,
            privacy_failed_count=failed,
            privacy_locked_until=locked_until,
            updated_at=now,
        )
        if locked_until is not None:
            raise FailException(
                f"隐私密码错误次数过多，已锁定 {self.PRIVACY_LOCK_MINUTES} 分钟"
            )
        raise FailException("隐私密码错误")

    def verify_privacy_pin(self, account: Account, pin: str) -> None:
        row = self._get_row(account)
        if row is None or not row.privacy_pin_hash or not row.privacy_pin_salt:
            raise FailException("尚未设置隐私密码")
        self._verify_row_pin(row, pin)

    # ------------------------------------------------------------------
    # 重置（当前绑定邮箱验证码）
    # ------------------------------------------------------------------

    def send_reset_code(self, account: Account) -> str:
        email = str(account.email or "").strip()
        if not email:
            raise FailException("当前账号未绑定邮箱，无法重置隐私密码")
        scene = getattr(EmailService, "PRIVACY_PIN_RESET_SCENE", "privacy_pin_reset")
        return self.email_service.send_code(scene, email=email)

    def reset_privacy_pin(self, account: Account, code: str, new_pin: str) -> dict[str, Any]:
        email = str(account.email or "").strip()
        if not email:
            raise FailException("当前账号未绑定邮箱，无法重置隐私密码")
        scene = getattr(EmailService, "PRIVACY_PIN_RESET_SCENE", "privacy_pin_reset")
        if not self.email_service.verify_code(email, str(code or "").strip(), scene=scene):
            raise FailException("验证码错误或已过期")
        row = self.get_or_create(account)
        self._set_pin_row(row, self._validate_pin(new_pin))
        return self.privacy_status(account)

    # ------------------------------------------------------------------
    # 解锁令牌（Redis）
    # ------------------------------------------------------------------

    def _unlock_key(self, account_id: Any, token: str) -> str:
        return f"{self._UNLOCK_KEY_PREFIX}{account_id}:{token}"

    def issue_unlock_token(
        self,
        account: Account,
        *,
        scope: str = "memory",
    ) -> dict[str, Any]:
        if not self.is_privacy_enabled(account):
            raise FailException("尚未设置隐私密码")
        normalized_scope = str(scope or "memory").strip()
        if normalized_scope not in self.PRIVACY_SCOPES:
            raise FailException("不支持的解锁范围")
        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(UTC) + timedelta(seconds=self.PRIVACY_UNLOCK_TTL_SECONDS)
        scopes = [normalized_scope]
        # 进入记忆空间的验证同时覆盖“查看机密明文”：同一次本人验证，
        # 不再为每次展开重复弹密码；会话/确认接口的独立 secret_reveal 仍可用。
        if normalized_scope == "memory":
            scopes.append("secret_reveal")
        payload = {
            "scopes": scopes,
            "issued_at": datetime.now(UTC).isoformat(),
        }
        try:
            redis_client.setex(
                self._unlock_key(account.id, token),
                self.PRIVACY_UNLOCK_TTL_SECONDS,
                json.dumps(payload),
            )
        except Exception:
            logger.warning("写入隐私解锁令牌失败", exc_info=True)
            raise FailException("隐私解锁服务暂不可用，请稍后重试")
        return {
            "token": token,
            "expires_at": expires_at,
            "scope": normalized_scope,
        }

    def check_unlock_token(
        self,
        account: Account,
        token: str,
        *,
        scope: str = "memory",
    ) -> bool:
        normalized = str(token or "").strip()
        if not normalized:
            return False
        try:
            raw = redis_client.get(self._unlock_key(account.id, normalized))
        except Exception:
            logger.warning("读取隐私解锁令牌失败，按未解锁处理", exc_info=True)
            return False
        if not raw:
            return False
        try:
            payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except Exception:
            return False
        scopes = payload.get("scopes") or []
        return str(scope) in {str(item) for item in scopes}
