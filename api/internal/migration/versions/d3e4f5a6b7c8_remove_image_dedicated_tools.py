"""下线图片生成专用工具（方案 C 收尾，第二步）

## 为什么删（2026-12-02 方案 C）

继 `atlascloud_*` 之后，再把剩余 5 个「一模型一工具」的图片专用工具下线：

| 工具 | 硬编码模型 |
|---|---|
| `qwen_image_text_to_image` | 模型池（唯一池驱动的一个） |
| `qwen_image_edit` | Qwen-Image-Edit |
| `qwen_image_edit_2509` | Qwen-Image-Edit-2509 |
| `siliconflow_kolors_text_to_image` | Kolors |
| `stability_text_to_image` | Stable Diffusion |

它们的参数是 `image_generate` 的**子集**（prompt / image / size 部分甚至没进 schema），
能力已被 `image_generate` 的 scene 全覆盖：

| scene | 覆盖的旧工具 |
|---|---|
| `text_to_image` | qwen_image_text_to_image / siliconflow_kolors / stability |
| `image_edit` | qwen_image_edit / qwen_image_edit_2509 |
| `image_to_image` / `layer_split` / `transparent` / `text_render` | 新增能力（旧工具没有） |

## 删除前核查（2026-12-02）

| 检查项 | 结果 |
|---|---|
| App 绑定引用（两环境 `app_config.tools`） | 0 条 |
| 代码引用（除定义处） | 已同步改：系统提示词、工具策略 hard-fail 表、预挂载表、调度前缀表 |
| 生产调用记录 | 12 次，但全部集中在 `2026-11-30 01:46:11` 同一秒、100% 成功率 —— 同一次批量验证，非真实用户使用 |

## 为什么必须写迁移

`builtin_tool_sync_service.sync_yaml_to_db()` **只增不删**：providers.yaml 移除条目后
DB 仍留旧行、工具选择器照旧可选，选到即「加载即失败」。

Revision ID: d3e4f5a6b7c8
Revises: c2d3e4f5a6b7
Create Date: 2026-12-02
"""

from alembic import op
import sqlalchemy as sa

revision = "d3e4f5a6b7c8"
down_revision = "c2d3e4f5a6b7"
branch_labels = None
depends_on = None

#: 本次下线的 provider（工具行随 provider 一并清理）
_REMOVED_PROVIDERS = ("qwen", "siliconflow", "stability")


def upgrade() -> None:
    conn = op.get_bind()
    for provider_name in _REMOVED_PROVIDERS:
        conn.execute(
            sa.text(
                "DELETE FROM builtin_tool WHERE provider_id IN "
                "(SELECT id FROM builtin_tool_provider WHERE name = :name)"
            ),
            {"name": provider_name},
        )
        conn.execute(
            sa.text("DELETE FROM builtin_tool_provider WHERE name = :name"),
            {"name": provider_name},
        )


def downgrade() -> None:
    # 不恢复：provider 与工具代码已从代码库删除，恢复 DB 行只会造出无法实例化的
    # 悬空工具。如需恢复某个供应商的专属能力，应扩展 `generation` 的场景分支。
    pass
