"""question embedding table

「可能问法」向量表：把写入时为每条记忆生成的问题式锚点（metadata.questions）
分别向量化，供召回时用「查询 ↔ 问法」的语义相似度直接命中。

为什么需要（2026-11-10 实测，真实写入链路语料）：
- 只做字面（别名/原话/问法进倒排）时，口语改写类问法卡在 44.7%；
- 把问法也做向量后，候选级并集把这批问法拉到 **94.7%**（followup 57.9%→92.1%），
  因为问法的句式与意图（「够不够」「要多久」）与用户真实提问更接近，
  与记忆摘要的语义距离显著小于「查询 ↔ 摘要」。

Revision ID: z5e6f7a8b9c0
Revises: a9f8e7d6c5b4
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "z5e6f7a8b9c0"
down_revision = "a9f8e7d6c5b4"
branch_labels = None
depends_on = None

_DIMENSION = 1536
_TABLE = "user_memory_question_embedding_1536"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            memory_id UUID NOT NULL REFERENCES user_memory(id) ON DELETE CASCADE,
            owner_account_id UUID NOT NULL REFERENCES account(id) ON DELETE CASCADE,
            q_index INTEGER NOT NULL DEFAULT 0,
            question TEXT NOT NULL DEFAULT '',
            embedding vector({_DIMENSION}) NOT NULL,
            created_at TIMESTAMP(0) NOT NULL DEFAULT CURRENT_TIMESTAMP(0)
        )
        """
    )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_TABLE}_owner_idx ON {_TABLE} (owner_account_id)"
    )
    op.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {_TABLE}_mem_q_idx "
        f"ON {_TABLE} (memory_id, q_index)"
    )
    # HNSW 余弦索引：与 user_memory_embedding_* 同口径（<=> 余弦距离）
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_TABLE}_hnsw_idx ON {_TABLE} "
        f"USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {_TABLE}")
