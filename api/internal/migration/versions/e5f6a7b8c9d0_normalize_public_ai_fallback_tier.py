"""normalize public_ai_feature_config.fallback_tier to numeric model-pool tiers

Revision ID: e5f6a7b8c9d0
Revises: z9d0e1f2a3b4
Create Date: 2026-10-27 14:40:00.000000

背景：

``public_ai_feature_config.fallback_tier`` 长期混用两套词表——27 条历史数据是
字符串 ``cheap``，9 条是数字 ``1/2/3``。运行时 ``get_feature_fallback_tier``
虽然做了别名归一化，但后台下拉框只认 ``cheap/standard/strong``，数字档位在 UI
上显示裸码，管理员无法按模型池的统一口径理解/编辑。

本迁移把库内数据统一为**模型池数字档位**（0-5）。映射口径与代码既有
``runtime_model_pool_service.LEGACY_TIER_ALIASES``（单一权威）一致：

- cheap    -> 1（经济）
- standard -> 2（标准）
- strong   -> 3（高性能）
- premium  -> 3
- vision   -> 4
- long_context -> 5

downgrade 还原字符串档位（4/5 还原为 vision/long_context），保证可回滚。
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "e5f6a7b8c9d0"
down_revision = "z9d0e1f2a3b4"
branch_labels = None
depends_on = None

_UPGRADE_ALIASES = (
    ("cheap", "1"),
    ("standard", "2"),
    ("strong", "3"),
    ("premium", "3"),
    ("vision", "4"),
    ("long_context", "5"),
)

_DOWNGRADE_ALIASES = (
    ("1", "cheap"),
    ("2", "standard"),
    ("3", "strong"),
    ("4", "vision"),
    ("5", "long_context"),
)


def upgrade() -> None:
    for legacy, numeric in _UPGRADE_ALIASES:
        op.execute(
            "UPDATE public_ai_feature_config "
            f"SET fallback_tier = '{numeric}' "
            f"WHERE LOWER(TRIM(fallback_tier)) = '{legacy}'"
        )


def downgrade() -> None:
    for numeric, legacy in _DOWNGRADE_ALIASES:
        op.execute(
            "UPDATE public_ai_feature_config "
            f"SET fallback_tier = '{legacy}' "
            f"WHERE TRIM(fallback_tier) = '{numeric}'"
        )
