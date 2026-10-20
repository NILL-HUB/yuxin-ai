"""内置工具凭证服务：把第三方工具密钥从"散读 env"收编为 admin 可配。

设计（对齐 sandbox/storage 的既有范式）：
- **写入**：凭证以加密 JSONB 落在 `builtin_tool_provider.credentials`（键=env 名，如 `TAVILY_API_KEY`），
  复用 `tool_credential_encryptor`（Fernet），**不落明文**。
- **读取**：`ToolCredentialResolver.get_tool_credential()` 升级为「DB（解密）优先 → env 兜底」，
  签名不变、缺失语义不变 → 业务代码零改动、DB 为空时行为与升级前逐字节一致。
- **管理**：`list_providers` / `update_provider_credentials` / `probe_provider`（凭证齐备性检查）。

「某 provider 需要哪些键」由代码声明（静态映射 + 搜索 provider 注册表派生）——这是开发者定义
（工具实现读哪个 env），不是管理员配置，故不入库，避免冗余与漂移。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

from injector import inject

from internal.exception import NotFoundException, ValidateErrorException
from internal.model.builtin_tool import BuiltinToolProvider
from internal.service.tool_credential_encryptor import (
    encrypt_env,
    is_encrypted,
    is_placeholder_secret,
    mask_env,
)
from pkg.sqlalchemy import SQLAlchemy

from .base_service import BaseService


# 各内置工具 provider 需要的凭证键（env 名）——**以代码为准**（等于工具实现读取的 env 名）。
# 注意：搜索类（`web_tools`）的凭证**不在此体系**——2026-10-10 起搜索供应商的 API key
# 归 KEY 池（`model_key_config`，与模型 KEY 同一 Fernet 体系），在 admin 模型池/KEY 页配置；
# `web_tools` 因此无凭证需求（`dependency_status` 恒 ready）。
_CREDENTIAL_KEYS_STATIC: dict[str, tuple[str, ...]] = {
    "tavily": ("TAVILY_API_KEY",),
    "serpapi": ("SERPAPI_API_KEY",),
    "google": ("SERPER_API_KEY",),
    "x_search": ("XAI_API_KEY",),
    "newsapi": ("NEWSAPI_API_KEY",),
    "gaode": ("GAODE_API_KEY",),
    "openweathermap": ("OPENWEATHERMAP_API_KEY",),
    "wolframalpha": ("WOLFRAM_ALPHA_APPID",),
    "github": ("GITHUB_ACCESS_TOKEN",),
    "baidu": ("BAIDU_TRANSLATE_APP_ID", "BAIDU_TRANSLATE_SECRET_KEY"),
    "stability": ("STABILITY_API_KEY",),
    "atlascloud_image": ("ATLASCLOUD_API_KEY",),
    "atlascloud_video": ("ATLASCLOUD_API_KEY",),
    "bailian_video_tools": ("DASHSCOPE_API_KEY",),
    # 口播视频：小狐狸与百炼二选一（见 _CREDENTIAL_ANY_OF）
    "talking_video_tools": ("WORKAI_API_KEY", "DASHSCOPE_API_KEY"),
    "browser_automation": ("BROWSER_AUTOMATION_URL", "BROWSER_AUTOMATION_TOKEN"),
    "computer_control": ("COMPUTER_CONTROL_URL", "COMPUTER_CONTROL_TOKEN"),
    "host_os": ("OS_AUTOMATION_URL", "OS_AUTOMATION_TOKEN"),
}


def credential_keys_map() -> dict[str, tuple[str, ...]]:
    """provider → 可配置凭证键（env 名）。搜索类（web_tools）无凭证需求，不在表中。"""
    return dict(_CREDENTIAL_KEYS_STATIC)


# 同一 provider 的凭证允许「任一满足」时在此声明可选组；未声明的 provider 默认全部必填。
_CREDENTIAL_ANY_OF: dict[str, tuple[tuple[str, ...], ...]] = {
    # 口播视频：小狐狸或百炼任一通道可用即可
    "talking_video_tools": (("WORKAI_API_KEY", "DASHSCOPE_API_KEY"),),
}


def _requirements_for(provider_name: str) -> tuple[tuple[str, ...], ...]:
    """把凭证需求表达为「组列表」：组内任一满足、组间全部满足。"""
    groups = _CREDENTIAL_ANY_OF.get(provider_name)
    if groups:
        return groups
    return tuple((key,) for key in credential_keys_map().get(provider_name, ()))


def _is_env_configured(env_name: str) -> bool:
    """env 兜底凭证是否可用：占位符（`.env.example` 默认值，如 `your-*-key-here`）视为未配置。

    「env 是否已配置」的**唯一判定实现**：probe / dependency_status（经 `_is_configured`）
    与列表展示（`list_providers`）共用。历史 bug：列表侧内联了一个只查非空的弱判定，
    把占位符标成「已配置」，与 probe 结论互相矛盾、误导管理员。
    """
    return not is_placeholder_secret(os.getenv(env_name, ""))


@inject
@dataclass
class BuiltinToolCredentialService(BaseService):
    """内置工具凭证的读写与治理。"""

    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 读取（供 ToolCredentialResolver 调用，DB 解密优先）
    # ------------------------------------------------------------------
    def get_credential(self, env_name: str) -> str:
        """返回该 env 名在 DB 中配置的**明文**凭证；未配置或解密失败返回空串。"""
        name = str(env_name or "").strip()
        if not name:
            return ""
        row = self._find_provider_with_key(name)
        if row is None:
            return ""
        token = (row.credentials or {}).get(name)
        if not isinstance(token, str) or not token:
            return ""
        try:
            from internal.service.tool_credential_encryptor import decrypt_value

            return decrypt_value(token) or ""
        except Exception:
            logging.exception("内置工具凭证解密失败 provider=%s key=%s", row.name, name)
            return ""

    def _find_provider_with_key(self, env_name: str) -> BuiltinToolProvider | None:
        """在 builtin_tool_provider.credentials（JSONB，键明文）中查找含该键的 provider。"""
        try:
            rows = self.db.session.query(BuiltinToolProvider).all()
        except Exception:
            return None
        for row in rows:
            creds = row.credentials
            if isinstance(creds, dict) and creds.get(env_name):
                return row
        return None

    # ------------------------------------------------------------------
    # 管理
    # ------------------------------------------------------------------
    def list_providers(self) -> list[dict[str, Any]]:
        """列出"有凭证需求"的 provider 及其各键的配置状态（掩码，不回明文）。"""
        rows = {row.name: row for row in self.db.session.query(BuiltinToolProvider).all()}
        result: list[dict[str, Any]] = []
        for provider_name, keys in sorted(credential_keys_map().items()):
            row = rows.get(provider_name)
            stored = dict(row.credentials or {}) if row is not None and isinstance(row.credentials, dict) else {}
            masked: dict[str, str] = {}
            if stored:
                try:
                    masked = mask_env(stored)
                except Exception:
                    logging.exception("内置工具凭证掩码失败 provider=%s", provider_name)
                    masked = {k: "" for k in stored}
            items = []
            for key in keys:
                db_configured = bool(stored.get(key))
                env_configured = False if db_configured else _is_env_configured(key)
                items.append({
                    "key": key,
                    "configured": db_configured or env_configured,
                    "source": "db" if db_configured else ("env" if env_configured else ""),
                    "masked": masked.get(key, ""),
                })
            result.append({
                "provider": provider_name,
                "label": (row.label if row is not None and row.label else provider_name),
                "keys": items,
            })
        return result

    def update_provider_credentials(self, provider_name: str, values: dict[str, Any] | None) -> dict[str, Any]:
        """设置/更新某 provider 的凭证（加密入库）；空字符串表示清除该键。"""
        name = str(provider_name or "").strip()
        allowed = credential_keys_map().get(name)
        if allowed is None:
            raise NotFoundException(f"该 provider 无可用凭证键: {name}")
        row = self.db.session.query(BuiltinToolProvider).filter_by(name=name).one_or_none()
        if row is None:
            raise NotFoundException(f"内置工具 provider 不存在: {name}")

        current = dict(row.credentials or {}) if isinstance(row.credentials, dict) else {}
        for key, value in (values or {}).items():
            key = str(key or "").strip()
            if key not in allowed:
                # 白名单过滤：未声明的键忽略（不落库）
                raise ValidateErrorException(f"不支持的凭证键: {key}")
            text = str(value if value is not None else "").strip()
            if text:
                current[key] = text if is_encrypted(text) else encrypt_env({key: text})[key]
            else:
                current.pop(key, None)
        row.credentials = current
        self.db.session.commit()
        return {"provider": name, "credentials": mask_env(current) if current else {}}

    def probe_provider(self, provider_name: str) -> dict[str, Any]:
        """凭证齐备性检查：逐键判断 DB/env 是否有值，返回缺失清单。

        说明：这是**凭证齐备性**检查（不发起外网调用）；真正的端到端连通性
        由管理员在对话中实际调用工具验证。无凭证需求的 provider（如 web_tools，
        其搜索凭证 2026-10-10 起归模型池 KEY 池）恒 ok。
        """
        name = str(provider_name or "").strip()
        keys = credential_keys_map().get(name, ())
        missing = [
            key
            for group in _requirements_for(name)
            if not any(self._is_configured(item) for item in group)
            for key in group
        ]
        return {
            "ok": not missing,
            "provider": name,
            "missing": missing,
            "note": "该 provider 无凭证需求（搜索凭证在模型池 KEY 池配置）" if not keys else "",
        }

    def _is_configured(self, env_name: str) -> bool:
        row = self._find_provider_with_key(env_name)
        if row is not None and isinstance(row.credentials, dict) and row.credentials.get(env_name):
            return True
        # env 兜底判定统一走 _is_env_configured（占位符视为未配置），
        # 保证 probe / dependency_status / 列表展示三处结论一致。
        return _is_env_configured(env_name)

    # ------------------------------------------------------------------
    # 依赖联动（P1-1）：工具 enabled=true 但依赖缺失时如实标记未配置
    # ------------------------------------------------------------------
    def dependency_status(self, provider_name: str) -> dict[str, Any]:
        """计算某 provider 的凭证依赖状态（供内置工具列表标记 `not_configured`）。

        - 未声明凭证需求的 provider（如 `web_tools`：搜索凭证在模型池 KEY 池）
          → `has_requirements=False, status=ready`
        - 其余任一必需键缺失 → `status=not_configured`
        """
        name = str(provider_name or "").strip()
        keys = credential_keys_map().get(name, ())
        if not keys:
            return {"has_requirements": False, "status": "ready", "missing": []}
        missing = [
            key
            for group in _requirements_for(name)
            if not any(self._is_configured(item) for item in group)
            for key in group
        ]
        status = "not_configured" if missing else "ready"
        return {"has_requirements": True, "status": status, "missing": missing}
