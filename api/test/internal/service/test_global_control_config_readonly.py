"""全局控制配置读取不得留下悬挂事务（修「13/36 连接 idle in transaction」）。

## 真实故障（2026-11-30 生产实测）

`pg_stat_activity` 显示 **13 个连接 `idle in transaction`**，最长 **70 分钟**，
全部卡在同一条 `SELECT global_control_config...` 上。连接池逐步耗尽，连锁后果：

1. **`ALTER TABLE` 拿不到排他锁 → 迁移挂住**（实际发生：迁移卡在
   "Running upgrade" 后不再前进，DB version 一直是旧 head）
2. **工具候选收集 30s 超时**（抢不到连接）
3. 超时异常被吞且不回滚 → 41 次事务中毒 → 整轮对话失败

## 根因（两层）

1. `_row()` 在配置行不存在时会 `add + flush` —— **读操作制造写事务**。
   调用方是纯读（`get_config`），没人 commit/rollback，连接就悬着。
2. 即使不 add，SQLAlchemy 的 autobegin 语义也会让 SELECT 开启事务，
   读路径必须显式收尾。

## 守卫

本文件锁住两点：
- 读路径（`get_config`）**不得**调用 `add`/`flush`；
- 读路径返回的内置默认值在行不存在时仍然完整。
"""
from unittest.mock import MagicMock

from internal.service.global_control_config_service import GlobalControlConfigService


def _service_with_session(session):
    service = GlobalControlConfigService.__new__(GlobalControlConfigService)
    service.session = session
    return service


def test_get_config_does_not_write_when_row_missing():
    """行不存在时读配置不得 add/flush（否则留下未提交写事务）。"""
    session = MagicMock()
    # query(...).filter(...).one_or_none() → None（行不存在）
    session.query.return_value.filter.return_value.one_or_none.return_value = None

    service = _service_with_session(session)
    cfg = service.get_config("context_budget")

    session.add.assert_not_called()
    session.flush.assert_not_called()
    # 仍然返回完整默认值（fail-open，不能因为行缺失就返回空）
    assert isinstance(cfg, dict)
    assert cfg, "行缺失时应回退内置默认值，不能返回空字典"


def test_get_config_returns_persisted_overrides():
    """行存在时覆盖默认值。"""
    row = MagicMock()
    row.configs = {"context_budget": {"checkpoint_ttl_minutes": 120}}
    session = MagicMock()
    session.query.return_value.filter.return_value.one_or_none.return_value = row

    service = _service_with_session(session)
    cfg = service.get_config("context_budget")

    assert cfg["checkpoint_ttl_minutes"] == 120
    session.add.assert_not_called()


def test_get_config_ignores_unknown_keys_in_row():
    """行里的未知键不得泄漏到返回值（白名单语义）。"""
    row = MagicMock()
    row.configs = {"context_budget": {"unknown_key": "x", "headroom_ratio": 9}}
    session = MagicMock()
    session.query.return_value.filter.return_value.one_or_none.return_value = row

    service = _service_with_session(session)
    cfg = service.get_config("context_budget")

    assert "unknown_key" not in cfg
    assert cfg["headroom_ratio"] == 9
