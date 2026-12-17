"""消息 context_ledger 合并写入单测（TurnContext ledger 持久化）。"""
from __future__ import annotations

from uuid import uuid4

from internal.core.context.orchestrator import ContextOrchestrator


class _Row:
    def __init__(self, ledger):
        self.context_ledger = ledger


class _Query:
    def __init__(self, row):
        self.row = row
        self.updated = None

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self.row

    def update(self, values, **_kwargs):
        self.updated = values
        self.row.context_ledger = values[next(iter(values))]
        return 1


class _Session:
    def __init__(self, row):
        self.query_obj = _Query(row)
        self.committed = 0

    def query(self, _model):
        return self.query_obj

    def commit(self):
        self.committed += 1


class _DB:
    def __init__(self, row):
        self.session = _Session(row)


def test_merge_message_ledger_section_keeps_existing_and_adds_turn_context():
    row = _Row({"recent": 12, "summary": 3})
    db = _DB(row)
    message_id = uuid4()

    ContextOrchestrator.merge_message_ledger_section(
        db, message_id, "turn_context", {"entry_kind": "assistant_agent", "sections": []}
    )

    assert db.session.committed == 1
    assert db.session.query_obj.updated is not None
    merged = row.context_ledger
    assert merged["recent"] == 12
    assert merged["summary"] == 3
    assert merged["turn_context"] == {
        "entry_kind": "assistant_agent",
        "sections": [],
    }


def test_merge_message_ledger_section_is_silent_on_db_failure():
    class _BrokenDB:
        class _Session:
            def query(self, *_args, **_kwargs):
                raise RuntimeError("db down")

        session = _Session()

    ContextOrchestrator.merge_message_ledger_section(
        _BrokenDB(), uuid4(), "turn_context", {"sections": []}
    )
    ContextOrchestrator.merge_message_ledger_section(
        None, uuid4(), "turn_context", {"sections": []}
    )
