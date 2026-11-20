"""回填历史应用的工作流绑定到草稿配置快照

Revision ID: d0e1f2a3b4c5
Revises: b7c6d5e4f3a2

背景（2026-11-20 组件模式真实测试）：`app_config`（旧主表）与
`app_config_version`（版本快照，运行时读 draft 版本）是两套存储。
`app_config_version` 引入后，**历史应用只回填了部分字段**：draft 版本行的
`workflows` / `workflow_id` 为空，而旧主表里仍有绑定——运行时读 draft →
工作流组件（wf_ 工具）对所有这类老应用**完全不加载**，表现为「组件模式好像
从没工作过」（实测「多语言翻译」应用：`app_config.workflows` 有绑定，
`app_config_version.workflows=[]`，Agent 工具池 0 个 wf 工具）。

本迁移只在 **draft 版本对应字段为空** 时，用旧主表的同名字段回填，
不覆盖任何已存在的草稿内容（幂等，可重复执行）。

回滚：数据回填无法逆向（不删除已回填的绑定），downgrade 为空操作。
"""

from __future__ import annotations

from alembic import op

revision = "d0e1f2a3b4c5"
down_revision = "b7c6d5e4f3a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. workflows（jsonb 数组）：draft 为空且主表非空时回填。
    #    ⚠️ 两份存储**元素格式不同**：旧主表 `app_config.workflows` 是
    #    `[{"id": "...", "name": ...}]`（展示结构），运行时 draft 期望
    #    `["<uuid>", ...]`（_process_and_validate_workflows 直接把元素当 UUID 查）。
    #    直接复制会让 `Workflow.id.in_([dict])` 抛绑定错误（实测踩中），
    #    因此回填时统一抽 `elem->>'id'`。
    op.execute(
        """
        UPDATE app_config_version v
        SET workflows = (
                SELECT jsonb_agg(to_jsonb(elem->>'id'))
                FROM jsonb_array_elements(c.workflows) elem
            ),
            updated_at = CURRENT_TIMESTAMP(0)
        FROM app_config c
        WHERE v.app_id = c.app_id
          AND v.config_type = 'draft'
          AND COALESCE(jsonb_array_length(v.workflows), 0) = 0
          AND COALESCE(jsonb_array_length(c.workflows), 0) > 0
        """
    )
    # 1b. 已按旧结构（对象元素）污染的 draft 行：归一为 UUID 字符串数组
    op.execute(
        """
        UPDATE app_config_version v
        SET workflows = (
                SELECT jsonb_agg(
                    CASE WHEN jsonb_typeof(elem) = 'object' THEN to_jsonb(elem->>'id') ELSE elem END
                )
                FROM jsonb_array_elements(v.workflows) elem
            ),
            updated_at = CURRENT_TIMESTAMP(0)
        WHERE v.config_type = 'draft'
          AND jsonb_typeof(v.workflows) = 'array'
          AND EXISTS (
              SELECT 1 FROM jsonb_array_elements(v.workflows) e
              WHERE jsonb_typeof(e) = 'object'
          )
        """
    )
    # 2. workflow_id（历史单值列）：draft 为空且主表非空时回填
    op.execute(
        """
        UPDATE app_config_version v
        SET workflow_id = c.workflow_id,
            updated_at = CURRENT_TIMESTAMP(0)
        FROM app_config c
        WHERE v.app_id = c.app_id
          AND v.config_type = 'draft'
          AND v.workflow_id IS NULL
          AND c.workflow_id IS NOT NULL
        """
    )


def downgrade() -> None:
    """数据回填不可逆（不删除已回填的工作流绑定）。"""
    pass
