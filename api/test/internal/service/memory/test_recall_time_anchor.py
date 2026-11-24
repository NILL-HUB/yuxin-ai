"""召回文本的「记录于」时间锚点 + 写入链路的时间归一化（I-001）。

不变量：
1. ``MemoryRetriever._assemble_text`` 每条结果前缀「（记录于 YYYY-MM-DD）」，
   cold 命中的「（较早记忆）」保持原样；
2. Digest 显式画像条目带记录日期（模型才能换算「后天」这类相对词）；
3. 记忆写入（``MemoryWriteService._normalize_relative_times``）同时归一化
   content 与 metadata.query/answer（日记路径从 metadata.query 生成）。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

BUSINESS_TZ = ZoneInfo("Asia/Shanghai")


@pytest.fixture(autouse=True)
def _fixed_business_time(monkeypatch):
    fixed = datetime(2026, 11, 24, 15, 0, tzinfo=BUSINESS_TZ)
    monkeypatch.setattr(
        "internal.core.agent.business_time.business_now", lambda: fixed
    )


def _result(content: str, *, created_at: datetime, is_old: bool = False):
    from internal.model.memory_models import RetrievalResult

    return RetrievalResult(
        memory_id="m-1",
        content=content,
        score=0.9,
        timestamp=created_at,
        metadata={"is_old_memory": True} if is_old else {},
    )


class TestAssembleTextAnchor:
    def test_prefixes_recorded_date(self):
        from internal.service.memory.retriever import MemoryRetriever

        text = MemoryRetriever._assemble_text(
            [_result("帮我记一下：后天上午十点交周报", created_at=datetime(2026, 11, 21, 4, 0))],
            500,
        )

        # 04:00 UTC = 北京时间 12:00，日期仍为 11-21
        assert text == "（记录于 2026-11-21）帮我记一下：后天上午十点交周报"

    def test_old_memory_marker_kept(self):
        from internal.service.memory.retriever import MemoryRetriever

        text = MemoryRetriever._assemble_text(
            [_result("旧内容", created_at=datetime(2026, 1, 2, 4, 0), is_old=True)],
            500,
        )

        assert text.startswith("（较早记忆）（记录于 2026-01-02）")
        assert "旧内容" in text

    def test_invalid_timestamp_skips_anchor(self):
        from internal.service.memory.retriever import MemoryRetriever

        item = _result("内容", created_at=datetime(2026, 11, 1, 0, 0))
        item.timestamp = None  # type: ignore[assignment]

        text = MemoryRetriever._assemble_text([item], 500)

        assert text == "内容"


class TestDigestAnchor:
    def test_explicit_profile_includes_recorded_date(self):
        from internal.service.memory.digest_manager import DigestManager

        records = [
            {
                "category": "preference",
                "polarity": "positive",
                "summary": "喜欢冰美式",
                "content": "",
                "created_at": datetime(2026, 11, 21, 4, 0),
            }
        ]

        text = DigestManager._render_explicit_profile(records)

        assert "喜欢冰美式（记录于 2026-11-21）" in text

    def test_record_without_date_keeps_old_shape(self):
        from internal.service.memory.digest_manager import DigestManager

        records = [
            {"category": "preference", "polarity": "positive", "summary": "简洁新闻", "content": ""}
        ]

        text = DigestManager._render_explicit_profile(records)

        assert text == "- **偏好**：简洁新闻"


class TestWriteNormalization:
    def test_content_and_metadata_are_normalized(self):
        from internal.model.memory_models import MemoryEvent
        from internal.service.memory.memory_write_service import MemoryWriteService

        event = MemoryEvent(
            content="User: 帮我记一下：后天上午十点交周报\nAssistant: 好的",
            metadata={
                "query": "帮我记一下：后天上午十点交周报",
                "answer": "好的，提醒已记录",
            },
            user_id="u-1",
        )

        normalized = MemoryWriteService._normalize_relative_times(event)

        assert "2026-11-26（后天）10:00" in normalized.content
        assert "2026-11-26（后天）10:00" in normalized.metadata["query"]
        assert normalized.metadata["answer"] == "好的，提醒已记录"

    def test_plain_content_unchanged(self):
        from internal.model.memory_models import MemoryEvent
        from internal.service.memory.memory_write_service import MemoryWriteService

        event = MemoryEvent(content="我喜欢喝冰美式", metadata={"query": "我喜欢喝冰美式"}, user_id="u-1")

        normalized = MemoryWriteService._normalize_relative_times(event)

        assert normalized.content == "我喜欢喝冰美式"
        assert normalized.metadata["query"] == "我喜欢喝冰美式"
