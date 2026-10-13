"""add client_type to account_session

按**客户端类型**隔离登录会话：同一账号在 web / desktop / mobile 各自的登录互不吊销
（此前任何一次登录都会 revoke 掉其它全部会话——网页登录会把桌面端顶下线，
桌面端表现为 `设备注册失败: http_401`，本机能力整条不可用）。

存量会话按 User-Agent 回填：含 Electron 的判为 desktop（桌面客户端 UI 由 Electron
承载），其余一律 web。回填只影响「谁会被下一次登录吊销」的判定，不影响 token 有效性。

Revision ID: b91ffaac5f5a
Revises: c9d0e1f2a3b5
Create Date: 2026-10-13
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "b91ffaac5f5a"
down_revision = "c9d0e1f2a3b5"
branch_labels = None
depends_on = None

_DEFAULT = "web"


def upgrade() -> None:
    op.add_column(
        "account_session",
        sa.Column(
            "client_type",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text(f"'{_DEFAULT}'::character varying"),
        ),
    )
    op.create_index(
        "account_session_account_client_idx",
        "account_session",
        ["account_id", "client_type"],
    )
    # 存量回填：桌面端 UI 跑在 Electron 里，UA 必含 Electron
    op.execute(
        "UPDATE account_session SET client_type = 'desktop' "
        "WHERE user_agent ILIKE '%electron%'"
    )


def downgrade() -> None:
    op.drop_index("account_session_account_client_idx", table_name="account_session")
    op.drop_column("account_session", "client_type")
