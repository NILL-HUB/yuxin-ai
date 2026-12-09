"""内容平台登录态服务（按「账号 × 平台」唯一）。

**职责边界**：
- **平台注册表**（`PLATFORMS`）：平台 key / 显示名 / 登录页 / 需要判定的登录 cookie / 域——
  桌面端与前端**不各自硬编码**，统一从这里经接口下发（单一权威）。
- **加密存取**：`storage_state`（cookies + origins）经 `tool_credential_encryptor` 加密后
  落 `platform_session`；对外只回脱敏信息。
- **失效语义**：使用前校验失败 → 置 `expired` + 记录原因；调用方据此提示「重新扫码」，
  **不得静默降级为匿名抓取**（那会让「学自己账号」静默学成公开内容）。

不做的事：不在这里执行浏览器动作（读作品/发布都在用户电脑上由桌面端 worker 执行）。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from injector import inject

from internal.exception import NotFoundException, ValidateErrorException
from internal.model import PlatformSession
from pkg.sqlalchemy import SQLAlchemy

from internal.service.base_service import BaseService
from internal.service.tool_credential_encryptor import decrypt_value, encrypt_value

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlatformSpec:
    """平台登录配置（桌面端据此打开登录页并判定登录成功）。"""

    key: str
    name: str
    login_url: str
    home_url: str
    # **仅作参考**的 cookie 名（例如排查"登录态是否带上了"），**不得作为登录判据**：
    # 实测（2026-10-14）小红书未登录也会下发 web_session（访客会话），拿 cookie 名判定会
    # 一进页面就误判成功。登录判据由桌面端按**页面 URL 是否仍在登录页**判定，并用作品页
    # 实证校验（见 desktop/platform-works.js::isLoginStateResolved）。
    login_cookie_names: tuple[str, ...]
    # 采集登录态时需要带上的 cookie 域（按后缀匹配）
    cookie_domains: tuple[str, ...]


PLATFORMS: dict[str, PlatformSpec] = {
    "xhs": PlatformSpec(
        key="xhs",
        name="小红书",
        # 登录入口用**创作者中心**而不是主站 explore（2026-12-10 实测）：
        # ① 已登录用户直达「笔记管理」，正是后续要读作品的域；
        # ② 未登录时是独立的登录页（二维码/手机号），用户可正常扫码；
        # ③ 主站 explore / user/profile/me 在短时间多次访问后会 302 到
        #    `website-login/captcha`（安全验证题库），是自动化 probe 的风控高发路径。
        login_url="https://creator.xiaohongshu.com/new/note-manager",
        home_url="https://www.xiaohongshu.com/explore",
        # web_session 是登录态核心 cookie（扫码后由服务端下发）
        login_cookie_names=("web_session", "customerClientId", "access-token-creator.xiaohongshu.com"),
        # 必须包含创作者中心域：`access-token-creator.xiaohongshu.com` 这个登录态 cookie
        # 就挂在 creator 域下，漏采会导致「上报成功但读作品仍未登录」。
        cookie_domains=(".xiaohongshu.com", "www.xiaohongshu.com", "creator.xiaohongshu.com"),
    ),
    # 抖音按用户要求暂不接入；注册表先留位（前端只展示已启用项）
    "douyin": PlatformSpec(
        key="douyin",
        name="抖音",
        login_url="https://www.douyin.com/",
        home_url="https://www.douyin.com/",
        login_cookie_names=("sessionid", "sessionid_ss"),
        cookie_domains=(".douyin.com", "www.douyin.com"),
    ),
}

# 已启用（对外可见/可用）的平台：抖音未接入，故仅小红书
ENABLED_PLATFORMS: tuple[str, ...] = ("xhs",)

_STORAGE_STATE_MAX_BYTES = 512 * 1024  # 登录态上限（防误传大对象）
_QR_MAX_CHARS = 400 * 1024  # 二维码 data URL 上限（截图 PNG 一般 20~40KB）


def get_platform_spec(platform: str) -> PlatformSpec:
    """按 key 取平台配置；未知/未启用平台抛可读错误。"""
    key = str(platform or "").strip().lower()
    if key not in PLATFORMS:
        raise ValidateErrorException(f"不支持的平台：{platform}（可选：{'/'.join(PLATFORMS)}）")
    return PLATFORMS[key]


def public_platform_catalog() -> list[dict[str, Any]]:
    """下发给前端/桌面端的平台目录（只含已启用平台）。"""
    return [
        {
            "key": spec.key,
            "name": spec.name,
            "login_url": spec.login_url,
            "home_url": spec.home_url,
            "login_cookie_names": list(spec.login_cookie_names),
            "cookie_domains": list(spec.cookie_domains),
        }
        for key, spec in PLATFORMS.items()
        if key in ENABLED_PLATFORMS
    ]


@inject
@dataclass
class PlatformSessionService(BaseService):
    """平台登录态存取（加密落库 + 脱敏读取）。"""

    def __init__(self, db: SQLAlchemy = None):
        self.db = db

    # ── 写入 ────────────────────────────────────────────────────────────

    def save_session(
        self,
        *,
        account_id: Any,
        platform: str,
        storage_state: dict[str, Any] | str,
        device_id: str = "",
    ) -> dict[str, Any]:
        """保存/更新登录态（upsert）。storage_state 为 dict 或已是 JSON 字符串。"""
        spec = get_platform_spec(platform)
        payload = (
            storage_state
            if isinstance(storage_state, str)
            else json.dumps(storage_state, ensure_ascii=False)
        )
        if not payload or payload in {"{}", "null"}:
            raise ValidateErrorException("登录态为空，未保存（请确认已在弹出的窗口中完成登录）")
        if len(payload.encode("utf-8")) > _STORAGE_STATE_MAX_BYTES:
            raise ValidateErrorException("登录态过大，拒绝保存（超过 512KB）")
        try:
            json.loads(payload)
        except (TypeError, ValueError):
            raise ValidateErrorException("登录态必须是合法 JSON（cookies + origins）") from None

        encrypted = encrypt_value(payload)
        existing = self._get_row(account_id, spec.key)
        if existing is None:
            row = self.create(
                PlatformSession,
                owner_account_id=account_id,
                platform=spec.key,
                status="active",
                storage_state_encrypted=encrypted,
                device_id=str(device_id or "").strip(),
                last_error="",
            )
        else:
            row = self.update(
                existing,
                storage_state_encrypted=encrypted,
                status="active",
                device_id=str(device_id or "").strip() or existing.device_id,
                last_error="",
            )
        return self.to_public_dict(row)

    def save_qr(self, *, account_id: Any, platform: str, qr_image: str) -> dict[str, Any]:
        """保存登录二维码（data URL 文本）。由桌面端在登录窗口打开期间周期上报。"""
        spec = get_platform_spec(platform)
        image = str(qr_image or "").strip()
        if not image.startswith("data:image/"):
            raise ValidateErrorException("二维码必须是 data URL 图片（data:image/...）")
        if len(image) > _QR_MAX_CHARS:
            raise ValidateErrorException("二维码图片过大，拒绝保存")
        from internal.lib.helper import utc_now_naive

        row = self._get_row(account_id, spec.key)
        if row is None:
            # 允许「先有二维码后有登录态」：桌面端可能在用户扫码前就上报
            row = self.create(
                PlatformSession,
                owner_account_id=account_id,
                platform=spec.key,
                status="expired",  # 未完成登录前不算 active
                storage_state_encrypted="",
                qr_image=image,
                qr_updated_at=utc_now_naive(),
            )
        else:
            row = self.update(row, qr_image=image, qr_updated_at=utc_now_naive())
        return self.to_public_dict(row)

    def clear_qr(self, *, account_id: Any, platform: str) -> None:
        """清除二维码（登录完成或用户取消时调用）——二维码是一次性的临时凭据，用完即清。"""
        spec = get_platform_spec(platform)
        row = self._get_row(account_id, spec.key)
        if row is None or not row.qr_image:
            return
        self.update(row, qr_image="", qr_updated_at=None)

    def mark_expired(self, *, account_id: Any, platform: str, reason: str = "") -> None:
        """标记登录态失效（使用前校验失败时调用）。"""
        spec = get_platform_spec(platform)
        row = self._get_row(account_id, spec.key)
        if row is None:
            return
        self.update(row, status="expired", last_error=str(reason or "登录态已失效")[:500])

    def touch_verified(self, *, account_id: Any, platform: str) -> None:
        """记录一次成功校验（刷新 last_verified_at）。"""
        spec = get_platform_spec(platform)
        row = self._get_row(account_id, spec.key)
        if row is None:
            return
        from internal.lib.helper import utc_now_naive

        self.update(row, status="active", last_verified_at=utc_now_naive(), last_error="")

    def delete_session(self, *, account_id: Any, platform: str) -> bool:
        """退出登录：删除登录态记录（桌面端应同时清 persist 分区）。"""
        spec = get_platform_spec(platform)
        row = self._get_row(account_id, spec.key)
        if row is None:
            return False
        self.delete(row)
        return True

    # ── 读取 ────────────────────────────────────────────────────────────

    def get_storage_state(self, *, account_id: Any, platform: str) -> dict[str, Any] | None:
        """取解密后的 storage_state（**仅供服务端/worker 内部使用**，不得直接回传前端）。"""
        spec = get_platform_spec(platform)
        row = self._get_row(account_id, spec.key)
        if row is None or not row.storage_state_encrypted:
            return None
        try:
            raw = decrypt_value(row.storage_state_encrypted)
            return json.loads(raw)
        except Exception:
            logger.warning("平台登录态解密失败 account=%s platform=%s", account_id, spec.key, exc_info=True)
            return None

    def list_sessions(self, *, account_id: Any) -> list[dict[str, Any]]:
        """列出该账号全部平台的登录态（脱敏）。未登录的平台也会返回占位项。"""
        rows = {
            row.platform: row
            for row in self.db.session.query(PlatformSession)
            .filter(PlatformSession.owner_account_id == account_id)
            .all()
        }
        result: list[dict[str, Any]] = []
        for key, spec in PLATFORMS.items():
            row = rows.get(key)
            item = {
                "platform": key,
                "name": spec.name,
                "enabled": key in ENABLED_PLATFORMS,
                "logged_in": False,
                "status": "none",
                "device_id": "",
                "last_verified_at": None,
                "last_error": "",
                "qr_image": "",
                "qr_updated_at": None,
            }
            if row is not None:
                item.update(
                    {
                        "logged_in": row.status == "active" and bool(row.storage_state_encrypted),
                        "status": row.status,
                        "device_id": row.device_id or "",
                        "last_verified_at": row.last_verified_at.isoformat()
                        if row.last_verified_at
                        else None,
                        "last_error": row.last_error or "",
                        "qr_image": row.qr_image or "",
                        "qr_updated_at": row.qr_updated_at.isoformat() if row.qr_updated_at else None,
                    }
                )
            result.append(item)
        return result

    def get_session(self, *, account_id: Any, platform: str) -> dict[str, Any]:
        """取单个平台的脱敏状态。"""
        spec = get_platform_spec(platform)
        for item in self.list_sessions(account_id=account_id):
            if item["platform"] == spec.key:
                return item
        raise NotFoundException(f"平台 {spec.name} 未接入")

    # ── 内部 ────────────────────────────────────────────────────────────

    def _get_row(self, account_id: Any, platform: str) -> PlatformSession | None:
        return (
            self.db.session.query(PlatformSession)
            .filter(
                PlatformSession.owner_account_id == account_id,
                PlatformSession.platform == platform,
            )
            .one_or_none()
        )

    @staticmethod
    def to_public_dict(row: PlatformSession) -> dict[str, Any]:
        """脱敏输出（**绝不回传 cookie/加密串**）。

        例外：登录二维码（`qr_image`）是**给用户扫的公开图**，且仅在登录窗口打开期间存在，
        登录完成即清空——它不是凭据本身，回传给前端才能让用户在对话内直接扫码。
        """
        spec = PLATFORMS.get(row.platform)
        return {
            "platform": row.platform,
            "name": spec.name if spec else row.platform,
            "enabled": row.platform in ENABLED_PLATFORMS,
            "logged_in": row.status == "active" and bool(row.storage_state_encrypted),
            "status": row.status,
            "device_id": row.device_id or "",
            "last_verified_at": row.last_verified_at.isoformat() if row.last_verified_at else None,
            "last_error": row.last_error or "",
            "qr_image": row.qr_image or "",
            "qr_updated_at": row.qr_updated_at.isoformat() if row.qr_updated_at else None,
        }
