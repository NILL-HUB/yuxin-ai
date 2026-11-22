"""App 增加 is_routable：把「可被指挥官调度」从「公开到广场」拆开

背景（2026-11-22）：用户要求「应用先不在用户入口显示，但指挥官要能正常调用」。
`is_public` 同时是广场展示与路由候选的硬条件；直接置 True 会让未上架的应用
出现在应用商店。本迁移新增 `is_routable`：路由检索条件改为
`is_public OR is_routable`，广场列表仍只看 `is_public`。

Revision ID: f3c4d5e6a7b8
Revises: d0e1f2a3b4c5
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "f3c4d5e6a7b8"
down_revision = "d0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app",
        sa.Column(
            "is_routable",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
            comment="仅可被指挥官/公开 Agent 检索调度，不在广场展示",
        ),
    )


def downgrade() -> None:
    op.drop_column("app", "is_routable")
