"""记忆检索查询理解绑定快速模型（2026-12-19）

Revision ID: e4c5d6e7f8a9
Revises: 53f9751eba95
Create Date: 2026-12-19

为什么：memory_query_rewrite 承载召回前的查询改写/跨语言翻译/指代消解，全是
轻量短 prompt 任务。2026-12-19 实测绑定 deepseek-v4.1-flash 单次 3–5s，超过
2.5s 改写超时预算导致链路整体降级；改绑活跃的 GLM-4-9B（约 0.3–1s）后跨语言
与追问召回恢复。迁移按 provider/model_name 查找，不硬编码环境 UUID。
"""
from alembic import op
import sqlalchemy as sa

revision = "e4c5d6e7f8a9"
down_revision = "53f9751eba95"
branch_labels = None
depends_on = None

_FAST_PROVIDER = "SiliconFlow"
_FAST_MODEL = "THUDM/GLM-4-9B-0414"
_PREV_MODEL = "deepseek/deepseek-v4.1-flash"


def upgrade() -> None:
    conn = op.get_bind()
    fast_id = conn.execute(
        sa.text(
            """SELECT id FROM resource_pool_config
               WHERE status='active' AND provider=:p AND model_name=:m
               ORDER BY priority DESC LIMIT 1"""
        ),
        {"p": _FAST_PROVIDER, "m": _FAST_MODEL},
    ).scalar()
    conn.execute(
        sa.text(
            """UPDATE public_ai_feature_config
               SET feature_name = '记忆检索查询理解',
                   feature_description = '召回前做记忆查询理解（口语改写、英文/混合语言翻译、多轮指代消解、跨语言桥接），失败自动退回原查询'
               WHERE feature_key = 'memory_query_rewrite'"""
        )
    )
    if fast_id is not None:
        conn.execute(
            sa.text(
                """UPDATE public_ai_feature_config
                   SET model_config_id = :mid
                   WHERE feature_key = 'memory_query_rewrite'"""
            ),
            {"mid": str(fast_id)},
        )


def downgrade() -> None:
    conn = op.get_bind()
    prev_id = conn.execute(
        sa.text(
            """SELECT id FROM resource_pool_config
               WHERE status='active' AND model_name=:m
               ORDER BY priority DESC LIMIT 1"""
        ),
        {"m": _PREV_MODEL},
    ).scalar()
    conn.execute(
        sa.text(
            """UPDATE public_ai_feature_config
               SET feature_name = '记忆检索查询改写',
                   feature_description = '召回前把口语问句改写成完整检索查询，与原查询并集召回（超时/失败自动退回单查询）'
               WHERE feature_key = 'memory_query_rewrite'"""
        )
    )
    if prev_id is not None:
        conn.execute(
            sa.text(
                """UPDATE public_ai_feature_config
                   SET model_config_id = :mid
                   WHERE feature_key = 'memory_query_rewrite'"""
            ),
            {"mid": str(prev_id)},
        )
