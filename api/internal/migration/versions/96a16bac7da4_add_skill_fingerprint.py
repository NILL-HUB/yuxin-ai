"""skill_package 增加 fingerprint（能力指纹）

Revision ID: 96a16bac7da4
Revises: z6a7b8c9d0e1
Create Date: 2026-12-03

为什么需要（用户反馈）：
> 「本质就是在和用户玩打地鼠的游戏，用户换个词汇但是意思相同就无法命中了，
>  这在中文语义中尤为严重」

此前 skill 只有 name + 一句话技术描述，选择器按字面匹配；中文同义变体
（"记笔记" / "存到 notion" / "归档想法"）全部失效。

fingerprint 存 `SkillFingerprint` 的形状：
  {positioning, capabilities[], boundaries[], required_capabilities[]}
- capabilities：用户视角的白话能力短语，**中英双语**，供语义召回
- boundaries：明确做不了什么，用于排除误命中
- required_capabilities：需要哪些执行器——手册与执行器是一体的，
  选中本技能时随之装载，而不是两个独立工具抢名额

空 dict = 尚未生成（选择器回退旧口径），不需要为存量数据写兼容分支。
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "96a16bac7da4"
down_revision = "z6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "skill_package",
        sa.Column(
            "fingerprint",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
            comment="能力指纹（召回用内部索引）：positioning/capabilities/boundaries/required_capabilities",
        ),
    )


def downgrade() -> None:
    op.drop_column("skill_package", "fingerprint")
