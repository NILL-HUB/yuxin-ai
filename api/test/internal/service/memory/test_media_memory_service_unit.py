"""MediaMemoryService 的纯逻辑与落库契约（sqlite 不支持 JSONB，故用假 session）。"""

from __future__ import annotations

import contextlib
from uuid import uuid4

from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.service.memory.media_memory_service import (
    MediaMemoryService,
    _KIND_HINTS,
    _overlap_score,
)


class _FakeSession:
    def __init__(self) -> None:
        self.added: list = []
        self.commits = 0

    def add(self, row) -> None:
        self.added.append(row)

    def flush(self) -> None:  # noqa: D401 - 假实现
        return None

    def begin_nested(self):
        return contextlib.nullcontext()

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:  # noqa: D401 - 假实现
        return None


class _FakeDB:
    def __init__(self) -> None:
        self.session = _FakeSession()


def test_overlap_score_basic():
    assert _overlap_score("录音 时间", "那段录音里提到的会议时间") > 0
    assert _overlap_score("", "任意内容") == 0.0
    assert _overlap_score("完全不同的问题", "海边露营 帐篷") < 0.5


def test_kind_hints_cover_three_media_types():
    assert set(_KIND_HINTS) == {"video", "audio", "image"}


def test_save_assets_binds_owner_and_memory_id():
    db = _FakeDB()
    service = MediaMemoryService(db=db)
    owner = MemoryOwnerKey.for_user(uuid4())

    saved = service.save_assets(
        owner_key=owner,
        memory_id="projection-1",
        assets=[
            {
                "id": "asset-1",
                "kind": "audio",
                "url": "https://example.com/a.mp3",
                "duration": 12.5,
                "summary": "要点",
                "transcript": "全文",
                "timeline": [{"start": 0, "end": 5, "transcript": "全文"}],
            }
        ],
    )

    assert saved == ["asset-1"]
    row = db.session.added[0]
    assert row.memory_id == "projection-1"
    assert row.kind == "audio"
    assert row.duration_sec == 12.5
    assert str(row.owner_account_id) == str(owner.owner_account_id)
    assert db.session.commits == 1
