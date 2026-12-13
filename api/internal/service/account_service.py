import base64
import ipaddress
import json
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

from internal.context import current_app, has_request_context, request
from injector import inject
import requests
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from internal.exception import (
    FailException,
    NotFoundException,
    UnauthorizedException,
    ValidateErrorException,
)
from internal.extension.redis_extension import redis_client
from internal.lib.username_policy import (
    CN_TZ,
    USER_NO_GENERATE_FAILED_MESSAGE,
    generate_user_no,
    is_user_no,
    next_user_no_change_at,
    normalize_identifier,
    normalize_username,
    user_no_change_month,
    validate_user_no,
    validate_username,
)
from internal.model import Account, AccountOAuth, AccountSession, AdminUser
from pkg.password import (
    PASSWORD_HASH_VERSION_CURRENT,
    compare_password,
    hash_password,
    password_iterations_for_version,
    validate_password,
)
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .email_service import EmailService
from .jwt_service import JwtService


@inject
@dataclass
class AccountService(BaseService):
    """账号服务"""
    db: SQLAlchemy
    jwt_service: JwtService
    email_service: EmailService
    distribution_service = None
    SUPPORTED_OAUTH_PROVIDERS = ("github", "google")
    INVALID_CREDENTIALS_REASON_CODE = "INVALID_CREDENTIALS"
    ACCOUNT_EXISTS_REASON_CODE = "ACCOUNT_EXISTS"
    OAUTH_ONLY_ACCOUNT_REASON_CODE = "OAUTH_ONLY_ACCOUNT"
    LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60
    LOGIN_LOCK_SECONDS = 15 * 60
    MAX_LOGIN_FAILURE_PER_EMAIL = 5
    MAX_LOGIN_FAILURE_PER_IP = 20
    SESSION_EXPIRE_DAYS = 30
    # 客户端类型白名单（登录会话按它分环境隔离吊销；见 _resolve_client_type）
    CLIENT_TYPES = ("web", "desktop", "mobile")
    SESSION_TOUCH_INTERVAL_SECONDS = 5 * 60
    LOGIN_HISTORY_LIMIT = 20
    LOGIN_CHALLENGE_TTL_SECONDS = 10 * 60
    PHONE_PATTERN = re.compile(r"1[3-9]\d{9}")
    # 控制字符（含 NUL / 换行 / DEL）：入口即拒绝，避免下游 DB/邮件通道报 500
    CONTROL_CHAR_PATTERN = re.compile(r"[\x00-\x1f\x7f]")
    ACCOUNT_NAME_MAX_LENGTH = 255
    ACCOUNT_AVATAR_MAX_LENGTH = 255
    IP_LOCATION_CACHE_TTL_SECONDS = 24 * 60 * 60
    IP_LOCATION_LOOKUP_TIMEOUT_SECONDS = 3

    @classmethod
    def _login_identifier_fail_key(cls, identifier: str) -> str:
        return f"auth:login_fail:id:{identifier}"

    @classmethod
    def _login_ip_fail_key(cls, client_ip: str) -> str:
        return f"auth:login_fail:ip:{client_ip}"

    @classmethod
    def _login_identifier_lock_key(cls, identifier: str) -> str:
        return f"auth:login_lock:id:{identifier}"

    @classmethod
    def _login_ip_lock_key(cls, client_ip: str) -> str:
        return f"auth:login_lock:ip:{client_ip}"

    @classmethod
    def _login_challenge_key(cls, challenge_id: str) -> str:
        return f"auth:login_challenge:{challenge_id}"

    @classmethod
    def _ip_location_cache_key(cls, client_ip: str) -> str:
        return f"account:ip_location:{client_ip}"

    @classmethod
    def _normalize_email(cls, email: str) -> str:
        return (email or "").strip().lower()

    @classmethod
    def normalize_phone(cls, phone: str) -> str:
        """归一化手机号：去除 +86 前缀并去除空白。"""
        normalized = (phone or "").strip()
        if normalized.startswith("+86"):
            normalized = normalized[3:].strip()
        return normalized

    @classmethod
    def is_valid_phone(cls, phone: str) -> bool:
        """校验中国大陆手机号格式（11 位，1[3-9] 开头）。"""
        return cls.PHONE_PATTERN.fullmatch(cls.normalize_phone(phone)) is not None

    @classmethod
    def _normalize_username(cls, username: str) -> str:
        return normalize_username(username)

    @classmethod
    def _validate_username(cls, username: str) -> str:
        try:
            return validate_username(username)
        except ValueError as exc:
            raise FailException(str(exc)) from exc

    @classmethod
    def _ensure_no_control_chars(cls, value: str, *, field: str, label: str) -> str:
        """统一入口校验：拒绝控制字符（NUL/换行/DEL 等），避免下游 DB/邮件通道 500。"""
        normalized = str(value or "")
        if cls.CONTROL_CHAR_PATTERN.search(normalized):
            message = f"{label}包含非法控制字符"
            raise ValidateErrorException(message, {field: [message]})
        return normalized

    @staticmethod
    def _ensure_password_strength(password: str, *, field: str = "new_password") -> str:
        """密码强度**单一权威入口**：所有设置/修改/重置密码路径统一走 validate_password。"""
        normalized = str(password or "")
        try:
            validate_password(normalized)
        except ValueError as exc:
            message = str(exc)
            raise ValidateErrorException(message, {field: [message]})
        return normalized

    @classmethod
    def _normalize_account_name(cls, name: str) -> str:
        """昵称归一化：去空白、非空、≤255（DB varchar(255)）、拒绝控制字符。"""
        normalized = cls._ensure_no_control_chars(name, field="name", label="账号名称").strip()
        if not normalized:
            raise ValidateErrorException("账号名称不能为空", {"name": ["账号名称不能为空"]})
        if len(normalized) > cls.ACCOUNT_NAME_MAX_LENGTH:
            message = f"账号名称长度不能超过{cls.ACCOUNT_NAME_MAX_LENGTH}位"
            raise ValidateErrorException(message, {"name": [message]})
        return normalized

    @classmethod
    def _normalize_avatar(cls, avatar: str) -> str:
        """头像归一化：空串=清空头像；非空必须是 http/https URL 且 ≤255（DB varchar(255)）。"""
        normalized = cls._ensure_no_control_chars(avatar, field="avatar", label="头像地址").strip()
        if not normalized:
            return ""
        if len(normalized) > cls.ACCOUNT_AVATAR_MAX_LENGTH:
            message = f"头像地址长度不能超过{cls.ACCOUNT_AVATAR_MAX_LENGTH}位"
            raise ValidateErrorException(message, {"avatar": [message]})
        from urllib.parse import urlsplit

        parsed = urlsplit(normalized)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            message = "头像地址仅支持 http/https URL"
            raise ValidateErrorException(message, {"avatar": [message]})
        return normalized

    @classmethod
    def _now(cls) -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    @classmethod
    def _normalize_ip(cls, client_ip: str) -> str:
        normalized_ip = (client_ip or "").strip()
        if not normalized_ip or normalized_ip.lower() == "unknown":
            return ""
        return normalized_ip

    @classmethod
    def _mask_email(cls, email: str) -> str:
        from internal.lib.mask_utils import mask_email

        return mask_email(email)

    @classmethod
    def _resolve_client_ip(cls) -> str:
        if not has_request_context():
            return "unknown"

        forwarded_for = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if forwarded_for:
            return forwarded_for

        return (request.remote_addr or "").strip() or "unknown"

    @classmethod
    def _resolve_user_agent(cls) -> str:
        if not has_request_context():
            return "unknown"
        return (request.headers.get("User-Agent") or "").strip() or "unknown"

    @classmethod
    def _resolve_client_type(cls) -> str:
        """解析本次请求的**客户端类型**（web / desktop / mobile），用于登录会话隔离。

        优先级：显式请求头 `X-Client-Type`（桌面主进程 / 手机 App 注入）> User-Agent 兜底。

        UA 兜底**只认本产品**（2026-12-13 事故修复）：
        - `yujianwo-desktop` → desktop；
        - `yujianwo-mobile` / Capacitor / Android WebView（`; wv`）→ mobile；
        - 其它一律 `web` —— 包括 ZCode / VSCode / Slack 等 **其它 Electron 壳的内嵌浏览器**。
          历史实现「UA 含 electron 即 desktop」会把这类浏览器误判成桌面客户端，与真实
          桌面端同池互顶（实测 ZCode 内嵌浏览器登录后吊销了 yujianwo-desktop 会话）。
        - 手机浏览器（Android Chrome / iPhone Safari）也归 `web`：环境维度上它就是浏览器，
          与桌面浏览器靠 device_id 区分；只有 App 内置 WebView 才算 mobile。
        """
        raw = ""
        if has_request_context():
            raw = (request.headers.get("X-Client-Type") or "").strip().lower()
        if raw in cls.CLIENT_TYPES:
            return raw
        ua = cls._resolve_user_agent().lower()
        if "yujianwo-desktop" in ua:
            return "desktop"
        if "yujianwo-mobile" in ua or "capacitor" in ua or "; wv" in ua:
            return "mobile"
        return "web"

    @classmethod
    def _resolve_device_id(cls) -> str:
        """解析本次请求的设备标识（`X-Device-Id`，长度截断到列宽 128）。

        用途：登录吊销的**第二隔离维度**——同一 `client_type` 内按设备隔离，
        让「家里电脑 + 公司电脑」各自独立会话互不顶掉；同一台机器开多个标签页
        共用同一个 device_id（前端 localStorage 持久化），因此并行任务不受影响。

        为空（未上报）时退化为「同 client_type 单会话」的既有行为，
        不阻断登录——兼容尚未升级的客户端。
        """
        raw = ""
        try:
            if has_request_context():
                raw = str(request.headers.get("X-Device-Id") or "").strip()
        except Exception:
            raw = ""
        # 列宽 128：超长直接截断（device_id 由客户端生成，不应超长；防御恶意长串）
        return raw[:128]

    @classmethod
    def _resolve_local_ip_location(cls, client_ip: str) -> str:
        try:
            ip = ipaddress.ip_address(client_ip)
        except ValueError:
            return ""

        if ip.is_loopback:
            return "本机"
        if ip.is_private or ip.is_link_local:
            return "局域网"
        if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return "特殊地址"
        return ""

    @classmethod
    def _normalize_location_name(cls, location: str) -> str:
        return str(location or "").strip()

    @classmethod
    def _deduplicate_location_parts(cls, parts: list[str]) -> list[str]:
        deduplicated_parts: list[str] = []
        for part in parts:
            normalized_part = cls._normalize_location_name(part)
            if not normalized_part or normalized_part in deduplicated_parts:
                continue
            deduplicated_parts.append(normalized_part)
        return deduplicated_parts

    @classmethod
    def _is_domestic_location(cls, country: str, *parts: str) -> bool:
        normalized_country = cls._normalize_location_name(country)
        if normalized_country.startswith("中国") or normalized_country in ("香港", "澳门", "台湾"):
            return True

        china_suffixes = (
            "省",
            "市",
            "自治区",
            "特别行政区",
            "自治州",
            "地区",
            "盟",
            "区",
            "县",
        )
        return any(
            cls._normalize_location_name(part).endswith(china_suffixes)
            for part in parts
        )

    def _format_ip_location(self, payload: dict[str, Any]) -> str:
        country = self._normalize_location_name(payload.get("country", ""))
        region = self._normalize_location_name(payload.get("regionName", ""))
        city = self._normalize_location_name(payload.get("city", ""))
        district = self._normalize_location_name(
            payload.get("district")
            or payload.get("districtName")
            or payload.get("district_name")
            or "",
        )

        detail_parts = self._deduplicate_location_parts([region, city, district])
        if self._is_domestic_location(country, region, city, district):
            if detail_parts:
                return "".join(detail_parts)
            return country

        full_parts = self._deduplicate_location_parts([country, region, city, district])
        return " · ".join(full_parts)

    def _get_cached_ip_location(self, client_ip: str, cache_map: dict[str, str]) -> str:
        normalized_ip = self._normalize_ip(client_ip)
        if not normalized_ip:
            return ""

        if normalized_ip not in cache_map:
            cache_map[normalized_ip] = self.resolve_ip_location(normalized_ip)
        return cache_map[normalized_ip]

    @classmethod
    def _device_fields(cls, user_agent: str) -> dict[str, Any]:
        """会话/登录记录的结构化设备字段（展示层用它做细粒度渲染）。"""
        from internal.service.user_agent_parser import parse_user_agent

        parsed = parse_user_agent(user_agent)
        return {
            "device_name": parsed["device_label"],
            "client_kind": parsed["client_kind"],
            "browser": parsed["browser"],
            "os": parsed["os"],
            "device_model": parsed["device_model"],
        }

    def resolve_ip_location(self, client_ip: str) -> str:
        normalized_ip = self._normalize_ip(client_ip)
        if not normalized_ip:
            return ""

        local_location = self._resolve_local_ip_location(normalized_ip)
        if local_location:
            return local_location

        cache_key = self._ip_location_cache_key(normalized_ip)
        try:
            cached_value = redis_client.get(cache_key)
            if cached_value is not None:
                return cached_value.decode() if isinstance(cached_value, bytes) else str(cached_value)
        except Exception as e:
            logging.warning("读取 IP 地点缓存失败，已跳过: %s", e)

        location = ""
        try:
            response = requests.get(
                f"http://ip-api.com/json/{normalized_ip}?lang=zh-CN",
                timeout=self.IP_LOCATION_LOOKUP_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict) and payload.get("status") == "success":
                location = self._format_ip_location(payload)
        except Exception as e:
            logging.warning("查询 IP 地点失败，已跳过: %s", e)

        try:
            redis_client.setex(
                cache_key,
                timedelta(seconds=self.IP_LOCATION_CACHE_TTL_SECONDS),
                location,
            )
        except Exception as e:
            logging.warning("写入 IP 地点缓存失败，已跳过: %s", e)

        return location

    def _resolve_session_status(self, account_session: AccountSession, now: datetime | None = None) -> str:
        now = now or self._now()
        if account_session.revoked_at is not None:
            return "revoked"
        if account_session.expires_at and account_session.expires_at < now:
            return "expired"
        return "active"

    @classmethod
    def _log_session_storage_warning(cls, action: str, error: Exception) -> None:
        logging.warning("账号会话存储%s失败，已回退兼容模式: %s", action, error)

    def _rollback_session(self) -> None:
        rollback = getattr(self.db.session, "rollback", None)
        if callable(rollback):
            rollback()

    @classmethod
    def _build_legacy_session_id(cls, account_id: UUID | str) -> UUID:
        return uuid5(NAMESPACE_DNS, f"legacy-current-session:{account_id}")

    def _build_legacy_current_session(self, account: Account) -> dict[str, Any]:
        fallback_time = getattr(account, "last_login_at", None) or getattr(account, "created_at", None) or self._now()
        user_agent = self._resolve_user_agent()
        legacy_ip = getattr(account, "last_login_ip", "") or self._resolve_client_ip()

        return {
            "id": self._build_legacy_session_id(account.id),
            "current": True,
            "legacy": True,
            **self._device_fields(user_agent),
            "user_agent": user_agent,
            "ip": legacy_ip,
            "location": self.resolve_ip_location(legacy_ip),
            "created_at": fallback_time,
            "last_active_at": fallback_time,
            "expires_at": None,
        }

    def _build_legacy_login_history_item(self, account: Account) -> dict[str, Any]:
        fallback_time = getattr(account, "last_login_at", None) or getattr(account, "created_at", None) or self._now()
        user_agent = self._resolve_user_agent()
        legacy_ip = getattr(account, "last_login_ip", "") or self._resolve_client_ip()

        return {
            "id": self._build_legacy_session_id(account.id),
            "current": True,
            "legacy": True,
            **self._device_fields(user_agent),
            "user_agent": user_agent,
            "ip": legacy_ip,
            "location": self.resolve_ip_location(legacy_ip),
            "status": "legacy",
            "unusual_ip": self._is_unusual_login_ip(account, legacy_ip),
            "created_at": fallback_time,
            "last_active_at": fallback_time,
            "expires_at": None,
            "revoked_at": None,
        }

    def _is_unusual_login_ip(
        self,
        account: Account,
        client_ip: str,
        *,
        current_session_id: UUID | str | None = None,
    ) -> bool:
        normalized_ip = self._normalize_ip(client_ip)
        if not normalized_ip:
            return False

        prior_session_count = 0
        for account_session in self._list_account_sessions_for_read(account.id):
            if current_session_id and str(account_session.id) == str(current_session_id):
                continue

            prior_session_count += 1
            if self._normalize_ip(account_session.last_login_ip) == normalized_ip:
                return False

        return prior_session_count > 0

    def _list_account_sessions_for_read(self, account_id: UUID) -> list[AccountSession]:
        """读取账号会话列表；当会话表未就绪时回退为空列表。"""
        try:
            return list(self.get_account_sessions_by_account_id(account_id))
        except SQLAlchemyError as e:
            self._rollback_session()
            self._log_session_storage_warning("读取列表", e)
            return []

    def _is_new_login_device(self, account: Account, device_id: str) -> bool:
        """本次 device_id 是否**从未来过**（历史会话里没有，含已吊销会话）。

        登录挑战的「新设备」维度（2026-12-13 用户口径）：新设备登录必须二次验证，
        验证通过后会话会记录该 device_id，后续同设备登录不再触发。
        device_id 为空（旧客户端/未上报）时无法判定，返回 False（不因设备因素拦截）。
        """
        normalized = str(device_id or "").strip()
        if not normalized:
            return False
        for session in self._list_account_sessions_for_read(account.id):
            if str(getattr(session, "device_id", "") or "").strip() == normalized:
                return False
        return True

    def _login_challenge_risk_reason(self, account: Account, client_ip: str) -> str | None:
        """登录二次验证的**唯一判定入口**：返回风险原因，None 表示无需验证。

        - `new_device`：本次设备从未来过（仅对有过登录历史的账号生效，首次登录不拦）；
        - `new_ip`：沿用既有「异地/新 IP」判定（见 `_should_require_login_challenge`）。
        """
        if getattr(account, "last_login_at", None) and self._is_new_login_device(
            account, self._resolve_device_id()
        ):
            return "new_device"
        if self._should_require_login_challenge(account, client_ip):
            return "new_ip"
        return None

    def _should_require_login_challenge(self, account: Account, client_ip: str) -> bool:
        """根据登录风险决定是否需要额外邮箱验证码验证。"""
        normalized_ip = self._normalize_ip(client_ip)
        if not normalized_ip:
            return False

        if not getattr(account, "last_login_at", None):
            return False

        last_login_ip = self._normalize_ip(getattr(account, "last_login_ip", ""))
        if last_login_ip and last_login_ip == normalized_ip:
            return False

        if self._is_unusual_login_ip(account, normalized_ip):
            return True

        return bool(last_login_ip and last_login_ip != normalized_ip)

    def _collect_challenge_channels(self, account: Account) -> list[dict[str, Any]]:
        """收集账号可用的挑战验证通道（邮箱/手机号均要求已验证）。"""
        from internal.lib.mask_utils import mask_email, mask_phone
        from internal.service.auth_switch_service import get_auth_switches

        switches = get_auth_switches()
        channels: list[dict[str, Any]] = []
        email = self._normalize_email(getattr(account, "email", "") or "")
        if (
            switches.get("AUTH_EMAIL_ENABLED")
            and email
            and getattr(account, "email_verified_at", None)
        ):
            channels.append({"type": "email", "masked": mask_email(email), "email": email})
        phone = self.normalize_phone(getattr(account, "phone", "") or "")
        if (
            switches.get("AUTH_PHONE_ENABLED")
            and phone
            and getattr(account, "phone_verified_at", None)
        ):
            channels.append({"type": "phone", "masked": mask_phone(phone), "phone": phone})
        return channels

    def _load_login_challenge(self, challenge_id: str) -> dict[str, Any]:
        raw_payload = redis_client.get(self._login_challenge_key(challenge_id))
        if not raw_payload:
            raise FailException("登录验证已过期，请重新登录")

        try:
            payload = json.loads(raw_payload.decode() if isinstance(raw_payload, bytes) else raw_payload)
        except (TypeError, ValueError):
            redis_client.delete(self._login_challenge_key(challenge_id))
            raise FailException("登录验证已失效，请重新登录")

        channels = payload.get("channels") if isinstance(payload, dict) else None
        if (
            not isinstance(payload, dict)
            or not payload.get("account_id")
            or not isinstance(channels, list)
            or not channels
        ):
            redis_client.delete(self._login_challenge_key(challenge_id))
            raise FailException("登录验证已失效，请重新登录")

        return payload

    def _create_login_challenge(
        self,
        account: Account,
        *,
        risk_reason: str = "new_ip",
        channels: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        challenge_id = str(uuid4())
        challenge_key = self._login_challenge_key(challenge_id)
        channel_list = channels or []
        payload = {
            "account_id": str(account.id),
            "channels": channel_list,
            "target": None,
            "risk_reason": risk_reason,
            "created_at": int(self._now().replace(tzinfo=UTC).timestamp()),
        }

        redis_client.setex(
            challenge_key,
            timedelta(seconds=self.LOGIN_CHALLENGE_TTL_SECONDS),
            json.dumps(payload),
        )

        return {
            "challenge_required": True,
            "challenge_id": challenge_id,
            "challenge_type": "verification_code",
            "channels": channel_list,
            "risk_reason": risk_reason,
        }

    def _login_lock_remaining_seconds(self, identifier: str, client_ip: str) -> int:
        """返回登录锁剩余秒数（0=未锁定）。

        锁按 identifier + client_ip 两个维度检查；identifier 维度对**不存在的账号**
        同样生效，避免攻击者通过枚举探测账号是否存在。
        """
        try:
            remaining = 0
            for lock_key in (
                self._login_identifier_lock_key(identifier),
                self._login_ip_lock_key(client_ip),
            ):
                if not redis_client.exists(lock_key):
                    continue
                try:
                    ttl = int(redis_client.ttl(lock_key))
                except (TypeError, ValueError, AttributeError):
                    ttl = -1
                remaining = max(
                    remaining,
                    ttl if ttl > 0 else self.LOGIN_LOCK_SECONDS,
                )
            return remaining
        except Exception as e:
            logging.warning("读取登录锁状态失败，跳过登录锁校验: %s", e)
            return 0

    def _record_login_failure(self, identifier: str, client_ip: str) -> bool:
        """记录登录失败次数，超过阈值时加锁并返回是否已触发锁定。

        阈值语义：`MAX_LOGIN_FAILURE_PER_*` 是窗口内**允许**的最大失败次数，
        超过才锁定（第 6 次密码错误触发锁，第 7 次请求直接命中锁）。
        """
        lock_triggered = False
        try:
            identifier_fail_key = self._login_identifier_fail_key(identifier)
            identifier_fail_count = int(redis_client.incr(identifier_fail_key))
            if identifier_fail_count == 1:
                redis_client.expire(identifier_fail_key, self.LOGIN_FAILURE_WINDOW_SECONDS)
            if identifier_fail_count > self.MAX_LOGIN_FAILURE_PER_EMAIL:
                redis_client.setex(
                    self._login_identifier_lock_key(identifier),
                    timedelta(seconds=self.LOGIN_LOCK_SECONDS),
                    "1",
                )
                lock_triggered = True

            ip_fail_key = self._login_ip_fail_key(client_ip)
            ip_fail_count = int(redis_client.incr(ip_fail_key))
            if ip_fail_count == 1:
                redis_client.expire(ip_fail_key, self.LOGIN_FAILURE_WINDOW_SECONDS)
            if ip_fail_count > self.MAX_LOGIN_FAILURE_PER_IP:
                redis_client.setex(
                    self._login_ip_lock_key(client_ip),
                    timedelta(seconds=self.LOGIN_LOCK_SECONDS),
                    "1",
                )
                lock_triggered = True
        except Exception as e:
            logging.warning("记录登录失败次数失败，跳过防暴力破解计数: %s", e)
        return lock_triggered

    def _clear_login_failure(self, identifier: str, client_ip: str) -> None:
        try:
            redis_client.delete(
                self._login_identifier_fail_key(identifier),
                self._login_ip_fail_key(client_ip),
                self._login_identifier_lock_key(identifier),
                self._login_ip_lock_key(client_ip),
            )
        except Exception as e:
            logging.warning("清理登录失败计数失败: %s", e)

    def _fail_login(
        self,
        identifier: str,
        client_ip: str,
        *,
        message: str,
        reason_code: str,
    ) -> None:
        """记录一次登录失败；超过阈值时统一升级为锁定错误（避免各分支各写一套）。"""
        if self._record_login_failure(identifier, client_ip):
            raise FailException(
                "登录失败次数过多，账号已临时锁定，请15分钟后再试",
                {"retry_after": self.LOGIN_LOCK_SECONDS},
                reason_code="LOGIN_LOCKED",
            )
        raise FailException(message, reason_code=reason_code)

    def get_account(self, account_id: UUID) -> Account:
        """根据id获取指定的账号模型"""
        return self.get(Account, account_id)

    def login_methods(self) -> dict[str, bool]:
        from internal.service.auth_switch_service import get_auth_switches

        sw = get_auth_switches()
        return {
            "email_enabled": sw["AUTH_EMAIL_ENABLED"],
            "phone_enabled": sw["AUTH_PHONE_ENABLED"],
            "challenge_enabled": sw["AUTH_LOGIN_CHALLENGE_ENABLED"],
            # 分销开启时注册必须填邀请码：前端据此把「选填」改为「必填」，
            # 避免用户提交后才看到「注册需要填写邀请码」。
            "invite_required": self._get_distribution_service().is_enabled(),
        }

    def get_account_oauth_by_provider_name_and_openid(
            self,
            provider_name: str,
            openid: str,
    ) -> AccountOAuth:
        """根据传递的提供者名字+openid获取第三方授权认证记录"""
        return self.db.session.query(AccountOAuth).filter(
            AccountOAuth.provider == provider_name,
            AccountOAuth.openid == openid,
        ).one_or_none()

    def get_account_oauth_by_account_id_and_provider_name(
            self,
            account_id: UUID,
            provider_name: str,
    ) -> AccountOAuth:
        """根据账号id与 provider 获取绑定记录"""
        return self.db.session.query(AccountOAuth).filter(
            AccountOAuth.account_id == account_id,
            AccountOAuth.provider == provider_name,
        ).one_or_none()

    def get_account_oauths_by_account_id(self, account_id: UUID) -> list[AccountOAuth]:
        """根据账号 id 获取全部第三方绑定"""
        return self.db.session.query(AccountOAuth).filter(
            AccountOAuth.account_id == account_id,
        ).all()

    def get_account_by_email(self, email: str) -> Account:
        """根据传递的邮箱查询账号信息"""
        normalized_email = self._normalize_email(email)
        return self.db.session.query(Account).filter(
            Account.email == normalized_email,
        ).one_or_none()

    def get_account_by_username(self, username: str) -> Account:
        """根据用户名查询账号信息（英文大小写不敏感，中文按码位精确比对）。"""
        normalized_username = self._normalize_username(username)
        if not normalized_username:
            return None
        return self.db.session.query(Account).filter(
            func.lower(Account.username) == normalized_username.lower(),
        ).one_or_none()

    def get_account_by_user_no(self, user_no: str) -> Account:
        """根据用户ID查询账号信息（6~32 位数字、首位非 0）。"""
        normalized_user_no = str(user_no or "").strip()
        if not is_user_no(normalized_user_no):
            return None
        return self.db.session.query(Account).filter(
            Account.user_no == normalized_user_no,
        ).one_or_none()

    def get_account_by_phone(self, phone: str) -> Account:
        """根据手机号查询账号信息。"""
        normalized_phone = self.normalize_phone(phone)
        if not normalized_phone:
            return None
        return self.db.session.query(Account).filter(
            Account.phone == normalized_phone,
        ).one_or_none()

    def get_account_by_identifier(self, identifier: str) -> Account:
        """按登录标识查询账号：邮箱 / 用户ID / 用户名。

        - 含 ``@`` 按邮箱；
        - 合法用户ID（6~32 位数字、首位非 0）优先按用户ID，未命中再兼容历史纯数字用户名；
        - 其余按用户名（英文大小写不敏感）。
        """
        normalized_identifier = normalize_identifier(identifier)
        if not normalized_identifier:
            return None
        if "@" in normalized_identifier:
            return self.get_account_by_email(normalized_identifier)
        if is_user_no(normalized_identifier):
            account = self.get_account_by_user_no(normalized_identifier)
            if account is not None:
                return account
        return self.get_account_by_username(normalized_identifier)

    def get_account_session(self, session_id: UUID | str) -> AccountSession | None:
        """根据会话 id 获取账号会话。"""
        return self.get(AccountSession, session_id)

    def get_account_sessions_by_account_id(self, account_id: UUID) -> list[AccountSession]:
        """获取账号下的全部会话记录。"""
        return self.db.session.query(AccountSession).filter(
            AccountSession.account_id == account_id,
        ).order_by(
            AccountSession.last_active_at.desc(),
            AccountSession.created_at.desc(),
        ).all()

    def _user_no_exists(self, candidate: str, *, exclude_account_id=None) -> bool:
        """用户ID唯一性判定：同时避开已有用户ID与历史纯数字用户名（防登录歧义）。"""
        user_no_query = self.db.session.query(Account.id).filter(
            Account.user_no == candidate
        )
        username_query = self.db.session.query(Account.id).filter(
            func.lower(Account.username) == candidate
        )
        if exclude_account_id is not None:
            user_no_query = user_no_query.filter(Account.id != exclude_account_id)
            username_query = username_query.filter(Account.id != exclude_account_id)
        if user_no_query.first() is not None:
            return True
        return username_query.first() is not None

    def _generate_user_no(self) -> str:
        try:
            return generate_user_no(self._user_no_exists)
        except RuntimeError as exc:
            raise FailException(USER_NO_GENERATE_FAILED_MESSAGE) from exc

    def update_user_no(self, account: Account, user_no: str) -> Account:
        """用户自助修改用户ID。

        规则（2026-12-11 产品口径）：仅数字、6~32 位、首位非 0、全局不可重复；
        「一个月只能改一次」按北京时间自然月判定——同一自然月内第二次修改直接拒绝，
        次月 1 日 00:00（北京时间）起恢复。改成与当前相同的值不消耗当月额度。
        """
        try:
            candidate = validate_user_no(user_no)
        except ValueError as exc:
            message = str(exc)
            raise ValidateErrorException(message, {"user_no": [message]}) from exc

        current = str(account.user_no or "")
        if candidate == current:
            message = "新用户ID与当前用户ID相同"
            raise ValidateErrorException(message, {"user_no": [message]})

        now = self._now()
        changed_at = account.user_no_changed_at
        if changed_at is not None and user_no_change_month(changed_at) == user_no_change_month(now):
            next_change_at = next_user_no_change_at(changed_at)
            local_next = next_change_at.replace(tzinfo=UTC).astimezone(CN_TZ)
            message = (
                f"用户ID每月只能修改一次，{local_next.strftime('%Y-%m-%d')}（北京时间）后可再修改"
            )
            raise ValidateErrorException(message, {"user_no": [message]})

        if self._user_no_exists(candidate, exclude_account_id=account.id):
            message = "该用户ID已被占用，请换一个"
            raise ValidateErrorException(message, {"user_no": [message]})

        self.update(account, user_no=candidate, user_no_changed_at=now)
        return account

    def create_account(self, **kwargs) -> Account:
        """根据传递的键值对创建账号信息；未显式指定时自动分配 8 位用户ID。"""
        if "email" in kwargs:
            kwargs["email"] = self._normalize_email(kwargs["email"])
        if "username" in kwargs:
            kwargs["username"] = self._validate_username(kwargs["username"])
        if not str(kwargs.get("user_no") or "").strip():
            kwargs["user_no"] = self._generate_user_no()
        return self.create(Account, **kwargs)

    def create_account_session(
        self,
        account: Account,
        *,
        client_type: str | None = None,
        device_id: str | None = None,
    ) -> AccountSession:
        """创建新的账号登录会话。

        吊销隔离看两个维度（见 `revoke_other_account_sessions`）：
        `client_type`（跨端）+ `device_id`（同端多设备）。
        """
        now = self._now()
        return self.create(
            AccountSession,
            id=uuid4(),
            account_id=account.id,
            user_agent=self._resolve_user_agent(),
            client_type=client_type or self._resolve_client_type(),
            device_id=(device_id if device_id is not None else self._resolve_device_id()),
            last_login_ip=self._resolve_client_ip(),
            last_active_at=now,
            expires_at=now + timedelta(days=self.SESSION_EXPIRE_DAYS),
        )

    def update_password(self, password: str, account: Account) -> Account:
        """更新当前账号密码信息（所有设置密码路径共用的底层入口，强制强度校验）。"""
        password = self._ensure_password_strength(password)
        # 1.生成密码随机盐值
        salt = secrets.token_bytes(16)
        base64_salt = base64.b64encode(salt).decode()

        # 2.利用盐值和password进行加密（使用当前推荐迭代参数，写入 password_version=2）
        password_hashed = hash_password(password, salt)
        base64_password_hashed = base64.b64encode(password_hashed).decode()

        # 3.更新账号信息
        self.update_account(
            account,
            password=base64_password_hashed,
            password_salt=base64_salt,
            password_version=PASSWORD_HASH_VERSION_CURRENT,
            password_changed_at=self._now(),
        )
        # 密码变更后立即吊销该账号全部旧登录会话，旧 token 失效
        try:
            for account_session in self.get_account_sessions_by_account_id(account.id):
                if account_session.revoked_at is None:
                    self.update(account_session, revoked_at=self._now())
        except Exception:
            logging.warning("密码更新后吊销旧会话失败 account_id=%s", account.id, exc_info=True)

        return account

    def _rehash_account_password(self, password: str, account: Account) -> None:
        """登录成功后透明升级旧参数哈希：不视为密码变更，不吊销现有会话。"""
        salt = secrets.token_bytes(16)
        base64_salt = base64.b64encode(salt).decode()
        password_hashed = hash_password(password, salt)
        self.update_account(
            account,
            password=base64.b64encode(password_hashed).decode(),
            password_salt=base64_salt,
            password_version=PASSWORD_HASH_VERSION_CURRENT,
        )

    def change_password(self, account: Account, current_password: str, new_password: str) -> Account:
        """校验当前密码后更新密码；首次设置密码时允许不传当前密码。"""
        current_password = (current_password or "").strip()
        new_password = (new_password or "").strip()

        if account.is_password_set:
            if not current_password:
                raise FailException("请输入当前密码")
            if not compare_password(
                current_password,
                account.password,
                account.password_salt,
                iterations=password_iterations_for_version(
                    getattr(account, "password_version", 1)
                ),
            ):
                raise FailException("当前密码错误")

        if not new_password:
            raise FailException("新密码不能为空")

        if account.is_password_set and current_password == new_password:
            raise FailException("新密码不能与当前密码相同")

        # 先做强度校验再写入：避免 change_password 直接落到 update_password 才暴露错误
        self._ensure_password_strength(new_password)
        return self.update_password(new_password, account)

    def issue_credential(
        self,
        account: Account,
        *,
        session: AccountSession | None = None,
        update_login_metadata: bool = True,
        skip_login_alert: bool = False,
        revoke_previous_sessions: bool = False,
    ) -> dict[str, Any]:
        """为当前账号签发带会话标识的 JWT。"""
        self._ensure_account_enabled(account)
        now = self._now()
        expire_at_dt = now + timedelta(days=self.SESSION_EXPIRE_DAYS)
        client_ip = self._resolve_client_ip()
        user_agent = self._resolve_user_agent()
        client_type = self._resolve_client_type()
        device_id = self._resolve_device_id()
        is_new_session = session is None

        if session is None:
            try:
                session = self.create_account_session(
                    account, client_type=client_type, device_id=device_id
                )
            except SQLAlchemyError as e:
                self._log_session_storage_warning("创建", e)
                session = None

        if session is not None:
            try:
                self.update(
                    session,
                    user_agent=user_agent,
                    client_type=client_type,
                    device_id=device_id,
                    last_login_ip=client_ip,
                    last_active_at=now,
                    expires_at=expire_at_dt,
                    revoked_at=None,
                )
            except SQLAlchemyError as e:
                self._log_session_storage_warning("刷新", e)
                session = None
            if (
                session is not None
                and revoke_previous_sessions
                and str(device_id or "").strip()
            ):
                # 双层隔离吊销：同 client_type **且** 同 device_id 才算「同一环境」。
                # device_id 为空（旧客户端 / 请求头被 CORS 拦掉）时**不吊销任何会话**：
                # 否则一次登录会把同类型的所有设备全部踢下线（2026-12-13 实测）。
                # 「退出其它设备」是显式全量吊销，走 revoke-others 路由，不受此限。
                self.revoke_other_account_sessions(
                    account, session.id, client_type=client_type, device_id=device_id
                )

        expire_at = int(expire_at_dt.replace(tzinfo=UTC).timestamp())
        payload = {
            "sub": str(account.id),
            "iss": "llmops",
            "exp": expire_at,
        }
        if session is not None:
            payload["jti"] = str(session.id)
        access_token = self.jwt_service.generate_token(payload)

        if update_login_metadata:
            self.update(
                account,
                last_login_at=now,
                last_login_ip=client_ip,
            )

            current_session_id = getattr(session, "id", None)
            if (
                not skip_login_alert
                and is_new_session
                and self._is_unusual_login_ip(
                account,
                client_ip,
                current_session_id=current_session_id,
                )
            ):
                try:
                    self.email_service.send_login_alert_email(
                        account.email,
                        account_name=account.name or account.email,
                        client_ip=client_ip,
                        user_agent=user_agent,
                        login_at=now,
                    )
                except Exception as e:
                    logging.warning("发送异常登录提醒失败，已跳过: %s", e)

        return {
            "expire_at": expire_at,
            "access_token": access_token,
        }

    def validate_access_session(self, payload: dict[str, Any]) -> AccountSession | None:
        """校验当前 JWT 绑定的账号会话；无 `jti` 的 token 一律视为无效。"""
        session_id = payload.get("jti")
        account_id = payload.get("sub")
        if not session_id:
            return None

        try:
            UUID(str(session_id))
        except (TypeError, ValueError, AttributeError):
            raise UnauthorizedException("登录会话标识非法，请重新登录")

        try:
            account_session = self.get_account_session(session_id)
        except SQLAlchemyError as e:
            self._rollback_session()
            self._log_session_storage_warning("校验", e)
            return None

        if not account_session or str(account_session.account_id) != str(account_id):
            raise UnauthorizedException("登录会话不存在或已失效,请重新登录")

        if account_session.revoked_at is not None:
            # 会话被吊销的最常见原因是「同类型客户端在别处重新登录」（单会话互斥），
            # 或管理员强制下线/密码变更。原提示只有「已失效」，用户不知道是自己
            # 在手机/网页又登了一次把自己顶掉（2026-11-30 整晚测试实测困惑点）。
            raise UnauthorizedException(
                "登录已失效：可能是在其他设备或浏览器重新登录了同一类客户端。"
                "如非本人操作，请立即修改密码后重新登录"
            )

        expires_at = getattr(account_session, "expires_at", None)
        if expires_at and expires_at < self._now():
            raise UnauthorizedException("登录会话已过期,请重新登录")

        # 密码变更后，变更前创建的会话一律失效（即使未被显式吊销）
        try:
            account = self.get_account(account_session.account_id)
            password_changed_at = getattr(account, "password_changed_at", None)
            session_created_at = getattr(account_session, "created_at", None)
            # 精度对齐：account_session.created_at 列默认 CURRENT_TIMESTAMP(0)（秒级），
            # 而 password_changed_at 是应用侧微秒时间戳；直接比较会把"同一秒内新建的会话"
            # 误判为"早于改密"→ 新注册/刚登录的用户立刻 401（2026-10-05 实机验证）。
            # 两侧统一截断到秒后再比较，保留"改密前的旧会话失效"语义。
            if (
                password_changed_at is not None
                and session_created_at is not None
                and session_created_at.replace(microsecond=0)
                < password_changed_at.replace(microsecond=0)
            ):
                raise UnauthorizedException("密码已变更，请重新登录")
        except SQLAlchemyError:
            self._rollback_session()
            raise

        self.touch_account_session(account_session)
        return account_session

    def touch_account_session(self, account_session: AccountSession) -> AccountSession:
        """按固定间隔刷新会话活跃时间，避免每次请求都落库。"""
        now = self._now()
        last_active_at = getattr(account_session, "last_active_at", None)
        if (
            last_active_at is not None
            and (now - last_active_at).total_seconds() < self.SESSION_TOUCH_INTERVAL_SECONDS
            and getattr(account_session, "last_login_ip", "") == self._resolve_client_ip()
            and getattr(account_session, "user_agent", "") == self._resolve_user_agent()
        ):
            return account_session

        try:
            self.update(
                account_session,
                last_active_at=now,
                last_login_ip=self._resolve_client_ip(),
                user_agent=self._resolve_user_agent(),
            )
        except SQLAlchemyError as e:
            self._rollback_session()
            self._log_session_storage_warning("更新活跃时间", e)
        return account_session

    def get_account_oauth_bindings(self, account: Account) -> list[dict[str, Any]]:
        """返回当前账号固定支持的第三方绑定状态。"""
        binding_map = {
            item.provider: item
            for item in self.get_account_oauths_by_account_id(account.id)
        }

        result = []
        for provider_name in self.SUPPORTED_OAUTH_PROVIDERS:
            binding = binding_map.get(provider_name)
            result.append({
                "provider": provider_name,
                "bound": binding is not None,
                "bound_at": binding.created_at if binding else None,
            })
        return result

    def update_account(self, account: Account, **kwargs) -> Account:
        """根据传递的信息更新账号（name/avatar 统一在此做边界校验，路由与工具共用）。"""
        if "name" in kwargs:
            kwargs["name"] = self._normalize_account_name(kwargs["name"])
        if "avatar" in kwargs:
            kwargs["avatar"] = self._normalize_avatar(kwargs["avatar"])
        self.update(account, **kwargs)
        return account

    def get_account_sessions(
        self,
        account: Account,
        current_session_id: UUID | str | None = None,
    ) -> list[dict[str, Any]]:
        """返回当前账号有效会话列表。"""
        sessions = []
        now = self._now()
        ip_location_cache: dict[str, str] = {}
        for account_session in self._list_account_sessions_for_read(account.id):
            if account_session.revoked_at is not None:
                continue
            if account_session.expires_at and account_session.expires_at < now:
                continue

            sessions.append({
                "id": account_session.id,
                "current": bool(current_session_id) and str(account_session.id) == str(current_session_id),
                "legacy": False,
                **self._device_fields(account_session.user_agent),
                "user_agent": account_session.user_agent or "unknown",
                "ip": account_session.last_login_ip or "",
                "location": self._get_cached_ip_location(account_session.last_login_ip, ip_location_cache),
                "created_at": account_session.created_at,
                "last_active_at": account_session.last_active_at,
                "expires_at": account_session.expires_at,
            })

        if current_session_id is None:
            sessions.append(self._build_legacy_current_session(account))

        sessions.sort(
            key=lambda item: (
                item.get("current", False),
                item.get("last_active_at") or datetime.min,
                item.get("created_at") or datetime.min,
            ),
            reverse=True,
        )
        return sessions

    def get_account_login_history(
        self,
        account: Account,
        current_session_id: UUID | str | None = None,
        *,
        status: str = "all",
        search: str = "",
        current_page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        """返回当前账号最近的登录历史，并标记首次出现的新 IP。"""
        page_size = self.LOGIN_HISTORY_LIMIT if page_size is None else page_size
        all_sessions = self._list_account_sessions_for_read(account.id)
        chronological_sessions = sorted(
            all_sessions,
            key=lambda item: (
                item.created_at or datetime.min,
                item.last_active_at or datetime.min,
                str(item.id),
            ),
        )

        seen_ips: set[str] = set()
        prior_session_count = 0
        unusual_ip_map: dict[str, bool] = {}
        for account_session in chronological_sessions:
            normalized_ip = self._normalize_ip(account_session.last_login_ip)
            unusual_ip = bool(prior_session_count > 0 and normalized_ip and normalized_ip not in seen_ips)
            unusual_ip_map[str(account_session.id)] = unusual_ip
            if normalized_ip:
                seen_ips.add(normalized_ip)
            prior_session_count += 1

        now = self._now()
        history = []
        ip_location_cache: dict[str, str] = {}
        recent_sessions = sorted(
            all_sessions,
            key=lambda item: (
                item.created_at or datetime.min,
                item.last_active_at or datetime.min,
                str(item.id),
            ),
            reverse=True,
        )

        for account_session in recent_sessions:
            history.append({
                "id": account_session.id,
                "current": bool(current_session_id) and str(account_session.id) == str(current_session_id),
                "legacy": False,
                **self._device_fields(account_session.user_agent),
                "user_agent": account_session.user_agent or "unknown",
                "ip": account_session.last_login_ip or "",
                "location": self._get_cached_ip_location(account_session.last_login_ip, ip_location_cache),
                "status": self._resolve_session_status(account_session, now),
                "unusual_ip": unusual_ip_map.get(str(account_session.id), False),
                "created_at": account_session.created_at,
                "last_active_at": account_session.last_active_at,
                "expires_at": account_session.expires_at,
                "revoked_at": account_session.revoked_at,
            })

        if current_session_id is None:
            history.insert(0, self._build_legacy_login_history_item(account))

        normalized_status = (status or "all").strip().lower() or "all"
        normalized_search = (search or "").strip().lower()
        if normalized_status != "all":
            history = [item for item in history if str(item.get("status", "")).lower() == normalized_status]
        if normalized_search:
            history = [
                item for item in history
                if normalized_search in str(item.get("device_name", "")).lower()
                or normalized_search in str(item.get("user_agent", "")).lower()
                or normalized_search in str(item.get("ip", "")).lower()
                or normalized_search in str(item.get("location", "")).lower()
            ]

        total = len(history)
        safe_current_page = max(current_page or 1, 1)
        safe_page_size = max(page_size or self.LOGIN_HISTORY_LIMIT, 1)
        start = (safe_current_page - 1) * safe_page_size
        end = start + safe_page_size

        return {
            "history": history[start:end],
            "total": total,
            "current_page": safe_current_page,
            "page_size": safe_page_size,
        }

    def revoke_account_session(
        self,
        account: Account,
        session_id: UUID | str,
        *,
        current_session_id: UUID | str | None = None,
        allow_current: bool = False,
    ) -> AccountSession:
        """撤销指定账号会话。"""
        account_session = self.get_account_session(session_id)
        if not account_session or str(account_session.account_id) != str(account.id):
            raise NotFoundException("登录会话不存在")

        if (
            not allow_current
            and current_session_id is not None
            and str(account_session.id) == str(current_session_id)
        ):
            raise FailException("当前设备请使用退出登录操作")

        if account_session.revoked_at is None:
            self.update(account_session, revoked_at=self._now())

        return account_session

    def revoke_other_account_sessions(
        self,
        account: Account,
        current_session_id: UUID | str | None,
        *,
        client_type: str | None = None,
        device_id: str | None = None,
    ) -> int:
        """撤销当前账号除当前会话外的有效会话。

        **两个隔离维度，缺一不可**：

        - `client_type`（web / desktop / mobile）：跨端不互顶。
          网页登录不该把桌面端顶下线（否则桌面端设备注册 401、本机能力整条不可用）。
        - `device_id`：同一 `client_type` 内按设备隔离。
          「家里电脑 + 公司电脑」都是 web，但设备不同 → 各自独立会话、互不顶掉。
          同一台机器开多个标签页共用同一 device_id（同一 token）→ 并行任务不受影响。

        两者都为空时撤销全部（设备管理页「退出其它设备」的显式语义）。

        兼容：传入 `device_id` 但会话行里 `device_id` 为空（历史数据/客户端未上报）时，
        该行视为「同类型不同设备」→ **不顶掉**。宁可多留一个旧会话（有过期时间兜底），
        也不要因为一处 DID 缺失而误踢用户（这类误踢极难自查）。
        """
        if not current_session_id:
            raise FailException("当前登录凭证较旧，请重新登录后再管理设备")

        normalized_device = str(device_id or "").strip()
        revoked_count = 0
        for account_session in self.get_account_sessions_by_account_id(account.id):
            if str(account_session.id) == str(current_session_id):
                continue
            if account_session.revoked_at is not None:
                continue
            if account_session.expires_at and account_session.expires_at < self._now():
                continue
            if client_type and str(getattr(account_session, "client_type", "") or "") != client_type:
                continue
            if normalized_device:
                existing_device = str(getattr(account_session, "device_id", "") or "").strip()
                if existing_device != normalized_device:
                    # 设备不同（或旧行无 device_id）→ 保留，不顶掉
                    continue
            self.update(account_session, revoked_at=self._now())
            revoked_count += 1

        return revoked_count

    def send_change_email_code(self, account: Account, email: str) -> None:
        """向新邮箱发送换绑验证码。"""
        normalized_email = self._normalize_email(email)
        if normalized_email == self._normalize_email(account.email):
            raise FailException("新邮箱不能与当前邮箱相同")

        existing_account = self.get_account_by_email(normalized_email)
        if existing_account and str(existing_account.id) != str(account.id):
            raise FailException("该邮箱已被其他账号使用")

        self.email_service.send_change_email_code(normalized_email)

    def update_email(
        self,
        account: Account,
        email: str,
        code: str,
        current_password: str = "",
    ) -> Account:
        """校验验证码后更新当前账号邮箱。"""
        normalized_email = self._normalize_email(email)
        if normalized_email == self._normalize_email(account.email):
            raise FailException("新邮箱不能与当前邮箱相同")

        existing_account = self.get_account_by_email(normalized_email)
        if existing_account and str(existing_account.id) != str(account.id):
            raise FailException("该邮箱已被其他账号使用")

        if account.is_password_set:
            current_password = (current_password or "").strip()
            if not current_password:
                raise FailException("换绑邮箱前请输入当前密码")
            if not compare_password(
                current_password,
                account.password,
                account.password_salt,
                iterations=password_iterations_for_version(
                    getattr(account, "password_version", 1)
                ),
            ):
                raise FailException("当前密码错误")

        if not self.email_service.verify_change_email_code(normalized_email, code):
            raise FailException("验证码错误或已过期")

        return self.update_account(account, email=normalized_email)

    @staticmethod
    def _ensure_account_enabled(account: Account) -> None:
        # deleted=历史不可逆注销；recycled=已删除进回收站（锁定，可恢复）——两者均禁止登录
        if getattr(account, "is_deleted", False) or getattr(account, "is_recycled", False):
            raise FailException("账号已删除，无法登录")
        if getattr(account, "is_disabled", False):
            raise FailException("账号已被禁用")

    def _ensure_account_not_admin_bound(self, account: Account) -> None:
        """管理员绑定的账号不允许在用户端登录，确保 admin 与用户身份完全隔离。"""
        bound = (
            self.db.session.query(AdminUser)
            .filter(AdminUser.account_id == account.id)
            .first()
        )
        if bound is not None:
            raise FailException("该账号已绑定管理员身份，请前往管理端登录")

    def _log_challenge_skipped(self, account: Account, client_ip: str, user_agent: str = "") -> None:
        """记录无可用通道跳过异地登录挑战的安全日志（结构化字段）。"""
        current_app.logger.warning(
            "auth_security event=challenge_skipped_no_channel account_id=%s ip=%s user_agent=%s",
            account.id,
            client_ip,
            user_agent or self._resolve_user_agent(),
        )

    def begin_login(self, account: Account) -> dict[str, Any]:
        """根据登录风险返回授权凭证或二次验证挑战。"""
        self._ensure_account_enabled(account)
        self._ensure_account_not_admin_bound(account)
        client_ip = self._resolve_client_ip()

        from internal.service.auth_switch_service import get_auth_switches

        switches = get_auth_switches()
        if not switches.get("AUTH_LOGIN_CHALLENGE_ENABLED"):
            return self._complete_login(account, challenge_policy="skip")
        risk_reason = self._login_challenge_risk_reason(account, client_ip)
        if not risk_reason:
            return self.issue_credential(account, revoke_previous_sessions=True)

        channels = self._collect_challenge_channels(account)
        if not channels:
            # 没绑已验证的邮箱/手机：不验证直接放行（否则用户会被卡死在登录页）
            self._log_challenge_skipped(account, client_ip)
            return self._complete_login(account, challenge_policy="skip")
        return self._create_login_challenge(
            account, risk_reason=risk_reason, channels=channels
        )

    def send_login_challenge_code(self, challenge_id: str, *, channel: str) -> dict[str, Any]:
        """按指定通道发送登录挑战验证码，并将实际目标写入 challenge payload。"""
        payload = self._load_login_challenge(challenge_id)
        channels = payload.get("channels") or []
        channel_info = next((c for c in channels if c.get("type") == channel), None)
        if channel_info is None:
            raise FailException("验证通道无效，请刷新后重试")

        from internal.service.auth_switch_service import get_auth_switches

        switches = get_auth_switches()
        account = self.get_account(payload["account_id"])
        if not account:
            raise FailException("账号不存在")

        if channel == "phone":
            if not switches.get("AUTH_PHONE_ENABLED"):
                raise FailException("手机号通道未开启")
            phone = self.normalize_phone(
                channel_info.get("phone") or getattr(account, "phone", "") or ""
            )
            if not phone:
                raise FailException("验证通道无效，请刷新后重试")
            self.email_service.send_code(
                self.email_service.LOGIN_CHALLENGE_SCENE,
                phone=phone,
            )
            payload["target"] = phone
        elif channel == "email":
            if not switches.get("AUTH_EMAIL_ENABLED"):
                raise FailException("邮箱通道未开启")
            email = self._normalize_email(
                channel_info.get("email") or getattr(account, "email", "") or ""
            )
            if not email:
                raise FailException("验证通道无效，请刷新后重试")
            self.email_service.send_code(
                self.email_service.LOGIN_CHALLENGE_SCENE,
                email=email,
            )
            payload["target"] = email
        else:
            raise FailException("验证通道无效，请刷新后重试")

        redis_client.setex(
            self._login_challenge_key(challenge_id),
            timedelta(seconds=self.LOGIN_CHALLENGE_TTL_SECONDS),
            json.dumps(payload),
        )

        return {
            "challenge_id": challenge_id,
            "channel": channel,
            "masked": channel_info.get("masked", ""),
        }

    def resend_login_challenge(self, challenge_id: str, *, channel: str) -> dict[str, Any]:
        """重发登录二次验证验证码（channel 必填）。"""
        return self.send_login_challenge_code(challenge_id, channel=channel)

    def verify_login_challenge(
        self,
        challenge_id: str,
        code: str,
        *,
        channel: str = "",
    ) -> dict[str, Any]:
        """完成登录二次验证并签发正式凭证。"""
        payload = self._load_login_challenge(challenge_id)
        channels = payload.get("channels") or []
        resolved_channel = channel or (channels[0].get("type") if channels else "")
        if resolved_channel not in ("email", "phone"):
            raise FailException("验证通道无效，请刷新后重试")

        account = self.get_account(payload["account_id"])
        if not account:
            raise FailException("账号不存在")

        target = payload.get("target")
        if resolved_channel == "phone":
            contact = self.normalize_phone(
                target if self.is_valid_phone(target) else getattr(account, "phone", "") or ""
            )
        else:
            contact = (
                target
                if target and "@" in target
                else self._normalize_email(getattr(account, "email", "") or "")
            )
        if not contact:
            raise FailException("验证通道无效，请刷新后重试")

        if not self.email_service.verify_code(
            self.email_service.LOGIN_CHALLENGE_SCENE,
            code,
            scene=self.email_service.LOGIN_CHALLENGE_SCENE,
            contact=contact,
        ):
            raise FailException("验证码错误或已过期")

        redis_client.delete(self._login_challenge_key(challenge_id))
        return self.issue_credential(
            account,
            skip_login_alert=True,
            revoke_previous_sessions=True,
        )

    def _build_oauth_only_login_message(self, account: Account) -> str:
        """为仅支持第三方登录的账号构建提示文案。"""
        provider_codes = self._get_oauth_provider_codes(account)
        provider_names = [self._oauth_provider_display_name(provider_code) for provider_code in provider_codes]
        deduplicated_provider_names = [item for item in provider_names if item]

        if not deduplicated_provider_names:
            return "该账号尚未设置密码，请使用第三方登录方式登录"

        if len(deduplicated_provider_names) == 1:
            return f"该账号尚未设置密码，请使用{deduplicated_provider_names[0]}登录"

        provider_text = " / ".join(deduplicated_provider_names)
        return f"该账号尚未设置密码，请使用{provider_text}登录"

    @classmethod
    def _oauth_provider_display_name(cls, provider_code: str) -> str:
        normalized_provider_code = str(provider_code or "").strip().lower()
        if normalized_provider_code == "google":
            return "Google"
        if normalized_provider_code == "github":
            return "GitHub"
        return ""

    def _get_oauth_provider_codes(self, account: Account) -> list[str]:
        oauth_bindings = self.get_account_oauths_by_account_id(account.id)
        provider_codes: list[str] = []
        for binding in oauth_bindings:
            provider_code = str(getattr(binding, "provider", "") or "").strip().lower()
            if provider_code not in self.SUPPORTED_OAUTH_PROVIDERS:
                continue
            if provider_code in provider_codes:
                continue
            provider_codes.append(provider_code)
        return provider_codes

    def _ensure_register_account_available(self, email: str, username: str = "") -> tuple[str, str]:
        normalized_email = self._normalize_email(email)
        normalized_username = self._validate_username(username)
        account = self.get_account_by_email(normalized_email)
        if account:
            if not account.is_password_set:
                raise FailException(
                    self._build_oauth_only_login_message(account),
                    data={"providers": self._get_oauth_provider_codes(account)},
                    reason_code=self.OAUTH_ONLY_ACCOUNT_REASON_CODE,
                )
            raise FailException(
                "账号已存在，请直接登录",
                reason_code=self.ACCOUNT_EXISTS_REASON_CODE,
            )
        if normalized_username and self.get_account_by_username(normalized_username):
            raise FailException("用户名已存在，请更换后重试", reason_code=self.ACCOUNT_EXISTS_REASON_CODE)
        return normalized_email, normalized_username

    def _get_distribution_service(self):
        if self.distribution_service is None:
            from internal.service.distribution_service import DistributionService

            self.distribution_service = DistributionService(session=self.db.session)
        return self.distribution_service

    def distribution_invite_required(self) -> bool:
        """分销开启时所有自助注册路径必须填写邀请码（唯一判据）。

        第三方 OAuth 首次登录、手机号注册等非「用户名/邮箱注册」路径也复用本判据，
        避免开关只对部分入口生效。
        """
        return self._get_distribution_service().is_enabled()

    def _validate_invite_code(self, invite_code: str):
        """分销开启时校验邀请码；关闭时可空。返回解析到的邀请人 Account 或 None。"""
        code = (invite_code or "").strip()
        distribution = self._get_distribution_service()
        if not code:
            if distribution.is_enabled():
                raise FailException("注册需要填写邀请码")
            return None
        inviter = distribution.resolve_inviter_by_code(code)
        if inviter is None:
            raise FailException("邀请码无效或邀请人不可用")
        return inviter

    def _bind_inviter_and_code(self, account: Account, inviter, invite_code: str) -> None:
        distribution = self._get_distribution_service()
        distribution.ensure_referral_code(account.id)
        if inviter is not None:
            distribution.bind_superior(account.id, inviter.id, source="register")

    def prepare_register(self, email: str, password: str, username: str = "") -> None:
        """为未注册邮箱发送注册验证码（先校验密码强度，避免弱密码白耗验证码）。"""
        self._ensure_password_strength(password)
        normalized_email, _ = self._ensure_register_account_available(email, username)
        self.email_service.send_register_code(normalized_email)

    def direct_register(
        self,
        username: str,
        password: str,
        invite_code: str = "",
        phone: str = "",
        phone_code: str = "",
    ) -> dict[str, Any]:
        """直接注册（无需邮箱验证码；注册强制手机号开关开启时需手机号+注册验证码）。"""
        # 密码强度优先校验：避免弱密码走到建号之后才失败，留下半创建账号
        self._ensure_password_strength(password)
        inviter = self._validate_invite_code(invite_code)
        verified_phone = self.ensure_registration_phone_requirement(phone, phone_code)
        normalized_username = self._validate_username(username)
        if self.get_account_by_username(normalized_username):
            raise FailException("用户名已存在，请更换后重试", reason_code=self.ACCOUNT_EXISTS_REASON_CODE)
        account = self.create_account(
            username=normalized_username,
            name=normalized_username,
            **(
                {"phone": verified_phone, "phone_verified_at": self._now()}
                if verified_phone
                else {}
            ),
        )
        self._bind_inviter_and_code(account, inviter, invite_code)
        self.update_password(password, account)
        return self.begin_login(account)

    def register_by_email_code(
        self,
        email: str,
        password: str,
        code: str,
        username: str = "",
        invite_code: str = "",
        phone: str = "",
        phone_code: str = "",
    ) -> dict[str, Any]:
        """校验注册验证码后创建账号并直接登录（注册强制手机号开关开启时需手机号+注册验证码）。"""
        # 密码强度优先校验：不消耗验证码，也不留下半创建账号
        self._ensure_password_strength(password)
        inviter = self._validate_invite_code(invite_code)
        verified_phone = self.ensure_registration_phone_requirement(phone, phone_code)
        normalized_email, normalized_username = self._ensure_register_account_available(email, username)

        if not self.email_service.verify_register_code(normalized_email, code):
            raise FailException("验证码错误或已过期")

        display_name = normalized_username or normalized_email.split("@", 1)[0]
        account = self.create_account(
            email=normalized_email,
            username=normalized_username,
            name=display_name,
            **(
                {"phone": verified_phone, "phone_verified_at": self._now()}
                if verified_phone
                else {}
            ),
        )
        self._bind_inviter_and_code(account, inviter, invite_code)
        self.update_password(password, account)
        return self.begin_login(account)

    def password_login(self, identifier: str, password: str) -> dict[str, Any]:
        """根据传递的账号标识和密码登录账号（含防暴力破解锁定）。"""
        normalized_identifier = self._ensure_no_control_chars(
            normalize_identifier(identifier), field="identifier", label="登录账号"
        )
        client_ip = self._resolve_client_ip()

        # 1.先查锁：锁定期间即使密码正确也拒绝，并返回明确剩余时间
        lock_remaining = self._login_lock_remaining_seconds(normalized_identifier, client_ip)
        if lock_remaining > 0:
            minutes = max(1, (lock_remaining + 59) // 60)
            raise FailException(
                f"登录失败次数过多，请{minutes}分钟后再试",
                {"retry_after": lock_remaining},
                reason_code="LOGIN_LOCKED",
            )

        account = self.get_account_by_identifier(normalized_identifier)
        if not account and self.PHONE_PATTERN.fullmatch(self.normalize_phone(normalized_identifier)):
            from internal.service.auth_switch_service import get_auth_switches

            if get_auth_switches()["AUTH_PHONE_ENABLED"]:
                account = self.get_account_by_phone(normalized_identifier)
        if not account:
            compare_password(password, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "AAAAAAAAAAAAAAAAAAAAAAAA")
            # 账号不存在也计数：按 identifier 维度累计，防止枚举探测
            self._fail_login(
                normalized_identifier, client_ip,
                message="账号不存在", reason_code="ACCOUNT_NOT_FOUND",
            )

        self._ensure_account_enabled(account)

        if not account.is_password_set:
            compare_password(password, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "AAAAAAAAAAAAAAAAAAAAAAAA")
            self._fail_login(
                normalized_identifier, client_ip,
                message="账号不存在", reason_code="ACCOUNT_NOT_FOUND",
            )

        # 2.校验账号密码是否正确（按哈希版本选择迭代次数，兼容存量 10k 迭代哈希）
        if not compare_password(
            password,
            account.password,
            account.password_salt,
            iterations=password_iterations_for_version(
                getattr(account, "password_version", 1)
            ),
        ):
            self._fail_login(
                normalized_identifier, client_ip,
                message="密码错误", reason_code="INVALID_PASSWORD",
            )

        # 2.1 登录成功后清除失败计数与临时锁
        self._clear_login_failure(normalized_identifier, client_ip)

        # 2.2 登录成功后透明升级旧参数密码哈希（不吊销现有会话）
        self._rehash_account_password_if_outdated(account, password)

        # 2.3 密码校验通过即证明持有该登录标识，顺带写入对应验证态（写入失败不阻断登录）
        now = self._now()
        try:
            account_phone = self.normalize_phone(getattr(account, "phone", "") or "")
            if account_phone and self.PHONE_PATTERN.fullmatch(self.normalize_phone(normalized_identifier)):
                if not getattr(account, "phone_verified_at", None):
                    self.update(account, phone_verified_at=now)
            elif self._normalize_email(getattr(account, "email", "") or "") == self._normalize_email(normalized_identifier):
                if not getattr(account, "email_verified_at", None):
                    self.update(account, email_verified_at=now)
        except Exception as e:
            logging.warning("密码登录后写入验证态失败，已跳过: %s", e)

        # 3.根据登录风险返回授权凭证或二次验证挑战
        return self.begin_login(account)

    def _rehash_account_password_if_outdated(self, account: Account, password: str) -> None:
        """登录成功后透明升级旧参数哈希：若密码版本低于当前版本则重新哈希并原地升级。"""
        if int(getattr(account, "password_version", 1) or 1) >= PASSWORD_HASH_VERSION_CURRENT:
            return
        self._rehash_account_password(password, account)

    def _set_password(self, account: Account, password: str) -> None:
        """为账号设置密码（复用 update_password 的盐值与哈希逻辑）。"""
        self.update_password(password, account)

    def _complete_login(self, account: Account, challenge_policy: str = "auto") -> dict[str, Any]:
        """统一登录签发：验证码登录视为强验证，跳过新 IP 挑战；密码登录保持自动判定。"""
        self._ensure_account_enabled(account)
        self._ensure_account_not_admin_bound(account)
        if challenge_policy == "skip":
            return self.issue_credential(account, revoke_previous_sessions=True)
        return self.begin_login(account)

    def _verify_phone_code(self, phone: str, code: str) -> None:
        if not self.email_service.verify_code(
            "", code, scene=self.email_service.PHONE_LOGIN_SCENE, contact=phone
        ):
            raise FailException("验证码错误或已过期")

    def send_bind_phone_code(self, account: Account, *, phone: str) -> str:
        """向待绑定手机号发送绑定验证码。"""
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_PHONE_ENABLED"]:
            raise FailException("手机号通道未开启，请联系管理员")
        normalized_phone = self.normalize_phone(phone)
        if not self.is_valid_phone(normalized_phone):
            raise FailException("手机号格式不正确")
        existing_account = self.get_account_by_phone(normalized_phone)
        if existing_account and str(existing_account.id) != str(account.id):
            raise FailException("该手机号已绑定其他账户")
        return self.email_service.send_code(self.email_service.PHONE_BIND_SCENE, phone=normalized_phone)

    def bind_phone(self, account: Account, *, phone: str, code: str) -> None:
        """校验通道开关、手机号格式/占用与验证码后，为当前账号绑定手机号。"""
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_PHONE_ENABLED"]:
            raise FailException("手机号通道未开启，请联系管理员")
        normalized_phone = self.normalize_phone(phone)
        if not self.is_valid_phone(normalized_phone):
            message = "手机号格式不正确"
            raise ValidateErrorException(message, {"phone": [message]})
        existing_account = self.get_account_by_phone(normalized_phone)
        if existing_account and str(existing_account.id) != str(account.id):
            raise FailException("该手机号已绑定其他账户")
        # 验证码一次性消费：verify_code 成功后立即删除 Redis 中的 code
        if not self.email_service.verify_code(
            "", str(code or "").strip(), scene=self.email_service.PHONE_BIND_SCENE, contact=normalized_phone
        ):
            raise FailException("验证码错误或已过期")
        self.update(account, phone=normalized_phone, phone_verified_at=self._now())

    def unbind_phone(self, account: Account, *, code: str) -> None:
        """校验通道开关与验证码后解绑当前账号手机号。"""
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_PHONE_ENABLED"]:
            raise FailException("手机号通道未开启，请联系管理员")
        current_phone = self.normalize_phone(getattr(account, "phone", "") or "")
        if not current_phone:
            raise FailException("当前未绑定手机号")
        if not getattr(account, "email", "") and not account.is_password_set:
            raise FailException("请先设置邮箱或密码再解绑手机号")
        if not self.email_service.verify_code(
            "", str(code or "").strip(), scene=self.email_service.PHONE_BIND_SCENE, contact=current_phone
        ):
            raise FailException("验证码错误或已过期")
        self.update(account, phone="", phone_verified_at=None)

    def send_verify_email_code(self, account: Account) -> str:
        """向当前账号邮箱发送验证码。"""
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_EMAIL_ENABLED"]:
            raise FailException("邮箱通道未开启，请联系管理员")
        if not getattr(account, "email", ""):
            raise FailException("尚未填写邮箱，请先在安全设置中绑定邮箱")
        return self.email_service.send_code(
            self.email_service.EMAIL_VERIFY_SCENE,
            email=self._normalize_email(account.email),
        )

    def verify_email(self, account: Account, *, code: str) -> None:
        """校验通道开关与验证码后，将当前账号邮箱标记为已验证。"""
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_EMAIL_ENABLED"]:
            raise FailException("邮箱通道未开启，请联系管理员")
        if not getattr(account, "email", ""):
            raise FailException("尚未填写邮箱，请先在安全设置中绑定邮箱")
        if not self.email_service.verify_code(
            "",
            str(code or "").strip(),
            scene=self.email_service.EMAIL_VERIFY_SCENE,
            contact=self._normalize_email(account.email),
        ):
            raise FailException("验证码错误或已过期")
        self.update(account, email_verified_at=self._now())

    def phone_code_login(self, phone: str, code: str) -> dict[str, Any]:
        """手机号+验证码登录。验证码登录视为强验证，不触发新 IP 二次验证。"""
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_PHONE_ENABLED"]:
            raise FailException("手机号通道未开启")
        self._verify_phone_code(phone, code)
        account = self.get_account_by_phone(phone)
        if account is None:
            raise FailException("该手机号未注册，请先注册")
        self._ensure_account_enabled(account)
        if not account.phone_verified_at:
            self.update(account, phone_verified_at=self._now())
        return self._complete_login(account, challenge_policy="skip")

    def email_code_login(self, email: str, code: str) -> dict[str, Any]:
        """邮箱+验证码登录。验证码登录视为强验证，不触发新 IP 二次验证。"""
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_EMAIL_ENABLED"]:
            raise FailException("邮箱通道未开启")
        if not self.email_service.verify_code(
            "", code, scene=self.email_service.EMAIL_LOGIN_SCENE, contact=email
        ):
            raise FailException("验证码错误或已过期")
        normalized_email = self._normalize_email(email)
        account = self.get_account_by_email(normalized_email)
        if account is None:
            raise FailException("该邮箱未注册，请先注册")
        self._ensure_account_enabled(account)
        if not account.email_verified_at:
            self.update(account, email_verified_at=self._now())
        return self._complete_login(account, challenge_policy="skip")

    def ensure_registration_phone_requirement(self, phone: str, phone_code: str) -> str:
        """注册手机号强制的**单一入口**（开关 AUTH_REQUIRE_PHONE_AT_REGISTER）。

        开启时：要求有效手机号 + PHONE_REGISTER_SCENE 注册验证码 + 手机号未被占用，
        校验通过返回归一化手机号；关闭（默认，保持开发测试便利）时为空操作返回 ""。
        供 direct / 邮箱验证码两条建号通道调用（phone_register 通道天然满足）。
        """
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_REQUIRE_PHONE_AT_REGISTER"]:
            return ""
        normalized_phone = self.normalize_phone(phone)
        if not normalized_phone or not self.is_valid_phone(normalized_phone):
            raise FailException("当前要求使用手机号注册，请填写有效的手机号", reason_code="PHONE_REQUIRED")
        if self.get_account_by_phone(normalized_phone):
            raise FailException("该手机号已注册，请直接登录或更换手机号", reason_code="PHONE_TAKEN")
        code = str(phone_code or "").strip()
        if not code:
            raise FailException("当前要求使用手机号注册，请先获取并填写短信验证码", reason_code="PHONE_CODE_REQUIRED")
        if not self.email_service.verify_code(
            "", code, scene=self.email_service.PHONE_REGISTER_SCENE, contact=normalized_phone
        ):
            raise FailException("验证码错误或已过期")
        return normalized_phone

    def phone_register(
        self,
        *,
        phone: str,
        code: str,
        username: str = "",
        password: str = "",
        invite_code: str = "",
    ) -> dict[str, Any]:
        """手机号验证码注册：username 空时自动生成，password 非空则一并设置。

        邀请码分发与直注/邮箱注册同源（`_validate_invite_code`）：分销开启时空码被拒，
        关闭时可选；建号统一走 `create_account`，不再手工构造 Account 绕过账号策略。
        """
        from internal.service.auth_switch_service import get_auth_switches

        if not get_auth_switches()["AUTH_PHONE_ENABLED"]:
            raise FailException("手机号通道未开启")
        normalized_phone = self.normalize_phone(phone)
        if not self.is_valid_phone(normalized_phone):
            message = "手机号格式不正确"
            raise ValidateErrorException(message, {"phone": [message]})
        # 密码强度与邀请码先校验：不消耗验证码
        if password:
            self._ensure_password_strength(password)
        inviter = self._validate_invite_code(invite_code)
        if not self.email_service.verify_code(
            "", code, scene=self.email_service.PHONE_REGISTER_SCENE, contact=normalized_phone
        ):
            raise FailException("验证码错误或已过期")
        if self.get_account_by_phone(normalized_phone):
            raise FailException("该手机号已注册，请直接登录")
        normalized_username = self._validate_username(username)
        # 自动用户名不引入下划线：账号策略只放行字母/数字（避免历史自动名反被自身规则拒绝）
        auto_username = normalized_username or f"user{normalized_phone[-4:]}{uuid4().hex[:6]}"
        account = self.create_account(
            username=auto_username,
            name=auto_username,
            email="",
            phone=normalized_phone,
            phone_verified_at=self._now(),
        )
        self._bind_inviter_and_code(account, inviter, invite_code)
        if password:
            self._set_password(account, password)
        return self._complete_login(account, challenge_policy="skip")

    def send_reset_code(self, email: str) -> None:
        """发送密码重置验证码"""
        normalized_email = self._normalize_email(email)
        # 1.检查账号是否存在
        account = self.get_account_by_email(normalized_email)
        if not account:
            return

        # 2.发送验证码
        self.email_service.send_verification_code(normalized_email)

    def reset_password(self, email: str, code: str, new_password: str) -> None:
        """重置密码（先校验密码强度，避免弱密码白耗验证码）"""
        self._ensure_password_strength(new_password)
        normalized_email = self._normalize_email(email)
        # 1.验证验证码
        if not self.email_service.verify_code(normalized_email, code):
            raise FailException("验证码错误或已过期")

        # 2.获取账号
        account = self.get_account_by_email(normalized_email)
        if not account:
            raise FailException("账号不存在")

        # 3.更新密码
        self.update_password(new_password, account)
