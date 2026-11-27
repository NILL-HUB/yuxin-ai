"""工具目录加 kind（mcp/skill），并清空官方 Registry / Smithery 全量索引

背景（2026-11-27 产品决策）：官方 MCP Registry 全量条目（本机实测 26,207 条）几乎
全是英文，无法人工评估；改为「需要时从魔搭按需检索 MCP + Skills，人工收录后走
获取提案审批装配」。本迁移：

- ``tool_source_catalog`` 增加 ``kind``（mcp/skill），Skills 与 MCP 共用同一目录
  与审批链（``external_id`` 带类型前缀区分）；
- 定向删除官方 Registry / Smithery 的历史索引与同步游标（保留代码与开关，
  重新开启源后可再次同步恢复）。

Revision ID: u1f2a3b4c5d6
Revises: t0e1f2a3b4c5
"""

from alembic import op

revision = "u1f2a3b4c5d6"
down_revision = "t0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE tool_source_catalog "
        "ADD COLUMN IF NOT EXISTS kind VARCHAR(32) NOT NULL DEFAULT 'mcp'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS tool_source_catalog_kind_idx "
        "ON tool_source_catalog (kind)"
    )
    # 定向清理：只删官方源与 Smithery 的索引/游标，不动其它源（如 modelscope）
    op.execute(
        "DELETE FROM tool_source_catalog WHERE source IN ('mcp_registry', 'smithery')"
    )
    op.execute(
        "DELETE FROM tool_catalog_source_state WHERE source IN ('mcp_registry', 'smithery')"
    )


def downgrade() -> None:
    # 数据不恢复（重新开启源并触发同步即可重建），只回滚结构
    op.execute("DROP INDEX IF EXISTS tool_source_catalog_kind_idx")
    op.execute("ALTER TABLE tool_source_catalog DROP COLUMN IF EXISTS kind")
