"""桌面客户端连接、更新推送与客户端下载配置：单行 JSONB 存储（id=1）。

admin 端配置项：
- api_origin：桌面端 API 服务器地址（开发配本地、生产换域名），
  启动时经 GET /desktop-config 自动跟随；
- update_feed_url：更新包托管地址（electron-builder generic provider 的 base url，
  目录下需有 latest.yml / *.exe / *.blockmap）；
- update_enabled：是否向客户端下发更新。关闭后客户端检查更新被静默跳过，
  是「管理员决定是否推送」的开关；
- download_enabled：是否在 Web 端展示客户端下载入口（总开关）；
- desktop_download_url / desktop_version：桌面安装包直链与版本（可空；
  直链为空且配置了 update_feed_url 时，从 latest.yml 解析当前版本与文件名）；
- android_download_url / android_version：Android APK 直链与版本（可空）。

客户端运行时读取点：GET /desktop/update-manifest（更新门控）与
GET /client-downloads（公开下载信息）。
"""
from __future__ import annotations

import logging
import time
from urllib.parse import urlparse

from internal.extension.database_extension import db
from internal.model.auth_channel_config import DesktopClientConfig

logger = logging.getLogger(__name__)

DEFAULT_KEYS = {
    "api_origin": "",
    "update_feed_url": "",
    "update_enabled": False,
    # 设备网关路由模式（部署级开关，默认 off 保持零行为变化）：
    # - off：仅直连 bridge；- prefer：优先经网关（公网部署推荐）；- fallback：直连失败后经网关重试
    "gateway_mode": "off",
    # 客户端下载入口：总开关 + 桌面/Android 直链（空 = 该平台不展示）
    "download_enabled": True,
    "desktop_download_url": "",
    "desktop_version": "",
    "android_download_url": "",
    "android_version": "",
}

GATEWAY_MODES = ("off", "prefer", "fallback")

# latest.yml 解析缓存：避免每次打开下载弹窗都回源拉取（5 分钟）
_LATEST_YML_CACHE: dict[str, tuple[float, dict]] = {}
_LATEST_YML_TTL_SECONDS = 300


def _normalize_gateway_mode(value, field_label: str = "网关模式") -> str:
    """校验网关模式：off / prefer / fallback（大小写不敏感），其余抛 ValueError。"""
    normalized = str(value or "").strip().lower()
    if normalized not in GATEWAY_MODES:
        raise ValueError(f"{field_label}只能是 off / prefer / fallback 之一")
    return normalized


def _normalize_http_url(value, field_label: str) -> str:
    """校验并规整 http(s) URL：空值或合法地址，其余抛 ValueError。"""
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{field_label}必须是 http(s):// 开头的合法地址，或留空")
    return raw


def _normalize_bool(value) -> bool:
    """把表单/JSON 传入的任意真值表示归一为 bool。"""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


