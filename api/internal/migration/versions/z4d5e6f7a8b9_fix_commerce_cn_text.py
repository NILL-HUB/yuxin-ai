"""修正商务配置中文文案乱码（payment_provider_config.name / billing_config.description）

Revision ID: z4d5e6f7a8b9
Revises: w7e8f9a0b1c2
Create Date: 2026-10-27

背景：历史数据经非 UTF-8 通道写入，中文被替换成 `?`：
- payment_provider_config.name: alipay='???'、wechat='wechat'；
- billing_config.description: credits_per_1k_tokens 含 `?`，credits_per_yuan 为空。

本迁移只**从代码默认值回填被损坏/缺失的值**，不覆盖管理员已编辑的正常文案：
- payment_provider_config: 仅当 name 为空 / 全为 `?` / 等于 provider 代码时回填；
- billing_config: 仅当 description 为空 / 含 `?` 时回填。

数据修正迁移无原始乱码可还原，downgrade 为 no-op。
"""
from alembic import op
import sqlalchemy as sa

revision = "z4d5e6f7a8b9"
down_revision = "w7e8f9a0b1c2"
branch_labels = None
depends_on = None

# 与 internal/service/payment_config_service.DEFAULT_PROVIDER_NAMES 保持一致
PAYMENT_PROVIDER_NAMES = {
    "wechat": "微信支付",
    "alipay": "支付宝",
}

# 与 internal/service/admin_billing_config_service.py 及各定价配置的默认描述保持一致
BILLING_CONFIG_DESCRIPTIONS = {
    "credits_per_1k_tokens": "每 1000 token 消耗的算力值（默认 1）",
    "credits_per_yuan": "汇率锚：1 元人民币折合的算力值（成本→算力折算，默认 100）",
    "default_margin_ratio": "自动定价助手默认目标毛利率",
    "min_margin_ratio": "双界校验：售价不低于成本×1+该值",
    "official_price_cap_ratio": "双界校验：售价不高于官方价×该值",
    "peak_valley_timezone": "谷峰判定时区",
    "usd_to_cny": "美元计价供应商成本折算汇率",
}


def upgrade() -> None:
    connection = op.get_bind()

    for provider, name in PAYMENT_PROVIDER_NAMES.items():
        connection.execute(
            sa.text(
                "UPDATE payment_provider_config "
                "SET name = :name, updated_at = CURRENT_TIMESTAMP(0) "
                "WHERE provider = :provider "
                "AND (name IS NULL OR name = '' OR name = :provider "
                "     OR position('?' in name) > 0)"
            ),
            {"provider": provider, "name": name},
        )

    for code, description in BILLING_CONFIG_DESCRIPTIONS.items():
        connection.execute(
            sa.text(
                "UPDATE billing_config "
                "SET description = :description, updated_at = CURRENT_TIMESTAMP(0) "
                "WHERE code = :code "
                "AND (description = '' OR position('?' in description) > 0)"
            ),
            {"code": code, "description": description},
        )


def downgrade() -> None:
    # 数据修正不可逆（原始乱码无信息价值），保留 no-op。
    pass
