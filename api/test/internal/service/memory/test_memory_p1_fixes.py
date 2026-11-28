"""2026-11-28 审计 P1 修复的守卫：聚合体可召回 / 机密候选脱敏。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from internal.service.memory.agent_memory_tool import _match_memory_rows
from internal.service.memory.policy_router import PREDEFINED_VIEWS


def test_knowledge_view_includes_semantic_rows():
    """聚合体写的是 memory_type='semantic'；视图不包含它 = 聚合后净减少记忆。"""
    assert "semantic" in PREDEFINED_VIEWS["knowledge"].pg_memory_types


def test_memory_remove_candidates_never_echo_secret_plaintext():
    rows = [
        SimpleNamespace(id="m-1", content="enc:v1:aaa"),
        SimpleNamespace(id="m-2", content="enc:v1:bbb"),
    ]
    with (
        patch(
            "internal.service.memory.confidential_content_service."
            "ConfidentialContentService.is_encrypted_content",
            return_value=True,
        ),
        patch(
            "internal.service.memory.confidential_content_service."
            "ConfidentialContentService.decode",
            return_value="我的邮箱密码是 hunter2",
        ),
    ):
        target_id, candidates = _match_memory_rows(rows, "密码")

    assert target_id == ""
    assert len(candidates) == 2
    for _id, preview in candidates:
        assert "hunter2" not in preview
        assert "机密" in preview


def test_projection_metadata_passes_message_id_for_idempotency():
    """幂等键依赖投影 metadata 透传 message_id（否则重投查不到已写行）。"""
    from internal.service.memory.ledger_writer import _MEDIA_METADATA_KEYS

    assert "message_id" in _MEDIA_METADATA_KEYS
