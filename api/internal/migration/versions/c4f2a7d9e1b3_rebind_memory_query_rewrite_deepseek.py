"""记忆检索查询理解回绑 DeepSeek 模型（2026-12-19）

Revision ID: c4f2a7d9e1b3
Revises: b7d8e9f0a1c2
Create Date: 2026-12-19

2026-12-19 实测 GLM-4-9B 做跨语言翻译/指代消解/查询改写的严格可用率仅
89%/90%/73%（独立 judge 90%/99%/60%，改写会丢编号或新增事实）；
按用户决定回绑 active 的 deepseek/deepseek-v4.1-flash（按 provider/model_name 查找，
不硬编码环境 UUID），并配合代码放宽 QueryRewriteConfig.timeout_seconds 2.5→12s
及召回等待预算（外部 14s / 普通 18s / 开放式 20s / 深回忆 30s；指挥官复杂度
simple 14s / moderate·medium 17s / complex 22s；迁移本身改
public_ai_feature_config.model_config_id）。
"""
from alembic import op
import sqlalchemy as sa

revision = "c4f2a7d9e1b3"
down_revision = "b7d8e9f0a1c2"
branch_labels = None
depends_on = None

_DEEPSEEK_MODEL = "deepseek/deepseek-v4.1-flash"
_GLM_MODEL = "THUDM/GLM-4-9B-0414"


def _active_model_id(conn, model_name: str):
    return conn.execute(
        sa.text(
            """SELECT id FROM resource_pool_config
               WHERE status='active' AND model_name=:m
               ORDER BY priority DESC LIMIT 1"""
        ),
        {"m": model_name},
    ).scalar()


def upgrade() -> None:
    conn = op.get_bind()
    ds_id = _active_model_id(conn, _DEEPSEEK_MODEL)
    if ds_id is not None:
        conn.execute(
            sa.text(
                """UPDATE public_ai_feature_config
                   SET model_config_id = :mid
                   WHERE feature_key = 'memory_query_rewrite'"""
            ),
            {"mid": str(ds_id)},
        )


def downgrade() -> None:
    conn = op.get_bind()
    glm_id = _active_model_id(conn, _GLM_MODEL)
    if glm_id is not None:
        conn.execute(
            sa.text(
                """UPDATE public_ai_feature_config
                   SET model_config_id = :mid
                   WHERE feature_key = 'memory_query_rewrite'"""
            ),
            {"mid": str(glm_id)},
        )
