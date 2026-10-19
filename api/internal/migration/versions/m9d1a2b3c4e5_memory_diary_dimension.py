"""记忆双维度：episode_summary → diary（并修非法枚举 prefe）

背景（2026-10-19）：记忆系统按用户要求拆成两个维度——
- **长期记忆**：`episode`（高价值/显式事件）+ identity/preference/habit/goal/capability；
- **日记**：`diary`（"今天用户干了什么"的流水，不参与常规召回，按留存期清理）。

旧实现把每条回复的摘要写成 `episode_summary`：PG 是这个类型，图节点却写
`memory_type='episode'` → 同一记录两套身份；召回走图时会被当成事件记忆命中。
本迁移把 PG 类型改成 `diary`，并在图侧由 `scripts/migrate_memory_diary.py`
把对应节点改标 `Diary`。

Revision ID: m9d1a2b3c4e5
Revises: c8e2f3a4b5d6
Create Date: 2026-10-19
"""

from alembic import op

revision = "m9d1a2b3c4e5"
down_revision = "c8e2f3a4b5d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 旧的「每轮对话摘要」= 日记（不是长期事件记忆）
    op.execute(
        "UPDATE user_memory SET memory_type = 'diary' "
        "WHERE memory_type = 'episode_summary'"
    )
    # 2) 历史脏值（LLM 输出的截断/拼写）归一到合法枚举
    op.execute(
        "UPDATE user_memory SET memory_type = 'preference' "
        "WHERE memory_type = 'prefe'"
    )


def downgrade() -> None:
    # 回退到旧口径：日记还原为 episode_summary（只影响 2026-10-19 之后写入的日记，
    # 但回退本身是整表操作，可接受的降级语义是"把它们都当旧摘要"）
    op.execute(
        "UPDATE user_memory SET memory_type = 'episode_summary' "
        "WHERE memory_type = 'diary'"
    )
