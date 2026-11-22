"""video_finish 出片守卫单测：同一会话第 2 次出片必须被拦截并引导草稿迭代。

实测背景（2026-11-22 会话 5aa4cd6d）：模型把 video_finish 当试剪手段，剪一条导出
一条看不满意再剪，9 次出片往知识库塞了 12 条近似成片，跑了 2 小时没交付。
"""

import json
from unittest.mock import MagicMock, patch

MODULE = "internal.core.tools.builtin_tools.providers.video_edit_tools.video_finish"
REFS = "internal.core.tools.builtin_tools.providers.video_edit_tools._refs"


class _FakeAccount:
    id = "11111111-1111-1111-1111-111111111111"
    name = "tester"


def _tool(conversation_id="22222222-2222-2222-2222-222222222222") -> object:
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_finish import (
        VideoFinishTool,
    )

    return VideoFinishTool(
        account_id="11111111-1111-1111-1111-111111111111",
        conversation_id=conversation_id,
    )


def test_first_finish_passes_guard(monkeypatch):
    """会话内第一次出片正常执行（守卫只在已有出片记录时拦截）。"""
    monkeypatch.setattr(
        f"{REFS}._load_account",
        lambda _aid: (_FakeAccount(), None),
    )
    db = MagicMock()
    db.session.execute.return_value.scalar.return_value = 0
    render = MagicMock(
        return_value={"ok": True, "document_id": "d-1", "name": "first"}
    )
    with patch("app.http.module.injector") as inj_mod, patch(
        "internal.service.video_edit_service.VideoEditService"
    ) as svc_cls:
        inj_mod.get.return_value = db
        svc_cls.return_value = MagicMock(render_finish_plan=render)
        result = json.loads(
            _tool()._run(
                knowledge_base_id="kb",
                plan={"clips": [], "output": {"name": "first"}},
            )
        )
    assert result["ok"] is True


def test_second_finish_is_blocked_and_guides_to_draft(monkeypatch):
    """同会话第 2 次出片被拦截：返回 blocked_by=finish_guard 并引导草稿迭代。"""
    monkeypatch.setattr(
        f"{REFS}._load_account",
        lambda _aid: (_FakeAccount(), None),
    )
    db = MagicMock()
    db.session.execute.return_value.scalar.return_value = 2
    render = MagicMock()
    with patch("app.http.module.injector") as inj_mod, patch(
        "internal.service.video_edit_service.VideoEditService"
    ) as svc_cls:
        inj_mod.get.return_value = db
        svc_cls.return_value = MagicMock(render_finish_plan=render)
        result = json.loads(
            _tool()._run(
                knowledge_base_id="kb",
                plan={"clips": [], "output": {"name": "third"}},
            )
        )
    assert result["ok"] is False
    assert result["blocked_by"] == "finish_guard"
    assert result["prior_finish_count"] == 2
    assert "video_edit_draft" in result["error"]
    render.assert_not_called()


def test_force_flag_bypasses_guard(monkeypatch):
    """确需另一条不同的成片时 force=true 直接放行。"""
    monkeypatch.setattr(
        f"{REFS}._load_account",
        lambda _aid: (_FakeAccount(), None),
    )
    db = MagicMock()
    db.session.execute.return_value.scalar.return_value = 5
    render = MagicMock(
        return_value={"ok": True, "document_id": "d-2", "name": "another"}
    )
    with patch("app.http.module.injector") as inj_mod, patch(
        "internal.service.video_edit_service.VideoEditService"
    ) as svc_cls:
        inj_mod.get.return_value = db
        svc_cls.return_value = MagicMock(render_finish_plan=render)
        result = json.loads(
            _tool()._run(
                knowledge_base_id="kb",
                plan={"clips": [], "output": {"name": "another"}},
                force=True,
            )
        )
    assert result["ok"] is True
    render.assert_called_once()
