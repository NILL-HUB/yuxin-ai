"""account_session 增加 device_id（多设备独立会话，修「两台电脑互相顶」）

## 背景（2026-11-30 用户需求）

产品要求三条同时成立：
1. **同一设备多标签页**：共用同一 token，想开多少页签都行，**不新增登录、不受并发限制**；
2. **家里电脑 + 公司电脑**：视为两台设备，各自独立 token，**互不顶掉**；
3. **密码泄漏场景**：攻击者登录即「新设备」，由二次验证拦截（
   `AUTH_LOGIN_CHALLENGE_ENABLED` 已开启，按「IP 变化」判定）。

## 现状与缺口

- 二次验证机制早已存在且完善（`_should_require_login_challenge`），
  本次已把生产开关从 `false` 打开（`orchestration_feature_flag`）—— 见提交说明。
- 但「会话隔离」只有 `client_type`（web/desktop/mobile）一个维度，
  **所有浏览器都是 `web`**，于是「家里 + 公司两台电脑」必然互相顶掉。
- 前端 `X-Device-Id` 只由 Electron 注入（`getDesktopDeviceId` 读
  `__DESKTOP_CONFIG__`），**Web 环境永远为空**。

## 本迁移

给 `account_session` 加 `device_id`（`varchar(128)`，默认空串，非空）。
吊销逻辑据此在**同一 client_type 内按设备隔离**。

**兼容策略（不做旧数据回填）**：
`device_id` 为空的历史会话按「同 client_type 单会话」的既有行为处理——
它们会在用户下次登录时自然被替换，不需要批量回填（离线开发模式原则：
不为旧数据写兼容分支，但也不能让旧行阻塞新逻辑）。

Revision ID: d4c5b6a7e8f9
Revises: f9e8d7c6b5a4
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d4c5b6a7e8f9"
down_revision = "f9e8d7c6b5a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    # 幂等：列已存在则跳过（容器内重复执行安全）
    exists = bind.execute(
        sa.text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'account_session' AND column_name = 'device_id' LIMIT 1"
        )
    ).fetchone()
    if exists:
        return
    op.add_column(
        "account_session",
        sa.Column(
            "device_id",
            sa.String(length=128),
            nullable=False,
            server_default=sa.text("''::character varying"),
        ),
    )
    # 按 (account_id, client_type, device_id) 查活跃会话：吊销时要快速找出
    # 「同账号同类型同设备的其它会话」，没有索引会全表扫（会话表随登录增长）。
    op.execute(
        "CREATE INDEX IF NOT EXISTS account_session_account_device_idx "
        "ON account_session (account_id, client_type, device_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS account_session_account_device_idx")
    op.drop_column("account_session", "device_id")
