"""回退：技能涌现改回平台承担（billable=False）

Revision ID: 7c4d5e6f8a9b
Revises: 582c309bdee5
Create Date: 2026-12-04

用户决策（2026-12-04）：
> 「直接把整个记忆巩固设定成平台承担成本就可以了，这样用户完全无感知，
>  而且纯文本处理没多少成本，然后就是把涌现升级重新优化一下，
>  如果不是实时的升级而是只能靠巩固升级，那就一起放到平台承担成本里面就可以了」

理由：
1. **记忆巩固是每日 03:00 定时批处理**（config.py beat_schedule），
   用户当时根本不在工作——半夜扣算力是不可接受的
2. 涌现/升级是**纯文本处理**，成本量级很小
3. 创建技能的升级路径曾被挂在**管理员审批装工具**上，
   用户无法拒绝管理员的操作，更不该为此付费
4. 全链路其余 memory_* feature 本就都是 billable=False，此处对齐

同时撤销 `582c309bdee5` 的 billable=true 变更。
代码侧的 `_charge_skill_upgrade` 调用已删除（见同一提交）。
"""

from alembic import op
import sqlalchemy as sa


revision = "7c4d5e6f8a9b"
# 接到当前**唯一 head**：并行分支 b2c3d4e5f6a8 → f1a2b3c4d5e8 已并入本链
# （b2c3d4e5f6a8 的父级就是本功能的 582c309bdee5）。
# 原本直接挂在 582c309bdee5 之后，但那条路上已续了 workflow_component_only，
# 两条各留 head 会让 `alembic upgrade head` 报 "Multiple head revisions"。
# 仓库规范要求收敛单 head，故改为接在并行分支末端。
down_revision = "f1a2b3c4d5e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE public_ai_feature_config "
            "SET billable = false "
            "WHERE feature_key = 'memory_skill_emergence' "
            "AND billable = true"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE public_ai_feature_config "
            "SET billable = true "
            "WHERE feature_key = 'memory_skill_emergence'"
        )
    )
