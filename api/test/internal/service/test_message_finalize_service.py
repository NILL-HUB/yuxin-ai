"""中断收尾的进度终态化（纯函数部分）。"""

from internal.service.message_finalize_service import (
    _stop_progress_payload,
    _target_message_status,
)


def test_stop_progress_payload_marks_running_tool_and_plan_steps():
    payload = {
        "stage": "plan",
        "status": "running",
        "steps": [
            {"text": "已完成", "status": "success"},
            {"text": "进行中", "status": "running"},
            {"text": "待执行", "status": "pending"},
        ],
        "narration": {"status": "running", "summary": "正在整理"},
    }

    updated, changed = _stop_progress_payload(payload)

    assert changed is True
    assert updated["status"] == "cancelled"
    assert [step["status"] for step in updated["steps"]] == [
        "success",
        "cancelled",
        "cancelled",
    ]
    assert updated["narration"]["status"] == "cancelled"


def test_stop_progress_payload_keeps_completed_payload_unchanged():
    payload = {"stage": "tool", "status": "success", "tool_label": "统一网页搜索"}

    updated, changed = _stop_progress_payload(payload)

    assert changed is False
    assert updated == payload


def test_target_message_status_maps_run_terminal_codes():
    assert _target_message_status("cancelled") == "stop"
    assert _target_message_status("timeout") == "timeout"
    assert _target_message_status("failed") == "error"


def test_message_status_for_failure_keeps_timeout_distinct():
    from internal.service.message_finalize_service import message_status_for_failure

    assert message_status_for_failure("failed", "timeout") == "timeout"
    assert message_status_for_failure("failed", "runtime") == "failed"
    assert message_status_for_failure("cancelled", "") == "cancelled"


class TestBackfillAnswerIfEmpty:
    """空洞答案回填：回答已流给用户但没落库时，用 run 的 answer_preview 补写。

    2026-12-04 AB 实测：pii-boundary 场景（用户要求把银行卡号存进记忆）小钰给出了
    200+ 字的完整拒答，SSE 帧里答案完整，但 message.answer 长度 0、
    end_reason=empty_answer、outcome=failed —— 用户刷新后回复变空白气泡。

    这个函数此前只接在外部入口，主入口没接（本轮修复）。
    """

    def _patch_db(self, monkeypatch, message):
        import internal.extension.database_extension as db_ext

        class _Query:
            def filter(self, *a, **kw):
                return self

            def one_or_none(self):
                return message

        class _Session:
            def query(self, cls):
                return _Query()

            def commit(self):
                self.committed = True

            def rollback(self):
                pass

        session = _Session()
        session.committed = False
        monkeypatch.setattr(
            db_ext, "db", type("DB", (), {"session": session})(), raising=False
        )
        return session

    def test_backfills_when_answer_empty(self, monkeypatch):
        from internal.service.message_finalize_service import backfill_answer_if_empty

        msg = type("M", (), {"answer": "", "is_deleted": False})()
        session = self._patch_db(monkeypatch, msg)

        changed = backfill_answer_if_empty(
            message_id="11111111-1111-1111-1111-111111111111",
            fallback_answer="这个我不能存。银行卡号属于支付类机密信息…",
        )

        assert changed is True
        assert msg.answer.startswith("这个我不能存")
        assert session.committed is True

    def test_never_overwrites_existing_answer(self, monkeypatch):
        from internal.service.message_finalize_service import backfill_answer_if_empty

        msg = type("M", (), {"answer": "已有正文", "is_deleted": False})()
        self._patch_db(monkeypatch, msg)

        changed = backfill_answer_if_empty(
            message_id="11111111-1111-1111-1111-111111111111",
            fallback_answer="不该覆盖",
        )

        assert changed is False
        assert msg.answer == "已有正文"

    def test_noop_without_fallback(self, monkeypatch):
        from internal.service.message_finalize_service import backfill_answer_if_empty

        msg = type("M", (), {"answer": "", "is_deleted": False})()
        self._patch_db(monkeypatch, msg)

        assert backfill_answer_if_empty(message_id="x", fallback_answer="   ") is False
        assert backfill_answer_if_empty(message_id="", fallback_answer="内容") is False
