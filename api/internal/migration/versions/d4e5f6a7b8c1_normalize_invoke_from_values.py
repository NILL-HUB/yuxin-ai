"""normalize invoke_from dirty enum values ("InvokeFrom.XXX" -> "xxx")

Revision ID: d4e5f6a7b8c1
Revises: e5f6a7b8c9d0
Create Date: 2026-10-27

背景：历史写入点把 InvokeFrom 枚举对象直接转成字符串（``str(enum)``），DB 中
出现 ``InvokeFrom.ASSISTANT_AGENT`` 一类脏值。读取侧虽已做归一
（``routing_log_service.normalize_invoke_from`` / SQL ``invoke_from_expr``），
但数据本身仍是脏的，且会污染成本看板/渠道维度。

写入侧已在代码中统一使用枚举 ``.value``；本迁移负责把历史脏值改成规范代码。
字段类型已用 information_schema 实测，全部为 varchar（非 PG 枚举类型）：

- conversation.invoke_from          varchar(255)
- message.invoke_from               varchar(255)
- message_agent_thought.invoke_from varchar(255)
- routing_log.invoke_from           varchar(32)
- task_episode.invoke_from          varchar(64)

downgrade 为 no-op：脏值是错误表示，不存在可还原的原始信息。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "d4e5f6a7b8c1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None

# invoke_from 列的全部落库位置（新增表若带该列需同步登记）。
_INVOKE_FROM_TABLES = (
    "conversation",
    "message",
    "message_agent_thought",
    "routing_log",
    "task_episode",
)

# "InvokeFrom." 长度 11，substr 从 12 开始即枚举成员名。
_DIRTY_PREFIX_SQL = "WHERE invoke_from LIKE 'InvokeFrom.%'"


def upgrade() -> None:
    connection = op.get_bind()
    for table in _INVOKE_FROM_TABLES:
        connection.execute(
            sa.text(
                f"UPDATE {table} "
                "SET invoke_from = lower(substr(invoke_from, 12)) "
                f"{_DIRTY_PREFIX_SQL}"
            )
        )


def downgrade() -> None:
    # 数据修正迁移：脏值是历史错误表示，无法还原也不应还原。
    pass
