"""下线 AtlasCloud 专用生成工具（方案 C 收尾）

## 为什么删（2026-12-02 方案 C 落地）

AtlasCloud 的 15 个专用工具（13 视频 + 2 图片）是「一模型一工具」旧形态的典型：

- 加模型要新写 py + yaml + positions + providers 四件套；
- Agent 面对 18 个同质工具按 `task_keywords` 自然语言匹配，**选错概率高**；
- 能力边界（能否编辑/出 PSD/透明背景）无法程序判定，只能靠模型名猜。

现由**通用工具 + 场景路由**替代：
- `image_generate`（scene: text_to_image / image_edit / image_to_image /
  layer_split / transparent / text_render）
- `video_generate`（scene: text_to_video / image_to_video / video_reference）

## 删除前的实测核查（2026-12-02）

| 检查项 | 结果 |
|---|---|
| App 绑定引用（`app_config.tools`） | 0 条 |
| 前端引用（`ui/src`） | 0 处 |
| 代码引用（除定义处） | 0 处 |
| 模型池 AtlasCloud 模型 | 0 条（两个环境均无） |
| AtlasCloud 凭证 | 未配置 |
| 生产调用记录（`tool_usage_daily`） | 0 次 |

即：**这些工具从未跑通过**，通用工具已覆盖其能力域。

## 为什么必须写迁移

`builtin_tool_sync_service.sync_yaml_to_db()` **只增不删**：providers.yaml 移除
条目后 DB 仍留旧行，工具选择器照旧可选 —— 选到就是「加载即失败」。

Revision ID: c2d3e4f5a6b7
Revises: d4c5b6a7e8f9
Create Date: 2026-12-02
"""

from alembic import op
import sqlalchemy as sa

revision = "c2d3e4f5a6b7"
down_revision = "d4c5b6a7e8f9"
branch_labels = None
depends_on = None

#: 本次下线的 provider（工具行随 provider 级联删除）
_REMOVED_PROVIDERS = ("atlascloud_image", "atlascloud_video")


def upgrade() -> None:
    conn = op.get_bind()
    # 先删工具行、再删 provider 行（按 name 子查询，避免 uuid 数组传参在 PG 下
    # 因类型推断报 "No operator matches"）。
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
    # 悬空工具（选到即失败）。如需恢复能力，应重新实现为通用工具的 scene 分支。
    pass
