"""把本机 admin 可编辑的「业务配置」搬到目标环境（换环境免重配）。

用法（容器内）：
    PYTHONPATH=/app/api python /app/api/scripts/admin_config_transfer.py export /tmp/cfg.json
    PYTHONPATH=/app/api python /app/api/scripts/admin_config_transfer.py import /tmp/cfg.json

搬什么 / 不搬什么（这是本脚本的核心划分，不是可选细节）
-------------------------------------------------------
可搬（与运行环境无关的业务配置）：
- ``global_control_config`` 的**除 ``site_filing`` 外的全部 section**
- ``public_ai_feature_config``（功能 → 模型绑定 / 开关）
- ``model_provider_config`` / ``model_tier_policy`` / ``model_pool_config`` /
  ``model_key_config``（模型池；KEY 在源端解密、目标端用**目标环境自己的**
  ``MODEL_KEY_ENCRYPTION_KEY`` 重新加密）
- ``sandbox_config``（沙箱后端 + 加密凭据，同样重加密）
- ``tool_governance_policy`` / ``sub_pool_definition``（工具治理与子池）
- ``prompt_template`` 中 ``source='custom'`` 的记录（catalog 由 YAML 启动同步写入，
  搬过去也会被覆盖，所以只搬管理员改过的）
- ``cli_provider``（管理员注册的 CLI 工具来源）

不搬（环境专用，覆盖会破坏目标环境——每一条都有过真实教训）：
- ``desktop_client_config``：下载直链与更新源必须指向**该环境自己的域名**。
  本机是 ``http://127.0.0.1``，覆盖到生产会让所有客户端连错后端。
- ``global_control_config.site_filing``：备案号是主体/网站维度的真实信息，
  本机与生产不同（生产是备案主体真实号），覆盖会把生产备案改错。
- ``storage_config``：本机是 cos、生产是 local（生产 COS 凭据为空），
  搬过去会让生产所有文件上传失败。
- 账号表（``account`` / ``admin_user``）：不搬，生产有自己的管理员。

安全：导出文件含**明文凭据**（解密后），只用于一次性迁移，用完即删，禁止入库。
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 整表搬运的表（按外键顺序：供应商 → 档位 → 模型 → KEY）
TABLES_IN_ORDER = (
    "model_provider_config",
    "model_tier_policy",
    "model_pool_config",
    "model_key_config",
    "public_ai_feature_config",
    "sandbox_config",
    "tool_governance_policy",
    "sub_pool_definition",
    "cli_provider",
)

# global_control_config 里**不能搬**的 section（环境专用）
SKIP_GLOBAL_SECTIONS = frozenset({"site_filing"})


def _engine():
    """优先用分段 env 拼 URI（与 app 一致）；URI 里的密码可能滞后于 POSTGRES_PASSWORD。"""
    from sqlalchemy import create_engine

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


def _json_default(value):
    """JSON 序列化兜底（时间/字节/集合）。"""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", "ignore")
    if isinstance(value, (set, tuple)):
        return list(value)
    return str(value)


# ---------------------------------------------------------------------- #
# 导出
# ---------------------------------------------------------------------- #
def export_config(out_path: str) -> dict:
    from sqlalchemy import text

    from internal.service.tool_credential_encryptor import decrypt_env, decrypt_value

    engine = _engine()
    dump: dict[str, object] = {}

    with engine.connect() as conn:
        for table in TABLES_IN_ORDER:
            rows = conn.execute(text('SELECT * FROM "{}"'.format(table))).mappings().all()
            dump[table] = [dict(row) for row in rows]

        # global_control_config：按 section 拆开，跳过环境专用
        global_row = conn.execute(
            text("SELECT configs FROM global_control_config LIMIT 1")
        ).mappings().first()
        global_configs = dict(global_row["configs"] or {}) if global_row else {}
        dump["global_control_config"] = {
            section: value
            for section, value in global_configs.items()
            if section not in SKIP_GLOBAL_SECTIONS
        }

        # prompt_template：只搬管理员自定义（source=custom）
        prompts = conn.execute(
            text(
                "SELECT name, category, content, description, variables "
                "FROM prompt_template WHERE source = 'custom'"
            )
        ).mappings().all()
        dump["prompt_template_custom"] = [dict(row) for row in prompts]

    # 解密凭据：目标环境会用**自己的** MODEL_KEY_ENCRYPTION_KEY 重新加密
    for row in dump.get("model_key_config", []):
        cipher = row.pop("key_value_encrypted", None)
        row["key_value_plain"] = decrypt_value(cipher) if cipher else ""
        creds = row.pop("credentials_encrypted", None) or {}
        row["credentials_plain"] = decrypt_env(creds) if creds else {}
    for row in dump.get("sandbox_config", []):
        creds = row.pop("credentials", None) or {}
        row["credentials_plain"] = decrypt_env(creds) if creds else {}

    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(dump, fh, ensure_ascii=False, indent=1, default=_json_default)

    return {
        "tables": {k: len(v) for k, v in dump.items() if isinstance(v, list)},
        "global_sections": len(dump.get("global_control_config") or {}),
    }


# ---------------------------------------------------------------------- #
# 导入
# ---------------------------------------------------------------------- #
def import_config(src_path: str) -> dict:
    from psycopg2.extras import Json
    from sqlalchemy import inspect, text

    from internal.service.tool_credential_encryptor import encrypt_env, encrypt_value

    with open(src_path, encoding="utf-8") as fh:
        dump = json.load(fh)

    engine = _engine()
    inspector = inspect(engine)
    json_types = ("JSON", "JSONB")
    summary: dict[str, int] = {}

    with engine.begin() as conn:
        for table in TABLES_IN_ORDER:
            rows = dump.get(table) or []
            if not rows:
                summary[table] = 0
                continue
            table_cols = inspector.get_columns(table)
            cols = {c["name"] for c in table_cols}
            json_cols = {
                c["name"] for c in table_cols if type(c["type"]).__name__ in json_types
            }
            conn.execute(text('DELETE FROM "{}"'.format(table)))
            for row in rows:
                # 明文凭据先取出（它们不在目标表列里），再按列白名单过滤
                key_plain = row.pop("key_value_plain", None)
                creds_plain = row.pop("credentials_plain", None)
                row = {
                    k: v for k, v in row.items() if k in cols and not k.startswith("_")
                }
                if table == "model_key_config":
                    if key_plain:
                        row["key_value_encrypted"] = encrypt_value(str(key_plain))
                    if creds_plain:
                        row["credentials_encrypted"] = Json(encrypt_env(creds_plain))
                elif table == "sandbox_config":
                    row["credentials"] = Json(
                        encrypt_env(creds_plain) if creds_plain else {}
                    )
                row = {
                    k: (Json(v) if k in json_cols and isinstance(v, (dict, list)) else v)
                    for k, v in row.items()
                }
                keys = list(row)
                placeholders = ", ".join(":" + k for k in keys)
                col_sql = ", ".join('"{}"'.format(k) for k in keys)
                conn.execute(
                    text('INSERT INTO "{}" ({}) VALUES ({})'.format(table, col_sql, placeholders)),
                    row,
                )
            summary[table] = len(rows)

        # global_control_config：按 section **merge**（不整行覆盖，
        # 保护 site_filing 等环境专用 section）
        incoming = dump.get("global_control_config") or {}
        if incoming:
            existing_row = conn.execute(
                text("SELECT id, configs FROM global_control_config LIMIT 1")
            ).mappings().first()
            merged = dict(existing_row["configs"] or {}) if existing_row else {}
            applied = 0
            for section, value in incoming.items():
                if section in SKIP_GLOBAL_SECTIONS:
                    continue
                merged[section] = value
                applied += 1
            if existing_row:
                conn.execute(
                    text(
                        "UPDATE global_control_config SET configs = :cfg, "
                        "updated_at = CURRENT_TIMESTAMP WHERE id = :id"
                    ),
                    {"cfg": Json(merged), "id": existing_row["id"]},
                )
            else:
                conn.execute(
                    text("INSERT INTO global_control_config (configs) VALUES (:cfg)"),
                    {"cfg": Json(merged)},
                )
            summary["global_control_config_sections"] = applied

        # prompt_template：只覆盖 source='custom' 的同名记录（catalog 由 YAML 管）
        prompts = dump.get("prompt_template_custom") or []
        for row in prompts:
            conn.execute(
                text(
                    "UPDATE prompt_template SET content = :content, "
                    "description = :description, variables = :variables "
                    "WHERE name = :name AND source = 'custom'"
                ),
                {
                    "content": row.get("content") or "",
                    "description": row.get("description") or "",
                    "variables": Json(row.get("variables") or []),
                    "name": row.get("name"),
                },
            )
        summary["prompt_template_custom"] = len(prompts)

    return summary


def main() -> int:
    if len(sys.argv) < 3:
        raise SystemExit(
            "用法: admin_config_transfer.py export|import <json-path>"
        )
    action, path = sys.argv[1], sys.argv[2]
    if action == "export":
        summary = export_config(path)
        print(f"exported -> {path}")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    elif action == "import":
        summary = import_config(path)
        print(f"imported <- {path}")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        raise SystemExit(f"未知动作: {action}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
