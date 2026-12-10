"""一次性：导出模型池配置（供应商 / 模型 / KEY / 档位 / 功能绑定）为 JSON。

KEY 会**用当前环境的 MODEL_KEY_ENCRYPTION_KEY 解密为明文**写入 JSON，
供 import_model_pool.py 在目标环境用**该环境自己的密钥**重新加密后落库。
因此导出文件含明文密钥：只在本机与目标机之间临时传输，用完即删，禁止入库/上传。

用法（容器内）：
    PYTHONPATH=/app/api python /app/api/scripts/export_model_pool.py /tmp/model-pool.json
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TABLES = (
    "model_provider_config",
    "resource_pool_config",
    "model_key_config",
    "model_tier_policy",
    "public_ai_feature_config",
)


def _engine():
    from sqlalchemy import create_engine

    # 优先用分段 env 拼（app 本身也是这么连的）；URI 里的密码可能滞后于
    # POSTGRES_PASSWORD（部署脚本曾只替换后者），直接用 URI 会认证失败。
    host = os.environ.get("DB_HOST") or os.environ.get("POSTGRES_HOST") or "llmops-db"
    user = os.environ.get("POSTGRES_USER", "postgres")
    pwd = os.environ.get("POSTGRES_PASSWORD", "")
    dbname = os.environ.get("POSTGRES_DB", "llmops")
    port = os.environ.get("POSTGRES_PORT", "5432")
    if user and pwd:
        return create_engine(
            f"postgresql://{user}:{pwd}@{host}:{port}/{dbname}?client_encoding=utf8"
        )
    uri = os.environ.get("SQLALCHEMY_DATABASE_URI", "")
    if not uri:
        raise SystemExit("POSTGRES_* / SQLALCHEMY_DATABASE_URI 均未配置")
    if "@localhost:" in uri or "@127.0.0.1:" in uri:
        uri = uri.replace("@localhost:", f"@{host}:").replace("@127.0.0.1:", f"@{host}:")
    return create_engine(uri)


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/model-pool.json"
    from sqlalchemy import text

    from internal.service.tool_credential_encryptor import decrypt_value

    engine = _engine()
    dump: dict[str, list[dict]] = {}
    with engine.connect() as conn:
        for table in TABLES:
            rows = conn.execute(text(f"SELECT * FROM {table}")).mappings().all()
            dump[table] = [dict(r) for r in rows]

    # KEY：解密为明文（目标环境会用自己的 Fernet 重新加密）
    decrypted = 0
    for row in dump.get("model_key_config", []):
        cipher = row.get("key_value_encrypted")
        if cipher:
            try:
                row["key_value_plain"] = decrypt_value(str(cipher))
                decrypted += 1
            except Exception as exc:  # noqa: BLE001
                row["key_value_plain"] = ""
                row["_decrypt_error"] = str(exc)[:120]
        row.pop("key_value_encrypted", None)

    def _json_default(value):
        if hasattr(value, "isoformat"):
            return value.isoformat()
        if isinstance(value, (bytes, bytearray)):
            return value.decode("utf-8", "ignore")
        if isinstance(value, (set, tuple)):
            return list(value)
        return str(value)

    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(dump, fh, ensure_ascii=False, indent=1, default=_json_default)

    summary = {k: len(v) for k, v in dump.items()}
    print(f"exported -> {out_path}")
    print(f"rows: {summary}")
    print(f"keys decrypted: {decrypted}/{len(dump.get('model_key_config', []))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
