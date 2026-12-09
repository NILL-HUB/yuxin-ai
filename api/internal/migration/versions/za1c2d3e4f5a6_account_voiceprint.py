"""账号声纹表（语音唤醒 · 云端存储跨设备）

每个账号一行声纹**特征向量**（Fernet 加密的 base64 float32 字节），
不含原始录音。桌面端录入时本机提取向量后上传，其他设备登录后拉取并缓存，
唤醒时的比对在本机完成（音频不出设备）。

- `model_name` + `dimension` 参与可比性校验：不同模型/维度的向量不可混比。
- `sample_count` 记录录入聚合段数，便于排障。

Revision ID: za1c2d3e4f5a6
Revises: za0b1c2d3e4f5
"""

from alembic import op

revision = "za1c2d3e4f5a6"
down_revision = "za0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS account_voiceprint (
            id UUID NOT NULL DEFAULT uuid_generate_v4(),
            account_id UUID NOT NULL,
            embedding_encrypted TEXT NOT NULL DEFAULT '',
            dimension INTEGER NOT NULL DEFAULT 0,
            model_name VARCHAR(128) NOT NULL DEFAULT '',
            sample_count INTEGER NOT NULL DEFAULT 1,
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP(0),
            CONSTRAINT pk_account_voiceprint_id PRIMARY KEY (id),
            CONSTRAINT uq_account_voiceprint_account_id UNIQUE (account_id),
            CONSTRAINT fk_account_voiceprint_account_id_account
                FOREIGN KEY (account_id) REFERENCES account (id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS account_voiceprint_account_id_idx "
        "ON account_voiceprint (account_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS account_voiceprint")
