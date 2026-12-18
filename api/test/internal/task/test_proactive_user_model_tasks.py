"""用户模型预测任务不变量（2026-12-19 成熟化接线）。

新契约：
- 高置信（≥0.7）预测走 ``ProactiveEventService.ingest`` 统一决策链
  （受用户主动性档位 / 预算 / 静默 / 反馈抑制约束）；
- 低置信（0.6–0.7）预测只写 shadow 审计样本；
- 证据链必须保留在 payload；同账号同日同 action_type 的 source_id 幂等。
"""

from __future__ import annotations


class _FakeFeed:
    def __init__(self):
        self.calls: list[dict] = []

    def publish(self, **kwargs):
        self.calls.append(kwargs)
        return object()


def _pred(action="remind", confidence=0.82, evidence=("m1",)):
    from internal.service.memory.user_model_predictor import PredictedNeed

    return PredictedNeed(
        action_type=action,
        label="明天体检要空腹",
        confidence=confidence,
        evidence=tuple(evidence),
        reason="根据明天的日程",
    )


def test_high_confidence_prediction_routes_through_event_ingest(monkeypatch):
    from internal.task import proactive_user_model_tasks as mod
    import internal.service.memory.user_model_predictor as pred_mod
    import internal.service.proactive_feed_service as feed_mod

    calls = []

    class _FakePredictor:
        def predict(self, owner_key, *, limit=3):
            return [_pred()]

    def _fake_ingest(db, *, account_id, pred, source_id, reason):
        calls.append({
            "account_id": account_id, "pred": pred,
            "source_id": source_id, "reason": reason,
        })
        return True

    fake_feed = _FakeFeed()
    monkeypatch.setattr(pred_mod, "UserModelPredictor", _FakePredictor)
    monkeypatch.setattr(feed_mod, "ProactiveFeedService", lambda **kw: fake_feed)
    monkeypatch.setattr(mod, "_deliver_via_ingest", _fake_ingest)

    written = mod.generate_suggestions_for_account("00000000-0000-0000-0000-000000000001")

    assert written == 1
    assert len(calls) == 1 and calls[0]["pred"].action_type == "remind"
    assert fake_feed.calls == [], "高置信不应绕过决策链直接写影子"


def test_low_confidence_prediction_stays_shadow_and_keeps_evidence(monkeypatch):
    from internal.task import proactive_user_model_tasks as mod
    import internal.service.memory.user_model_predictor as pred_mod
    import internal.service.proactive_feed_service as feed_mod

    class _FakePredictor:
        def predict(self, owner_key, *, limit=3):
            return [_pred(confidence=0.65)]

    fake_feed = _FakeFeed()
    monkeypatch.setattr(pred_mod, "UserModelPredictor", _FakePredictor)
    monkeypatch.setattr(feed_mod, "ProactiveFeedService", lambda **kw: fake_feed)
    monkeypatch.setattr(
        mod,
        "_deliver_via_ingest",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("低置信不得投递")),
    )

    written = mod.generate_suggestions_for_account("00000000-0000-0000-0000-000000000002")

    assert written == 1
    call = fake_feed.calls[0]
    assert call["status"] == "shadow" and call["delivery_level"] == 0
    assert call["payload"]["evidence"] == ["m1"]
    assert call["payload"]["action_type"] == "remind"
    assert call["payload"]["shadow_only"] is True
    assert call["reason"]


def test_source_id_is_idempotent_per_day(monkeypatch):
    from internal.task import proactive_user_model_tasks as mod
    import internal.service.memory.user_model_predictor as pred_mod
    import internal.service.proactive_feed_service as feed_mod

    ids = []

    class _FakePredictor:
        def predict(self, owner_key, *, limit=3):
            return [_pred(action="check_status", confidence=0.75)]

    def _fake_ingest(db, *, account_id, pred, source_id, reason):
        ids.append(source_id)
        return True

    monkeypatch.setattr(pred_mod, "UserModelPredictor", _FakePredictor)
    monkeypatch.setattr(feed_mod, "ProactiveFeedService", lambda **kw: _FakeFeed())
    monkeypatch.setattr(mod, "_deliver_via_ingest", _fake_ingest)

    acc = "00000000-0000-0000-0000-000000000003"
    mod.generate_suggestions_for_account(acc)
    mod.generate_suggestions_for_account(acc)

    assert len(ids) == 2 and ids[0] == ids[1]
    assert ids[0].startswith(f"user_model:{acc}:")


def test_no_prediction_writes_nothing(monkeypatch):
    from internal.task import proactive_user_model_tasks as mod
    import internal.service.memory.user_model_predictor as pred_mod
    import internal.service.proactive_feed_service as feed_mod

    fake_feed = _FakeFeed()

    class _EmptyPredictor:
        def predict(self, owner_key, *, limit=3):
            return []

    monkeypatch.setattr(pred_mod, "UserModelPredictor", _EmptyPredictor)
    monkeypatch.setattr(feed_mod, "ProactiveFeedService", lambda **kw: fake_feed)
    monkeypatch.setattr(
        mod, "_deliver_via_ingest",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("无预测不得投递")),
    )

    assert mod.generate_suggestions_for_account("00000000-0000-0000-0000-000000000004") == 0
    assert fake_feed.calls == []


def test_task_is_registered_and_scheduled():
    """接线审查：任务必须在 TASK_MODULES 与 beat_schedule 里都有。"""
    from app.http.celery_app import TASK_MODULES, celery_app

    assert "internal.task.proactive_user_model_tasks" in TASK_MODULES
    schedule = celery_app.conf.beat_schedule or {}
    assert "user-model-shadow-suggestions" in schedule
    assert (
        schedule["user-model-shadow-suggestions"]["task"]
        == "internal.task.proactive_user_model_tasks.generate_user_model_suggestions"
    )
