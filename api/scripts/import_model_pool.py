"""一次性：把 export_model_pool.py 导出的 JSON 灌入目标环境。

KEY 会用**目标环境自己的 MODEL_KEY_ENCRYPTION_KEY** 重新加密，因此导出的明文
只在导入瞬间存在。目标表会先清空（新环境首次部署用；生产已有数据时慎用）。

用法（容器内）：
    PYTHONPATH=/app/api python /app/api/scripts/import_model_pool.py /tmp/model-pool.json
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TABLE_ORDER = (
    "model_provider_config",
    "model_tier_policy",
    "resource_pool_config",
    "model_key_config",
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
    if len(sys.argv) < 2:
        raise SystemExit("用法: import_model_pool.py <json>")
    src = sys.argv[1]
    from psycopg2.extras import Json
    from sqlalchemy import inspect, text

    from internal.service.tool_credential_encryptor import encrypt_value

    with open(src, encoding="utf-8") as fh:
        dump = json.load(fh)

    engine = _engine()
    enc_keys = 0
    inspector = inspect(engine)
    json_types = ("JSON", "JSONB")
    with engine.begin() as conn:
        for table in TABLE_ORDER:
            rows = dump.get(table) or []
            if not rows:
                print(f"skip {table} (empty)")
                continue
            # 只写目标表真实存在的列，避免导出文件带旧字段
            table_cols = inspector.get_columns(table)
            cols = {c["name"] for c in table_cols}
            # dict/list 必须显式包成 JSON，否则 psycopg2 报 can't adapt type 'dict'
            json_cols = {
                c["name"]
                for c in table_cols
                if type(c["type"]).__name__ in json_types
            }
            conn.execute(text(f'DELETE FROM "{table}"'))
            for row in rows:
                # KEY 明文列必须先取出再过滤列（它不在目标表列里）
                plain = row.pop("key_value_plain", None)
                row = {
                    k: v
                    for k, v in row.items()
                    if k in cols and not k.startswith("_")
                }
                if table == "model_key_config" and plain:
                    row["key_value_encrypted"] = encrypt_value(str(plain))
                    enc_keys += 1
                row = {
                    k: (Json(v) if k in json_cols and isinstance(v, (dict, list)) else v)
                    for k, v in row.items()
                }
                keys = list(row)
                placeholders = ", ".join(f":{k}" for k in keys)
                col_sql = ", ".join(f'"{k}"' for k in keys)
                conn.execute(
                    text(f'INSERT INTO "{table}" ({col_sql}) VALUES ({placeholders})'),
                    row,
                )
            print(f"{table}: {len(rows)} rows")
    print(f"keys re-encrypted: {enc_keys}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
