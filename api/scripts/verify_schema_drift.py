"""结构漂移守卫：比对 ORM 定义与目标库实际表/列，报告缺失项。

为什么需要它：本仓库多张表存在「本机开发库手工加过列、迁移链里从未记录」的
情况（历史案例：`account.deleted_at`、`model_provider_config.is_full_url`）。
本机因列恰好存在而不报错，全新环境迁到 head 后才炸（接口 500）。部署后跑一次
即可提前发现这类缺口。

用法（容器内）：
    PYTHONPATH=/app/api python /app/api/scripts/verify_schema_drift.py
    # 只报告、允许收敛期差异：加 --warn
退出码：0 对齐；1 有缺表/缺列（--warn 时恒 0）。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 目标库存在、但 ORM 不映射的表（向量分表 / admin 配置表 / 迁移版本表等）
_IGNORED_EXTRA_TABLES = {
    "alembic_version",
    "desktop_client_config",
    "global_control_config",
    "mail_config",
    "push_config",
    "push_device",
    "sms_config",
    "sub_pool_definition",
}


def _engine():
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


def main() -> int:
    warn_only = "--warn" in sys.argv
    from sqlalchemy import inspect

    from pkg.sqlalchemy import Base

    import internal.model  # noqa: F401  触发全部实体注册

    engine = _engine()
    inspector = inspect(engine)
    db_tables = set(inspector.get_table_names())

    gaps: list[tuple[str, list[str]]] = []
    for name, table in Base.metadata.tables.items():
        if name not in db_tables:
            gaps.append((name, ["<TABLE MISSING>"]))
            continue
        db_cols = {c["name"] for c in inspector.get_columns(name)}
        lack = sorted({c.name for c in table.columns} - db_cols)
        if lack:
            gaps.append((name, lack))

    # 向量分表按维度动态建（*_embedding_<dim>），维度切换会换表名，按模式忽略
    import re

    extra = sorted(
        name
        for name in db_tables - set(Base.metadata.tables) - _IGNORED_EXTRA_TABLES
        if not re.search(r"_embedding_[0-9]+$", name)
    )
    print(f"orm_tables={len(Base.metadata.tables)} db_tables={len(db_tables)}")
    if extra:
        print(f"库中多出（未映射，忽略判断）: {extra}")
    if not gaps:
        print("SCHEMA_ALIGNED")
        return 0
    print(f"DRIFT: {len(gaps)} 张表与 ORM 不一致")
    for name, cols in gaps:
        print(f"  {name}: {cols}")
    print("修复方式：为缺失列补 alembic 迁移（ADD COLUMN IF NOT EXISTS），禁止手改库。")
    return 0 if warn_only else 1


if __name__ == "__main__":
    raise SystemExit(main())
