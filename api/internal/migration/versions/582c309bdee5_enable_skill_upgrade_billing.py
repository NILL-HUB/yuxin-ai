"""memory_skill_emergence 开启计费（billable=True）

Revision ID: 582c309bdee5
Revises: z8a9b0c1d2e3
Create Date: 2026-12-04

用户决策（2026-12-03）：
> 「实际上这个问题直接在升级的时候扣用户的算力升级就完事了」

技能升级 = 一次 LLM 调用（模板 + 检索指纹同批产出），成本应由用户承担。

**为什么必须用迁移而不是改代码**：
`PublicAIFeatureService.ensure_builtin_features()` 是「只补不覆盖」——
已存在的 feature_key 直接 continue（保留管理员在 admin 的配置）。
所以代码里把 billable 改成 True 对**存量库无效**，必须写数据迁移。
（同类历史坑：RBAC 的 initialize_defaults 只增不删，下线功能需迁移清理。）

幂等：只在当前值为 false 时更新；enabled/model 绑定一律不动。
"""

from alembic import op
import sqlalchemy as sa


revision = "582c309bdee5"
down_revision = "z8a9b0c1d2e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE public_ai_feature_config "
            "SET billable = true "
            "WHERE feature_key = 'memory_skill_emergence' "
            "AND billable = false"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE public_ai_feature_config "
            "SET billable = false "
            "WHERE feature_key = 'memory_skill_emergence'"
        )
    )
