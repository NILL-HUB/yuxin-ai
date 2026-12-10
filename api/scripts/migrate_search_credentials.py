"""一次性迁移：搜索凭证从工具凭证体系迁入模型池 KEY 池（2026-10-10）。

背景：搜索供应商凭证自 2026-10-10 起归 KEY 池（`model_key_config`，与模型 KEY
同一 Fernet 体系），不再走 `builtin_tool_provider.credentials`。

动作（幂等）：
1. 读取 `builtin_tool_provider.credentials` 中的搜索相关键，解密后写入
   `model_key_config`（provider=对应供应商、key_alias=env 名、加密存储）；
2. 从 `builtin_tool_provider.credentials` 移除这些键。

用法：python scripts/migrate_search_credentials.py [--dry-run|--apply]
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    with open("/proc/1/environ", "rb") as f:
        for item in f.read().split(b"\0"):
            if b"=" in item:
                k, _, v = item.partition(b"=")
                os.environ.setdefault(k.decode(), v.decode())
except Exception:
    pass

from app.http import asgi_app  # noqa: F401
from internal.extension.database_extension import db
from internal.model.builtin_tool import BuiltinToolProvider
from internal.model.resource_pool_entity import ModelKeyConfig
from internal.service.admin_model_pool_service import encrypt_key_value
from internal.service.tool_credential_encryptor import decrypt_value

# 搜索凭证 env 名 → 模型池供应商（与 SEARCH_PROVIDER_SEEDS 对齐）
SEARCH_ENV_TO_PROVIDER = {
    "BOCHA_API_KEY": "bocha",
    "TAVILY_API_KEY": "tavily",
    "SERPAPI_API_KEY": "serpapi",
    "EXA_API_KEY": "exa",
    "BRAVE_SEARCH_API_KEY": "brave",
}


def run(apply: bool) -> None:
    with db.auto_commit() as s:
        provider_row = (
            s.query(BuiltinToolProvider).filter(BuiltinToolProvider.name == "web_tools").one_or_none()
        )
        stored = dict(provider_row.credentials or {}) if provider_row is not None else {}
        migrated = 0
        for env_name, provider in SEARCH_ENV_TO_PROVIDER.items():
            token = stored.get(env_name)
            if not token:
                continue
            try:
                plaintext = decrypt_value(token)
            except ValueError:
                print(f"SKIP（解密失败）: {env_name} -> {provider}")
                continue
            if not plaintext:
                continue
            print(f"{'APPLY' if apply else 'DRY-RUN'}: {env_name} -> model_key_config(provider={provider})")
            if not apply:
                migrated += 1
                continue
            exists = (
                s.query(ModelKeyConfig)
                .filter(
                    ModelKeyConfig.provider == provider,
                    ModelKeyConfig.key_alias == env_name,
                )
                .one_or_none()
            )
            if exists is None:
                s.add(
                    ModelKeyConfig(
                        provider=provider,
                        key_alias=env_name,
                        key_value_encrypted=encrypt_key_value(plaintext),
                        status="active",
                    )
                )
            stored.pop(env_name, None)
            migrated += 1
        if apply and provider_row is not None:
            provider_row.credentials = stored
            s.flush()
        print(f"{'已迁移' if apply else '待迁移'} {migrated} 条搜索凭证")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="仅打印计划（默认）")
    ap.add_argument("--apply", action="store_true", help="执行迁移")
    args = ap.parse_args()
    run(apply=args.apply)
