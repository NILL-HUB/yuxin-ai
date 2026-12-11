"""desktop_device 增加物理机器身份 machine_key

需求（2026-12-03 用户反馈「解绑了还在 / 重复设备 / 会话被判离线」）：

`device_id` 存在客户端 userData 里，生产版与 Dev 版安装形态、以及重装后的
userData 不同，同一台机器会注册出多条「设备」。旧 device_id 被解绑后，机器
其实以新身份在线，但历史会话仍绑着旧 device_id → 前端只看该 device_id 是否
online → 会话被误判「离线 · 历史可看」。

归并键是物理机器身份（主机名 + 平台 + 架构），会话仍按 device_id 归属，
不改历史数据。历史行无法反推机器身份，留空串（读路径退化为按 device_id 判）。

Revision ID: z6a7b8c9d0e1
Revises: 3481ca99cffc
"""

from alembic import op
import sqlalchemy as sa


revision = "z6a7b8c9d0e1"
down_revision = "3481ca99cffc"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "desktop_device",
        sa.Column(
            "machine_key",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("''::character varying"),
            comment="物理机器身份（主机名+平台+架构），同机多安装形态归并键",
        ),
    )
    op.create_index(
        "desktop_device_machine_key_idx",
        "desktop_device",
        ["account_id", "machine_key"],
    )


def downgrade() -> None:
    op.drop_index("desktop_device_machine_key_idx", table_name="desktop_device")
    op.drop_column("desktop_device", "machine_key")
