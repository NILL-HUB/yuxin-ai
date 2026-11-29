"""下线 task_classification 公共 AI 配置（死代码清理）

背景（2026-11-30 核查）：`TaskClassifierService.classify()` 全仓**零调用点**
——DI 容器里 `binder.bind(TaskClassifierService, ...)` 注册了，但从未有人获取；
历史 orchestrator 链路已被指挥官（Conductor）取代。该 feature_key 的模型绑定
在运行时从不生效，只在 `/admin/public-ai-features` 上占位，管理员绑了也不会用。

注意：`TaskClassifierService._VALID_INTENTS` **仍在使用**
（`routing_quality_metrics_service` 用它做路由日志意图白名单），故只删配置行、
不删类本身（类里的 classify 等死方法另行清理）。

`public_ai_feature_config` 的 `ensure_builtin_features()` 只增不删，
所以必须显式迁移删除，否则全新环境不会补、老环境永远残留。

Revision ID: a1b2c3d4e5f8
Revises: 7f3a9b2c5d81
"""

from alembic import op

revision = "a1b2c3d4e5f8"
down_revision = "7f3a9b2c5d81"
branch_labels = None
depends_on = None

# 要下线的 feature_key（已在 _BUILTIN_FEATURES 中移除）
_DEAD_FEATURE_KEYS = ("task_classification",)


def upgrade() -> None:
    keys = ", ".join(f"'{k}'" for k in _DEAD_FEATURE_KEYS)
    op.execute(f"DELETE FROM public_ai_feature_config WHERE feature_key IN ({keys})")


def downgrade() -> None:
    # 回滚只恢复登记行本身（admin 的模型绑定无法恢复，需管理员重配）。
    op.execute(
        "INSERT INTO public_ai_feature_config "
        "(feature_key, feature_name, feature_category, model_config_id, "
        " fallback_tier, enabled, billable, created_at, updated_at) "
        "SELECT 'task_classification', '任务分类', 'routing', NULL, "
        "       '2', true, false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
        "WHERE NOT EXISTS ("
        "  SELECT 1 FROM public_ai_feature_config WHERE feature_key = 'task_classification'"
        ")"
    )
