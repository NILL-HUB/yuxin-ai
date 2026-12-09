"""账号级浏览器登录态的服务（P0，2026-12-10）。

## 职责

唯一入口，供 `browser_action` 工具读写「加密的 Playwright storage_state」：

```
load(account_id)   → storage_state dict | None    （给 worker 注入）
save(account_id, state)                          （用户点「保存登录」时）
clear(account_id)                                （退出登录/清空）
status(account_id) → {has_profile, last_login_at, state_bytes}
```

## 安全约定

- 落库为 **Fernet 密文**（复用 `tool_credential_encryptor`，与工具凭证同一体系）。
- `account_id` 唯一：一个账号一份，绝不跨账号共享（查询恒按 account_id 等值）。
- **不写日志明文**：任何异常日志只记 account_id 与字节数。
- 明文只在调用方内存中出现，用完即弃（不缓存到进程级单例）。

## 为什么不在 worker 侧存

worker 是无状态 HTTP 服务，可能多副本；profile 若存 worker 本地，
换副本/重启即丢，且无法按账号隔离。存主项目 DB 是唯一可靠位置。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

#: 单个 profile 的明文上限（字节）。Playwright storage_state 典型 20–200 KB；
#: 超过 2 MB 说明 cookie 异常堆积（可能是抓取了大量站点），拒绝保存并提示清理。
MAX_STATE_BYTES = 2 * 1024 * 1024


class BrowserProfileService:
    """账号级浏览器登录态的读写（加密存储）。"""

    def __init__(self, session=None):
        self._session = session

    @property
    def session(self):
        if self._session is None:
            from internal.extension.database_extension import db

            self._session = db.session
        return self._session

    # ------------------------------------------------------------------
    def load(self, account_id) -> dict | None:
        """读取并解密 storage_state；无记录/解密失败返回 None。

        解密失败（换了 Fernet 密钥、数据损坏）**不抛异常**——浏览器操作
        不该因为一份坏 profile 而整体失败，按「未登录」处理让用户重新登录。
        """
        account_text = str(account_id or "").strip()
        if not account_text:
            return None
        row = self._get_row(account_text)
        if row is None or not row.encrypted_state:
            return None
        try:
            from internal.service.tool_credential_encryptor import decrypt_value

            plain = decrypt_value(row.encrypted_state)
            state = json.loads(plain)
            if not isinstance(state, dict):
                logger.warning(
                    "浏览器登录态格式异常（非 dict），按未登录处理 account=%s",
                    account_text[:8],
                )
                return None
            return state
        except Exception:
            logger.warning(
                "浏览器登录态解密失败，按未登录处理 account=%s", account_text[:8],
                exc_info=True,
            )
            return None

    def save(self, account_id, state: dict) -> bool:
        """加密保存 storage_state。返回是否写入成功（失败不抛异常）。

        Args:
            state: Playwright `context.storage_state()` 的返回值
                （`{cookies: [...], origins: [...]}`）。
        """
        account_text = str(account_id or "").strip()
        if not account_text or not isinstance(state, dict):
            return False
        payload = json.dumps(state, ensure_ascii=False)
        size = len(payload.encode("utf-8"))
        if size > MAX_STATE_BYTES:
            logger.warning(
                "浏览器登录态过大，拒绝保存 account=%s bytes=%d limit=%d",
                account_text[:8], size, MAX_STATE_BYTES,
            )
            return False
        try:
            from internal.service.tool_credential_encryptor import encrypt_value

            encrypted = encrypt_value(payload)
        except Exception:
            logger.warning(
                "浏览器登录态加密失败 account=%s", account_text[:8], exc_info=True
            )
            return False

        now = datetime.now(UTC).replace(tzinfo=None)
        try:
            row = self._get_row(account_text)
            if row is None:
                from internal.model.browser_profile import BrowserProfile

                self.session.add(
                    BrowserProfile(
                        account_id=self._as_uuid(account_text),
                        encrypted_state=encrypted,
                        state_bytes=size,
                        last_login_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                )
            else:
                row.encrypted_state = encrypted
                row.state_bytes = size
                row.last_login_at = now
                row.updated_at = now
            self.session.commit()
            logger.info(
                "浏览器登录态已保存 account=%s bytes=%d", account_text[:8], size
            )
            return True
        except Exception:
            self.session.rollback()
            logger.warning(
                "浏览器登录态保存失败 account=%s", account_text[:8], exc_info=True
            )
            return False

    def clear(self, account_id) -> bool:
        """删除该账号的登录态（退出登录 / 用户主动清除）。"""
        account_text = str(account_id or "").strip()
        if not account_text:
            return False
        try:
            row = self._get_row(account_text)
            if row is not None:
                self.session.delete(row)
                self.session.commit()
            return True
        except Exception:
            self.session.rollback()
            logger.warning(
                "浏览器登录态清除失败 account=%s", account_text[:8], exc_info=True
            )
            return False

    def status(self, account_id) -> dict:
        """查询登录态概况（给前端/工具展示，**不含** cookie 内容）。"""
        account_text = str(account_id or "").strip()
        if not account_text:
            return {"has_profile": False, "last_login_at": None, "state_bytes": 0}
        row = self._get_row(account_text)
        if row is None:
            return {"has_profile": False, "last_login_at": None, "state_bytes": 0}
        return {
            "has_profile": bool(row.encrypted_state),
            "last_login_at": (
                row.last_login_at.isoformat() if row.last_login_at else None
            ),
            "state_bytes": int(row.state_bytes or 0),
        }

    # ------------------------------------------------------------------
    def _get_row(self, account_text: str):
        from internal.model.browser_profile import BrowserProfile

        try:
            return (
                self.session.query(BrowserProfile)
                .filter(BrowserProfile.account_id == self._as_uuid(account_text))
                .one_or_none()
            )
        except Exception:
            # 非法 UUID（脏参数）不该炸，按无记录处理
            logger.warning("浏览器登录态查询参数非法 account=%s", account_text[:16])
            return None

    @staticmethod
    def _as_uuid(account_text: str) -> UUID:
        return UUID(str(account_text))
