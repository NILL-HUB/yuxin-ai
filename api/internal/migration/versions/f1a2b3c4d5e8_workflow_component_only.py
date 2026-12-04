"""工作流板块收缩为组件层（下线「工作流应用」形态与执行回放）

背景（2026-12-04 决策）：`workflow_run` 0 条、`wf_` 工具调用 0 次、
`workflow_component_call` 仅 5 次且集中在 7 分钟内打同一条演示工作流；
而引擎 + 编辑器前后端约 8.4k 行。结论：**保留引擎**（`wf_*` 工具装配、
模板、组件调用统计），**删除产品面**：

1. 「工作流应用」（`app.app_type='workflow'`）——2026-10-28 起已被冻结
   （导入/发布双门禁拒绝），本次连同绑定列一起删除；
2. 用户侧独立工作流 API（`/workflows*`，含 draft-graph / debug / runs）、
   图编辑器与执行回放 UI；
3. 执行回放相关表 `workflow_node_execution` / `workflow_run` 与调试结果表
   `workflow_result`（写入方 `debug_workflow` 已删，零读取方）。

保留：`workflow` / `workflow_version` / `workflow_component_call` 三表，
`workflow_service` 的管理端发布/版本审批/导入导出/图校验与模板播种。

Revision ID: f1a2b3c4d5e8
Revises: b2c3d4e5f6a8
"""

from alembic import op

revision = "f1a2b3c4d5e8"
down_revision = "b2c3d4e5f6a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 工作流应用形态：先删该类应用（含其草稿/发布配置由外键级联或后续清理），
    #    再删绑定列。app_type='workflow' 自 2026-10-28 起已被门禁冻结，本地仅 1 条演示数据。
    op.execute(
        "DELETE FROM app_config_version WHERE app_id IN "
        "(SELECT id FROM app WHERE app_type = 'workflow')"
    )
    op.execute(
        "DELETE FROM conversation WHERE app_id IN "
        "(SELECT id FROM app WHERE app_type = 'workflow')"
    )
    op.execute("DELETE FROM app WHERE app_type = 'workflow'")
    op.execute("ALTER TABLE app_config_version DROP COLUMN IF EXISTS workflow_id")

    # 2) 执行回放表（写方已删、无读方）
    op.execute("DROP TABLE IF EXISTS workflow_node_execution")
    op.execute("DROP TABLE IF EXISTS workflow_run")
    op.execute("DROP TABLE IF EXISTS workflow_result")

    # 3) 调试标记列：图编辑器下线后无写入方，发布门禁改为直接校验图结构
    op.execute("ALTER TABLE workflow DROP COLUMN IF EXISTS is_debug_passed")


def downgrade() -> None:
    # 结构可按模型定义重建；数据（运行记录/调试结果）不可恢复，属有意取舍。
    op.execute("ALTER TABLE workflow ADD COLUMN IF NOT EXISTS is_debug_passed BOOLEAN NOT NULL DEFAULT false")
    op.execute("ALTER TABLE app_config_version ADD COLUMN IF NOT EXISTS workflow_id UUID")
