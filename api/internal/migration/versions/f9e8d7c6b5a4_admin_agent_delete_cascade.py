"""admin_agent 删除级联：6 个外键统一 ondelete（修「Agent 删不掉变僵尸」）

## 问题（2026-11-30 生产实测，超管 E 报告）

`DELETE /admin/agents/<id>` 对**聊过天**的 Agent 返回 500（HTML 裸错页），
对**没聊过天**的正常 200。根因是 `admin_agent` 被 6 个表引用，其中 4 个
外键没有 `ondelete` 策略（PostgreSQL 默认 RESTRICT），只要存在引用行
就删不掉：

| 表 | 列 | 修复前 | 修复后 | 理由 |
|---|---|---|---|---|
| `user_memory` | `owner_agent_id` | RESTRICT | **SET NULL** | 记忆是用户资产，Agent 注销后仍应保留可追溯（用户可能还在用这段记忆） |
| `user_memory_embedding_1536` | `owner_agent_id` | RESTRICT | **SET NULL** | 同上（向量分表必须与主表同策略，否则主表可删、分表仍挡） |
| `memory_media_asset` | `owner_agent_id` | RESTRICT | **SET NULL** | 同 `memory_id` 已有的 SET NULL 语义（资产保留） |
| `schedule_task` | `admin_agent_id` | RESTRICT | **CASCADE** | 定时任务由该 Agent 创建，Agent 注销后任务无人执行，必须一并清除 |
| `schedule_task_run` | `admin_agent_id` | RESTRICT | **CASCADE** | 同上（执行历史随任务归档） |
| `admin_agent_conversation` | `admin_agent_id` | CASCADE ✅ | 保持 | 已正确 |
| `admin_agent_run` | `agent_id` | SET NULL ✅ | 保持 | 已正确 |
| `admin_work_item` | `agent_id` | SET NULL ✅ | 保持 | 已正确 |

## 为什么用迁移而不是在 service 里手写级联

「删除一个 Agent 时要清理哪些表」如果写在 `delete_agent()` 里，任何新增
引用表都必须再改一次 service——这正是历史上「改动影响面漏掉」的成因。
数据库外键策略是**唯一权威**：新增引用表时在迁移里声明策略，service 保持
`session.delete(agent)` 一行不变，删除语义自动正确。

## 安全性

- SET NULL 列本身 `nullable=True`，置空安全
- CASCADE 只作用于 `schedule_task` / `schedule_task_run`，两者都以
  `admin_agent_id` 为归属，Agent 没了它们本就无意义
- 均在单个事务内执行，失败整体回滚

Revision ID: f9e8d7c6b5a4
Revises: a1b2c3d4e5f8
"""

from __future__ import annotations

from alembic import op

revision = "f9e8d7c6b5a4"
down_revision = "a1b2c3d4e5f8"
branch_labels = None
depends_on = None


# (表名, 约束名, 列名, 目标策略)
# 约束名取自生产 pg_constraint 实测值（不是推断）。
_TARGETS: tuple[tuple[str, str, str, str], ...] = (
    (
        "user_memory",
        "fk_user_memory_owner_agent_id_admin_agent",
        "owner_agent_id",
        "SET NULL",
    ),
    (
        "user_memory_embedding_1536",
        "user_memory_embedding_1536_owner_agent_id_fkey",
        "owner_agent_id",
        "SET NULL",
    ),
    (
        "memory_media_asset",
        "memory_media_asset_owner_agent_id_fkey",
        "owner_agent_id",
        "SET NULL",
    ),
    (
        "schedule_task",
        "fk_schedule_task_admin_agent_id_admin_agent",
        "admin_agent_id",
        "CASCADE",
    ),
    (
        "schedule_task_run",
        "fk_schedule_task_run_admin_agent_id_admin_agent",
        "admin_agent_id",
        "CASCADE",
    ),
)


def _has_table(table: str) -> bool:
    """表是否存在（容忍分表未建/已删，避免在其它环境整条迁移失败）。"""
    bind = op.get_bind()
    result = bind.exec_driver_sql(
        "SELECT 1 FROM information_schema.tables "
        f"WHERE table_name = '{table}' LIMIT 1"
    )
    return result.fetchone() is not None


def _current_ondelete(table: str, constraint: str) -> str:
    """读约束当前 ON DELETE 策略；不存在返回空串。"""
    bind = op.get_bind()
    result = bind.exec_driver_sql(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = "
        f"'{constraint}'"
    )
    row = result.fetchone()
    if row is None:
        return ""
    definition = str(row[0] or "")
    if "ON DELETE SET NULL" in definition:
        return "SET NULL"
    if "ON DELETE CASCADE" in definition:
        return "CASCADE"
    if "ON DELETE RESTRICT" in definition:
        return "RESTRICT"
    return "NO ACTION"


def upgrade() -> None:
    for table, constraint, column, strategy in _TARGETS:
        if not _has_table(table):
            continue
        current = _current_ondelete(table, constraint)
        if current == strategy:
            # 已符合目标（例如手工改过/重复执行）→ 幂等跳过
            continue
        # 先删旧约束（若存在）再加新约束。不能直接 ALTER：PostgreSQL 不支持
        # 修改既有外键的 ondelete，只能 DROP + ADD。
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {constraint}")
        op.execute(
            f"ALTER TABLE {table} "
            f"ADD CONSTRAINT {constraint} "
            f"FOREIGN KEY ({column}) REFERENCES admin_agent(id) "
            f"ON DELETE {strategy}"
        )


def downgrade() -> None:
    # 回退为原始 RESTRICT（默认无 ondelete）
    for table, constraint, column, _strategy in _TARGETS:
        if not _has_table(table):
            continue
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {constraint}")
        op.execute(
            f"ALTER TABLE {table} "
            f"ADD CONSTRAINT {constraint} "
            f"FOREIGN KEY ({column}) REFERENCES admin_agent(id)"
        )
