"""云端浏览器登录态（P0，2026-12-10）。

## 为什么需要

`browser_automation_worker` 每次 `new_context()` 都是**全新浏览器**（无
`user_data_dir` / `storage_state`），于是：

- 用户在小红书/视频号后台扫码登录一次 → 会话空闲 10 分钟被回收 → **登录态丢失**
- 下次再操作又要重新扫码
- Manus 自己也在系统提示词里承认这个短板：
  「Suggest users to **temporarily take control of the browser** for sensitive
  operations」——它搞不定登录，只能让用户每次接管

本表保存**加密后的 Playwright `storage_state`**（cookies + localStorage），
使登录一次可长期复用。

## 为什么存整份 storage_state 而不是逐站点 cookie

Playwright 的 `storage_state()` 是整个 browser context 的快照（所有域）。
一个账号可能有多个站点登录态（小红书 + 视频号 + 企业微信），存整份最简单、
也最符合「用户自己那台浏览器」的直觉。

## 安全

- 落库为 **Fernet 密文**（复用 `tool_credential_encryptor`，与工具凭证同一体系）
- 只在 worker 内存中短暂解出明文；不写日志、不进 Agent 上下文
- `account_id` 唯一：一个账号一份，绝不跨账号共享
"""

from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import UUID

from pkg.sqlalchemy import Base


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class BrowserProfile(Base):
    """账号级浏览器登录态（加密 storage_state）。"""

    __tablename__ = "browser_profile"

    id = Column(UUID, nullable=False, server_default=text("uuid_generate_v4()"), primary_key=True)
    account_id = Column(UUID, nullable=False)
    # Fernet 密文（JSON 字符串加密后的 token）
    encrypted_state = Column(Text, nullable=False, server_default=text("''::text"))
    # 明文 storage_state 的字节数（排障用：异常膨胀说明 cookie 堆积）
    state_bytes = Column(Integer, nullable=False, server_default=text("0"))
    # 上次保存登录态的时间（用户「保存登录」的时刻）
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP(0)")
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP(0)"),
        server_onupdate=text("CURRENT_TIMESTAMP(0)"),
        default=_utcnow_naive,
    )

    __table_args__ = (
        Index("browser_profile_account_unique_idx", "account_id", unique=True),
    )