class DesktopClientConfigService:
    """桌面客户端连接与更新推送配置：单行记录（id=1），configs JSONB 持久化。"""

    def __init__(self, session=None):
        self.session = session or db.session

    def _row(self) -> DesktopClientConfig:
        row = self.session.query(DesktopClientConfig).filter(DesktopClientConfig.id == 1).one_or_none()
        if row is None:
            row = DesktopClientConfig(id=1, configs={})
            self.session.add(row)
            self.session.flush()
        return row

    def get_config(self) -> dict:
        cfg = dict(DEFAULT_KEYS)
        row = self._row()
        if row.configs:
            cfg.update({k: v for k, v in row.configs.items() if k in DEFAULT_KEYS})
        return cfg

    def update_config(self, payload: dict) -> dict:
        cfg = self.get_config()
        if "api_origin" in payload:
            cfg["api_origin"] = _normalize_http_url(payload["api_origin"], "连接地址")
        if "update_feed_url" in payload:
            cfg["update_feed_url"] = _normalize_http_url(payload["update_feed_url"], "更新包地址")
        if "update_enabled" in payload:
            cfg["update_enabled"] = _normalize_bool(payload["update_enabled"])
        if "gateway_mode" in payload:
            cfg["gateway_mode"] = _normalize_gateway_mode(payload["gateway_mode"])
        if "download_enabled" in payload:
            cfg["download_enabled"] = _normalize_bool(payload["download_enabled"])
        if "desktop_download_url" in payload:
            cfg["desktop_download_url"] = _normalize_http_url(
                payload["desktop_download_url"], "桌面安装包地址"
            )
        if "android_download_url" in payload:
            cfg["android_download_url"] = _normalize_http_url(
                payload["android_download_url"], "Android 安装包地址"
            )
        for key, label in (("desktop_version", "桌面版本"), ("android_version", "Android 版本")):
            if key in payload:
                cfg[key] = str(payload[key] or "").strip()[:32]
        row = self._row()
        row.configs = cfg
        self.session.commit()
        return cfg

    def resolve_gateway_mode(self) -> str:
        """设备网关路由模式（DB 配置优先、env 兜底、默认 off，异常 fail-safe 为 off）。

        - off：仅直连 bridge（默认，零行为变化）；
        - prefer：优先经网关下发（公网部署推荐，直连不可达时也可用）；
        - fallback：直连网络类失败且设备链路在线时，经网关重试一次。
        """
        import os

        try:
            value = str(self.get_config().get("gateway_mode") or "").strip().lower()
        except Exception:
            value = ""
        if value not in GATEWAY_MODES:
            value = str(os.getenv("DESKTOP_GATEWAY_MODE") or "").strip().lower()
        return value if value in GATEWAY_MODES else "off"

    def resolve_api_origin(self, fallback_origin: str) -> str:
        """桌面端引导用：返回配置的 api_origin；未配置时回退同源。"""
        configured = str(self.get_config().get("api_origin") or "").strip().rstrip("/")
        return configured or fallback_origin

    def resolve_update_manifest(self) -> dict:
        """客户端检查更新前的门控清单：管理员关闭推送时 enabled=False，客户端静默跳过。"""
        cfg = self.get_config()
        return {
            "enabled": bool(cfg.get("update_enabled")),
            "feed_url": str(cfg.get("update_feed_url") or "").strip().rstrip("/"),
        }

    # ------------------------------------------------------------------
    # 客户端下载（公开接口 GET /client-downloads）
    # ------------------------------------------------------------------
    @staticmethod
    def _empty_platform() -> dict:
        return {"available": False, "url": "", "version": "", "size": 0, "source": ""}

    @staticmethod
    def _read_latest_yml(feed_url: str) -> dict:
        """读取更新目录 latest.yml（5 分钟缓存）；失败返回空 dict，由调用方降级。"""
        now = time.time()
        cached = _LATEST_YML_CACHE.get(feed_url)
        if cached and now - cached[0] < _LATEST_YML_TTL_SECONDS:
            return dict(cached[1])

        import requests
        import yaml

        response = requests.get(f"{feed_url}/latest.yml", timeout=5)
        response.raise_for_status()
        meta = yaml.safe_load(response.text) or {}
        files = meta.get("files") if isinstance(meta.get("files"), list) else []
        first_file = files[0] if files and isinstance(files[0], dict) else {}
        payload = {
            "version": str(meta.get("version") or ""),
            "path": str(meta.get("path") or first_file.get("url") or ""),
            "size": int(first_file.get("size") or 0),
        }
        _LATEST_YML_CACHE[feed_url] = (now, payload)
        return dict(payload)

    def _resolve_desktop_download(self, cfg: dict) -> dict:
        explicit_url = str(cfg.get("desktop_download_url") or "").strip()
        explicit_version = str(cfg.get("desktop_version") or "").strip()
        if explicit_url:
            return {
                "available": True,
                "url": explicit_url,
                "version": explicit_version,
                "size": 0,
                "source": "config",
            }

        feed_url = str(cfg.get("update_feed_url") or "").strip().rstrip("/")
        if not feed_url:
            return self._empty_platform()
        try:
            meta = self._read_latest_yml(feed_url)
        except Exception:
            logger.warning("解析桌面更新包 latest.yml 失败：%s", feed_url, exc_info=True)
            return self._empty_platform()
        path = str(meta.get("path") or "").strip().lstrip("/")
        if not path:
            return self._empty_platform()
        return {
            "available": True,
            "url": f"{feed_url}/{path}",
            "version": explicit_version or str(meta.get("version") or ""),
            "size": int(meta.get("size") or 0),
            "source": "latest_yml",
        }

    @staticmethod
    def _resolve_android_download(cfg: dict) -> dict:
        url = str(cfg.get("android_download_url") or "").strip()
        if not url:
            return DesktopClientConfigService._empty_platform()
        return {
            "available": True,
            "url": url,
            "version": str(cfg.get("android_version") or "").strip(),
            "size": 0,
            "source": "config",
        }

    def resolve_downloads(self) -> dict:
        """公开下载信息：总开关关闭或平台未配置时 available=False，前端据此隐藏入口。"""
        cfg = self.get_config()
        enabled = bool(cfg.get("download_enabled", True))
        if not enabled:
            return {
                "enabled": False,
                "desktop": self._empty_platform(),
                "android": self._empty_platform(),
            }
        return {
            "enabled": True,
            "desktop": self._resolve_desktop_download(cfg),
            "android": self._resolve_android_download(cfg),
        }
