"""seed assistant agent app (小钰)

Revision ID: b8c9d0e1f2a3
Revises: 8d2e0f5a3b4c
Create Date: 2026-10-12 00:00:00.000000

补建**助手身份应用「小钰」**——它是 `assistant_agent_resolver` 按 `app.name`
解析助手应用 id 的**权威键**（见 `k5f6a7b8c9d0` 迁移的说明），本该存在。

为什么现在才补：该记录长期缺失，导致解析器落到 env `ASSISTANT_AGENT_ID` 兜底，
而兜底值是一个**悬空 id**（app 表无此记录）。后果是每次定时任务执行都把悬空 id
写进 `conversation.app_id`，会话列表里这些条目的 `app_name` 恒为空；同时
`ASSISTANT_AGENT_ID` 还有 4 处**绕过解析器直读**，与 DB 事实不一致。

形态（与"零对外能力"对齐）：
- ``account_id = NULL``：平台级资源（`App` 模型注释即如此；`app.account` 的
  消费方都带空值守卫）；
- ``status = draft``：不生成 WebApp token（`token_with_default` 在非 published
  时返回空），``/web-apps/<token>`` 不可用 —— 助手应用不需要任何对外入口；
- ``is_public = false``：不进 Agent 池候选（需 ``is_public=True``）、不进公共
  Agent 向量索引（``upsert_public_app`` 要求 ``is_public=True``）、不上商店。

幂等：仅当不存在同名记录时插入；不覆盖任何已有行。
"""
from alembic import op
import sqlalchemy as sa

revision = "b8c9d0e1f2a3"
down_revision = "8d2e0f5a3b4c"
branch_labels = None
depends_on = None

APP_NAME = "小钰"
APP_DESCRIPTION = "平台内置的助手身份应用（会话与定时任务的归属载体，勿删）"


def upgrade():
    conn = op.get_bind()
    exists = conn.execute(
        sa.text("SELECT COUNT(*) FROM app WHERE name = :name"), {"name": APP_NAME}
    ).scalar()
    if exists:
        return
    conn.execute(
        sa.text(
            # created_at / updated_at **必须显式给出**：这两列在模型上有 server_default，
            # 但**空库**按迁移链建表时并不带 default（历史迁移与模型的漂移），
            # 缺省会直接 NotNullViolation —— 即"生产首次部署会崩"。显式传 now()
            # 让两种库（已建库 / 空库）结果一致，不依赖列 default。
            "INSERT INTO app (id, account_id, name, icon, description, status, "
            "app_type, is_public, tags, agent_metadata, created_at, updated_at) "
            "VALUES (uuid_generate_v4(), NULL, :name, '', :description, 'draft', "
            "'chatbot', false, '[]'::jsonb, '{}'::jsonb, now(), now())"
        ),
        {"name": APP_NAME, "description": APP_DESCRIPTION},
    )


def downgrade():
    conn = op.get_bind()
    # 仅在**未被任何会话引用**时删除：已承载会话的助手应用不能回滚掉，
    # 否则解析会再次落回悬空 env 值（正是本迁移要消除的状态）。
    referenced = conn.execute(
        sa.text("SELECT COUNT(*) FROM conversation WHERE app_id = ("
                "SELECT id FROM app WHERE name = :name)"),
        {"name": APP_NAME},
    ).scalar()
    if referenced:
        return
    conn.execute(sa.text("DELETE FROM app WHERE name = :name"), {"name": APP_NAME})
