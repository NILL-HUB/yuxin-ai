"""用户模型影子预测任务的不变量（2026-11-14）。

当前策略是**只写影子、不投递**（见模块注释）：预测错了比不预测更糟，
所以先积累样本 + 保留证据链，准确率验证后再接投递链路。

三条不变量：
1. **绝不投递**：写入必须 `status='shadow'` 且 `delivery_level=0`；
2. **证据可审**：payload 必须带 `evidence`（真实记忆 id）与 `action_type`；
3. **幂等**：同账号同一天同 action_type 只写一条（source_id 唯一）。
"""

from __future__ import annotations

import pytest


class _FakeFeed:
    def __init__(self):
        self.calls: list[dict] = []

    def publish(self, **kwargs):
        self.calls.append(kwargs)
        return object()


def test_suggestions_are_shadow_only(monkeypatch):
    """写入必须是影子：status=shadow、delivery_level=0。"""
    from internal.service.memory.user_model_predictor import PredictedNeed
    from internal.task import proactive_user_model_tasks as mod

    fake_feed = _FakeFeed()

    class _FakePredictor:
        def predict(self, owner_key, *, limit=3):
            return [
                PredictedNeed(
                    action_type="remind",
                    label="明天体检要空腹",
                    confidence=0.82,
                    evidence=("m1",),
                )
            ]

    import internal.service.memory.user_model_predictor as pred_mod

    monkeypatch.setattr(pred_mod, "UserModelPredictor", _FakePredictor)
    import internal.service.proactive_feed_service as feed_mod

    monkeypatch.setattr(feed_mod, "ProactiveFeedService", lambda **kw: fake_feed)

    written = mod.generate_suggestions_for_account("00000000-0000-0000-0000-000000000001")

    assert written == 1
    call = fake_feed.calls[0]
    assert call["status"] == "shadow", "预测未验证前不得进入未读/投递态"
    assert call["delivery_level"] == 0, "不得投递（不打扰用户）"
    assert call["payload"]["evidence"] == ["m1"], "证据链必须保留（可审计）"
    assert call["payload"]["action_type"] == "remind"
    assert call["payload"]["shadow_only"] is True


def test_source_id_is_idempotent_per_day(monkeypatch):
    """同账号同一天同 action_type 的 source_id 必须一致（靠唯一约束去重）。"""
    from internal.service.memory.user_model_predictor import PredictedNeed
    from internal.task import proactive_user_model_tasks as mod

    fake_feed = _FakeFeed()

    class _FakePredictor:
        def predict(self, owner_key, *, limit=3):
            return [
                PredictedNeed(
                    action_type="check_status",
                    label="看看项目进度",
                    confidence=0.7,
                    evidence=("m2",),
                )
            ]

    import internal.service.memory.user_model_predictor as pred_mod

    monkeypatch.setattr(pred_mod, "UserModelPredictor", _FakePredictor)
    import internal.service.proactive_feed_service as feed_mod

    monkeypatch.setattr(feed_mod, "ProactiveFeedService", lambda **kw: fake_feed)

    acc = "00000000-0000-0000-0000-000000000002"
    mod.generate_suggestions_for_account(acc)
    mod.generate_suggestions_for_account(acc)

    ids = [c["source_id"] for c in fake_feed.calls]
    assert len(ids) == 2 and ids[0] == ids[1], "source_id 相同才能靠唯一约束幂等"


def test_no_prediction_writes_nothing(monkeypatch):
    """预测为空时不得写任何动态（避免空壳噪音）。"""
    from internal.task import proactive_user_model_tasks as mod

    fake_feed = _FakeFeed()

    class _EmptyPredictor:
        def predict(self, owner_key, *, limit=3):
            return []

    import internal.service.memory.user_model_predictor as pred_mod

    monkeypatch.setattr(pred_mod, "UserModelPredictor", _EmptyPredictor)
    import internal.service.proactive_feed_service as feed_mod

    monkeypatch.setattr(feed_mod, "ProactiveFeedService", lambda **kw: fake_feed)

    assert mod.generate_suggestions_for_account("00000000-0000-0000-0000-000000000003") == 0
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
