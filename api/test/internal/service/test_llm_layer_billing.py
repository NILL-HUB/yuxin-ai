"""LLM 层统一记账单测（2026-12-14「记账上移到 LLM 层」）。

覆盖口径（用户确认）：
- 公共 AI 功能真实发生的 LLM 用量必须进账单，billable 的唯一判据是
  `resource_billing_service.feature_billable`（配置驱动，无第二份计费名单）；
- entry 级 / 已有显式记账的 feature 在 LLM 层跳过（防重复扣费）；
- 记账归属来自 `model_failover_context`；无账号/平台触发不扣用户，但仍写平台成本事件；
- `feature_billable` 带 60s 进程缓存，可显式清空。
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from internal.service import language_model_service as lms
from internal.service import resource_billing_service as rbs


# ---------------------------------------------------------------------------
# feature 标签
# ---------------------------------------------------------------------------

def test_mark_feature_key_sets_attribute():
    obj = SimpleNamespace()
    lms._mark_feature_key(obj, "conductor")
    assert obj._feature_key == "conductor"


def test_mark_feature_key_noop_when_empty():
    obj = SimpleNamespace()
    lms._mark_feature_key(obj, "")
    assert not hasattr(obj, "_feature_key")


def test_from_model_inherits_feature_key():
    """bind_tools / with_structured_output 产生的新代理必须继承记账归属。"""
    inner = FakeListChatModel(responses=["ok"])
    inner._feature_key = "conductor"
    proxy = lms.RuntimeFallbackLanguageModelProxy.from_model(
        inner,
        fallback_loader=lambda: inner,
        requested_model_config={},
        runtime_fallback_enabled=False,
    )
    assert proxy._feature_key == "conductor"


# ---------------------------------------------------------------------------
# LLM 层记账入口
# ---------------------------------------------------------------------------

class _ChargeRecorder:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, credit_service, account_id, feature_key, token_count, **kwargs):
        self.calls.append(
            {
                "account_id": account_id,
                "feature_key": feature_key,
                "token_count": token_count,
                **kwargs,
            }
        )
        return True


def _install_billing_stubs(monkeypatch, *, account_id=None) -> _ChargeRecorder:
    recorder = _ChargeRecorder()
    ctx = SimpleNamespace(account_id=account_id) if account_id is not None else None
    monkeypatch.setattr(
        "internal.service.model_failover_context.get_model_failover_context",
        lambda: ctx,
    )
    monkeypatch.setattr(
        "internal.core.agent.usage_utils.charge_for_feature",
        recorder,
    )
    monkeypatch.setattr("internal.service.credit_service.CreditService", lambda: object())
    return recorder


_USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def test_record_skips_when_no_feature_key(monkeypatch):
    recorder = _install_billing_stubs(monkeypatch, account_id=uuid4())
    lms._record_llm_feature_usage(SimpleNamespace(), _USAGE)
    assert recorder.calls == []


def test_record_skips_exempt_features(monkeypatch):
    """excluded 清单内 feature 已由其他入口结算，LLM 层不得重复记账。"""
    recorder = _install_billing_stubs(monkeypatch, account_id=uuid4())
    for feature_key in ("direct_answer", "conversation_summary", "tag_assignment"):
        assert feature_key in lms._LLM_LAYER_BILLING_EXCLUDED
        llm = SimpleNamespace(_feature_key=feature_key)
        lms._record_llm_feature_usage(llm, _USAGE)
    assert recorder.calls == []


def test_record_without_account_delegates_platform_accounting(monkeypatch):
    """无账号（系统内部/后台任务）也必须交给记账内核写平台成本事件，不能静默跳过。"""
    recorder = _install_billing_stubs(monkeypatch, account_id=None)
    llm = SimpleNamespace(_feature_key="conductor")
    lms._record_llm_feature_usage(llm, _USAGE)
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["account_id"] is None
    assert recorder.calls[0]["feature_key"] == "conductor"
    assert recorder.calls[0]["token_count"] == 15


def test_record_skips_zero_usage(monkeypatch):
    recorder = _install_billing_stubs(monkeypatch, account_id=uuid4())
    llm = SimpleNamespace(_feature_key="conductor")
    lms._record_llm_feature_usage(llm, {"prompt_tokens": 0, "completion_tokens": 0})
    assert recorder.calls == []


def test_record_charges_with_account_and_usage(monkeypatch):
    account_id = uuid4()
    recorder = _install_billing_stubs(monkeypatch, account_id=account_id)
    llm = SimpleNamespace(_feature_key="conductor", model_name="glm-5")
    lms._record_llm_feature_usage(llm, _USAGE)
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["account_id"] == account_id
    assert call["feature_key"] == "conductor"
    assert call["token_count"] == 15
    assert call["model_id"] == "glm-5"
    assert call["input_tokens"] == 10
    assert call["output_tokens"] == 5


# ---------------------------------------------------------------------------
# feature_billable 缓存（配置改即时生效 + 60s 进程缓存）
# ---------------------------------------------------------------------------

class _QueryStub:
    def __init__(self, row):
        self._row = row

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._row


class _SessionStub:
    def __init__(self, row):
        self._row = row

    def query(self, _model):
        return _QueryStub(self._row)


def test_feature_billable_reads_config_and_caches(monkeypatch):
    rbs.clear_feature_billable_cache()
    row = SimpleNamespace(billable=True)
    monkeypatch.setattr(rbs, "_session", lambda: _SessionStub(row))

    assert rbs.feature_billable("conductor") is True

    # 配置在 TTL 内改动：缓存仍返回旧值（避免热路径每轮打 DB）
    row.billable = False
    assert rbs.feature_billable("conductor") is True

    # 管理员改配置后显式清缓存（或等 TTL 到期）即生效
    rbs.clear_feature_billable_cache()
    assert rbs.feature_billable("conductor") is False


def test_feature_billable_missing_row_defaults_false(monkeypatch):
    rbs.clear_feature_billable_cache()
    monkeypatch.setattr(rbs, "_session", lambda: _SessionStub(None))
    assert rbs.feature_billable("not_configured_feature") is False


def test_feature_billable_read_failure_not_cached(monkeypatch):
    """读取失败按不计费处理，但不写入缓存，下次调用重试。"""
    rbs.clear_feature_billable_cache()

    class _Broken:
        def query(self, _model):
            raise RuntimeError("db down")

    monkeypatch.setattr(rbs, "_session", lambda: _Broken())
    assert rbs.feature_billable("conductor") is False

    row = SimpleNamespace(billable=True)
    monkeypatch.setattr(rbs, "_session", lambda: _SessionStub(row))
    assert rbs.feature_billable("conductor") is True


def test_record_reads_usage_from_aimessage(monkeypatch):
    """invoke 出口拿到的是 AIMessage：usage 在 response_metadata.token_usage。"""
    from langchain_core.messages import AIMessage

    account_id = uuid4()
    recorder = _install_billing_stubs(monkeypatch, account_id=account_id)
    message = AIMessage(
        content="ok",
        response_metadata={
            "token_usage": {
                "prompt_tokens": 7,
                "completion_tokens": 3,
                "total_tokens": 10,
            }
        },
    )
    llm = SimpleNamespace(_feature_key="conductor", model_name="glm-5")
    lms._record_llm_feature_usage(llm, message)
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["token_count"] == 10
    assert recorder.calls[0]["input_tokens"] == 7
    assert recorder.calls[0]["output_tokens"] == 3


def test_record_passes_message_id_from_context(monkeypatch):
    """记账归属补全：上下文有 message_id 时透传给扣费（会话累计消耗按消息聚合）。"""
    account_id = uuid4()
    message_id = uuid4()
    recorder = _ChargeRecorder()
    monkeypatch.setattr(
        "internal.service.model_failover_context.get_model_failover_context",
        lambda: SimpleNamespace(account_id=account_id, message_id=message_id),
    )
    monkeypatch.setattr("internal.core.agent.usage_utils.charge_for_feature", recorder)
    monkeypatch.setattr("internal.service.credit_service.CreditService", lambda: object())

    llm = SimpleNamespace(_feature_key="conductor", model_name="glm-5")
    lms._record_llm_feature_usage(llm, _USAGE)
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["message_id"] == str(message_id)


def test_charge_for_feature_attaches_message_id(monkeypatch):
    """扣费流水 source_id 与用量事件 task_id 都挂到当前消息。"""
    from internal.core.agent import usage_utils as uu

    recorded: dict = {}

    class _FakeCreditService:
        def __init__(self):
            self.session = SimpleNamespace(
                add=lambda ev: recorded.setdefault("event", ev), commit=lambda: None
            )

        def consume_for_feature(self, account_id, feature_key, token_count, **kwargs):
            recorded["consume"] = kwargs
            return {"amount": 1}

    monkeypatch.setattr(
        "internal.service.resource_billing_service.feature_billable", lambda _key: True
    )
    monkeypatch.setattr("internal.service.credit_service.CreditService", _FakeCreditService)

    message_id = uuid4()
    ok = uu.charge_for_feature(
        _FakeCreditService(),
        uuid4(),
        "conductor",
        12,
        model_id="glm-5",
        input_tokens=8,
        output_tokens=4,
        message_id=str(message_id),
    )
    assert ok is True
    assert recorded["consume"]["message_id"] == message_id
    assert str(recorded["event"].task_id) == str(message_id)
    assert recorded["event"].source_type == "conductor"
