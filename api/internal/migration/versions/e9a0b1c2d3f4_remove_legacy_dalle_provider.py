"""remove legacy dalle builtin provider/tool

下线内置 `dalle`（DALLE3 文生图）：它是旧版 CoAI 时代的**平行机制**——直接依赖
`OPENAI_API_KEY` 环境变量（违反「系统配置统一走 admin」），且运行时必然失败
（实测：`openai.OpenAIError: The api_key client option must be set`）。图像生成
已由模型池驱动的 `qwen_image_text_to_image` / `atlascloud_gpt_image_2_*` 承担。

危害实证（2026-10-14 真机验收）：小钰自主出片时选中 `builtin:dalle:dalle3`，
加载即抛错、白耗一次迭代（同类失败在一次任务里出现 4 次）。

`builtin_tool_sync_service.sync_yaml_to_db()` **只增不删**：providers.yaml 移除条目后
DB 仍留旧行、选择器照旧可选，故必须在此显式清理（无任何 app 绑定该工具，已核查）。

Revision ID: e9a0b1c2d3f4
Revises: d8f9a0b1c2e3
Create Date: 2026-10-14
"""

from alembic import op
import sqlalchemy as sa

revision = "e9a0b1c2d3f4"
down_revision = "d8f9a0b1c2e3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    # 先删工具行、再删 provider 行（按 name 子查询，避免把 uuid 数组传参——PG 下
    # `= ANY(:ids)` 会因类型推断报 "No operator matches"）。
    conn.execute(
        sa.text(
            "DELETE FROM builtin_tool WHERE provider_id IN "
            "(SELECT id FROM builtin_tool_provider WHERE name = 'dalle')"
        )
    )
    conn.execute(sa.text("DELETE FROM builtin_tool_provider WHERE name = 'dalle'"))


def downgrade() -> None:
    # 不恢复：该 provider 已从代码库删除，恢复 DB 行只会造出无法实例化的悬空工具。
    pass
