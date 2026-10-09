#!/usr/bin/env python3
"""Verify that the Alembic migration head can be upgraded on the real database."""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import OperationalError


API_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_DIR = API_ROOT / "internal" / "migration"


def _load_runtime_dependencies():
    sys.path.insert(0, str(API_ROOT))
    from app.http.app import app
    from internal.extension.database_extension import db
    from pkg.env_loader import load_project_env

    return load_project_env, app, db


def main() -> int:
    load_project_env, app, db = _load_runtime_dependencies()
    load_project_env()

    # 迁移图前置检查走单一权威守卫（git 跟踪文件为准）：重复 id / 悬空 / 环 / head 数量。
    # 历史事故：新迁移复用已被占用的 revision id → 两条链串成 62 节点环 → 0 head，
    # 本脚本此前只断言 len(heads)==1，报错信息无法定位（现直接打印可操作报告）。
    from internal.migration.graph_guard import format_report, load_tracked_graph

    graph = load_tracked_graph()
    if graph is None:
        raise RuntimeError("无法读取 git 跟踪的迁移文件（graph_guard.load_tracked_graph 返回 None）")
    if not graph.healthy:
        raise RuntimeError("迁移图不健康，已阻止真库升级：\n" + format_report(graph))

    script = ScriptDirectory(str(MIGRATION_DIR))
    heads = script.get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"Expected exactly one migration head, got {heads}")

    with app.app_context():
        try:
            alembic_cfg = AlembicConfig(str(MIGRATION_DIR / "alembic.ini"))
            alembic_cfg.set_main_option("script_location", str(MIGRATION_DIR))
            command.upgrade(alembic_cfg, "head")
        except OperationalError as exc:
            raise RuntimeError(
                "Database upgrade verification failed because the database connection could not be established. "
                "Check api/.env and ensure the target PostgreSQL instance is running."
            ) from exc

        # 异步底座下 db.engine 是 AsyncEngine，同步上下文管理器不可用；
        # 使用 sync_engine 读取当前 revision。
        with db.sync_engine.connect() as connection:
            current_revision = MigrationContext.configure(connection).get_current_revision()

    if current_revision != heads[0]:
        raise RuntimeError(
            f"Migration upgrade did not reach head: current={current_revision}, expected={heads[0]}"
        )

    print(f"Migration upgrade verified at head: {current_revision}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
