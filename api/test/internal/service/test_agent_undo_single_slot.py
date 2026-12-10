"""单槽撤销的并发唯一性（2026-12-10 真实缺陷回归）。

## 缺陷现场

Agent 同一批改了 2 个定时任务（两条 register 相隔 0.5ms），审批页出现
「已撤销一条、刷新又出现一条」：

```
T1: supersede（无）→ insert A(active)
T2: supersede（看不到 T1）→ insert B(active)
```

界面只显示最近的 B，点「撤销上一步」只撤 B，A 仍 active → 用户看到
「点了撤销但没生效」。

## 修法

DB 唯一索引 `agent_undo_entry_single_active_idx`（account_id + coalesce(conv)，
where status='active'）+ register 冲突后关闭竞争者并重试。本测试直接打
真实并发，不依赖读-改-写时序。
"""

from __future__ import annotations

import threading
import uuid

import pytest


def _load_service():
    from internal.extension.database_extension import db
    from internal.service.agent_undo_service import AgentUndoService

    return db, AgentUndoService


def _real_account_id():
    """用真实账号（undo 表对 account 有 FK），只清理本次写入的 undo 行。"""
    from internal.extension.database_extension import db
    from internal.model.account import Account

    row = db.session.query(Account.id).first()
    assert row is not None, "库内没有账号，无法测试撤销登记"
    return row[0]


def _purge(account_id, keyword: str) -> None:
    from internal.extension.database_extension import db
    from internal.model.agent_action import AgentUndoEntry

    db.session.query(AgentUndoEntry).filter(
        AgentUndoEntry.account_id == account_id,
        AgentUndoEntry.summary.ilike(f"%{keyword}%"),
    ).delete(synchronize_session=False)
    db.session.commit()


class TestSingleActiveUnderConcurrency:
    def test_concurrent_register_keeps_one_active(self):
        """两个线程同时登记：最终有且只有一条 active。"""
        db, AgentUndoService = _load_service()
        account_id = _real_account_id()
        import internal.service.agent_undo_service as undo_mod

        barrier = threading.Barrier(2)
        errors: list[str] = []

        def _register(label: str) -> None:
            try:
                barrier.wait(timeout=10)
                undo_mod.register_best_effort(
                    account_id,
                    action_type="schedule_task_update",
                    target_type="schedule_task",
                    target_id=str(uuid.uuid4()),
                    summary=f"并发修改 {label}",
                    before_snapshot={"name": label},
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{label}: {exc}")

        threads = [
            threading.Thread(target=_register, args=(label,)) for label in ("A", "B")
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        from internal.model.agent_action import AgentUndoEntry

        try:
            active = (
                db.session.query(AgentUndoEntry)
                .filter(
                    AgentUndoEntry.account_id == account_id,
                    AgentUndoEntry.status == "active",
                )
                .all()
            )
            assert len(active) == 1, (
                f"并发登记产生了 {len(active)} 条 active（单槽语义要求 1 条）"
            )
            # 撤销它之后槽位必须清空（否则用户会再次看到提醒）。
            # 这里 target_id 是假 UUID，handler 会返回「任务已不存在」，
            # 但**槽位清空**与回滚成功与否无关——用户看不到残留提醒才是本缺陷。
            service = AgentUndoService(db=db)
            service.undo(account_id)
            remaining = (
                db.session.query(AgentUndoEntry)
                .filter(
                    AgentUndoEntry.account_id == account_id,
                    AgentUndoEntry.status == "active",
                )
                .count()
            )
            assert remaining == 0, f"撤销后仍残留 {remaining} 条 active"
        finally:
            _purge(account_id, "并发修改")

    def test_duplicate_active_rejected_by_db(self):
        """直接插入第二条 active 必须被唯一索引拒绝（结构性保证）。"""
        from sqlalchemy.exc import IntegrityError

        db, _ = _load_service()
        from internal.model.agent_action import AgentUndoEntry

        account_id = _real_account_id()
        first = AgentUndoEntry(
            account_id=account_id,
            action_type="schedule_task_update",
            target_type="schedule_task",
            target_id=str(uuid.uuid4()),
            summary="并发修改 唯一索引第一条",
            before_snapshot={},
            compensation={},
            reversible=True,
            status="active",
        )
        db.session.add(first)
        db.session.commit()
        second = AgentUndoEntry(
            account_id=account_id,
            action_type="schedule_task_update",
            target_type="schedule_task",
            target_id=str(uuid.uuid4()),
            summary="并发修改 唯一索引第二条",
            before_snapshot={},
            compensation={},
            reversible=True,
            status="active",
        )
        try:
            db.session.add(second)
            with pytest.raises(IntegrityError):
                db.session.commit()
        finally:
            db.session.rollback()
            _purge(account_id, "并发修改 唯一索引")

    def test_undo_reports_which_action_was_reverted(self):
        """撤销响应必须带被撤销条目的摘要（UI 用它提示，避免用户误以为没生效）。"""
        db, AgentUndoService = _load_service()
        from internal.model.agent_action import AgentUndoEntry
        from internal.service.agent_undo_service import register_best_effort

        account_id = _real_account_id()
        try:
            register_best_effort(
                account_id,
                action_type="schedule_task_update",
                target_type="schedule_task",
                target_id=str(uuid.uuid4()),
                summary="并发修改 撤销响应摘要",
                before_snapshot={"name": "并发修改 撤销响应摘要"},
            )
            result = AgentUndoService(db=db).undo(account_id)
            assert "撤销响应摘要" in result["entry"]["summary"]
        finally:
            _purge(account_id, "并发修改")
