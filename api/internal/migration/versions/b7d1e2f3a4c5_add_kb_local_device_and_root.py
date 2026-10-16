"""add local_device_id and local_root to knowledge_base

用户设计（2026-10-17）：本地知识库 = **设备私有**——UI 按设备过滤可见性
（换设备看不到）；Agent 经会话绑定设备仍可跨设备访问；云端库全设备可见。
创建本机库可选自定义存储目录（空 = 桌面端默认目录）。

- local_device_id：本机库的归属设备（空串 = 未记录 / 云端库）
- local_root：本库的自定义存储根目录（空串 = 桌面端默认根）

Revision ID: b7d1e2f3a4c5
Revises: f4f797c6a068
Create Date: 2026-10-17
"""

from alembic import op
import sqlalchemy as sa

revision = "b7d1e2f3a4c5"
down_revision = "f4f797c6a068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_base",
        sa.Column(
            "local_device_id",
            sa.String(length=128),
            nullable=False,
            server_default=sa.text("''::character varying"),
        ),
    )
    op.add_column(
        "knowledge_base",
        sa.Column(
            "local_root",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''::text"),
        ),
    )
    # 设备维度过滤是列表热路径（用户端每次列库都按 requester 设备过滤）
    op.create_index(
        "knowledge_base_local_device_idx", "knowledge_base", ["local_device_id"]
    )


def downgrade() -> None:
    op.drop_index("knowledge_base_local_device_idx", table_name="knowledge_base")
    op.drop_column("knowledge_base", "local_root")
    op.drop_column("knowledge_base", "local_device_id")
