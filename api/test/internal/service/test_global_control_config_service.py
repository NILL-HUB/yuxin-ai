"""GlobalControlConfigService 单测：单行 JSONB、section 白名单、类型/枚举校验。

覆盖接线：admin /admin/global-control-config（GET/PUT）→ 本服务 → global_control_config
表的读写；默认值与收编前各读取点行为保持一致。
"""
from internal.model.global_control_config import GlobalControlConfig
from internal.service.global_control_config_service import (
    DEFAULT_CONFIGS,
    GlobalControlConfigService,
    SUPPORTED_SECTIONS,
)


class _Row:
    def __init__(self, configs=None):
        self.id = 1
        self.configs = configs or {}


class _Query:
    def __init__(self, session):
        self._session = session

    def filter(self, *_args, **_kwargs):
        return self

    def one_or_none(self):
        return self._session.row


class _Session:
    def __init__(self, row=None):
        self.row = row
        self.committed = 0

    def query(self, _model):
        return _Query(self)

    def add(self, row):
        self.row = row

    def flush(self):
        pass

    def commit(self):
        self.committed += 1


def _service(row=None):
    return GlobalControlConfigService(session=_Session(row))


def test_get_config_returns_defaults_when_row_absent():
    svc = _service()
    assert svc.get_config("runtime_fallback") == {"enabled": True, "retry_attempts": 5}
    assert svc.get_config("media_fetch") == {"enabled": False, "max_bytes_fallback": 536870912}
    assert svc.get_config("agent_checkpoint") == {"enabled": False}
    assert svc.get_config("image_request_policy") == {"policy": "strict"}


def test_get_config_unknown_section_returns_empty():
    assert _service().get_config("not_a_section") == {}


def test_get_config_merges_stored_overrides_and_whitelists_fields():
    row = _Row({"media_fetch": {"enabled": True, "max_bytes_fallback": 100, "stray": 1}})
    cfg = _service(row).get_config("media_fetch")
    assert cfg == {"enabled": True, "max_bytes_fallback": 100}  # stray 不进入结果


def test_get_all_configs_covers_all_sections():
    svc = _service(_Row({"media_fetch": {"enabled": True}}))
    all_configs = svc.get_all_configs()
    assert set(all_configs) == set(SUPPORTED_SECTIONS)
    assert all_configs["media_fetch"]["enabled"] is True
    assert all_configs["runtime_fallback"]["enabled"] is True


def test_update_config_persists_merged_config():
    svc = _service()
    cfg = svc.update_config("media_fetch", {"enabled": True, "max_bytes_fallback": 200})
    assert cfg == {"enabled": True, "max_bytes_fallback": 200}
    assert svc.session.row.configs["media_fetch"] == cfg
    assert svc.session.committed >= 1
    # 再次读取反映持久化值
    assert svc.get_config("media_fetch")["enabled"] is True


def test_update_config_ignores_unknown_fields_but_keeps_valid():
    svc = _service()
    cfg = svc.update_config("runtime_fallback", {"enabled": False, "bogus": 1})
    assert cfg == {"enabled": False, "retry_attempts": 5}


def test_update_config_rejects_unknown_section():
    import pytest

    with pytest.raises(ValueError):
        _service().update_config("unknown_section", {"enabled": True})


def test_update_config_rejects_non_dict_patch():
    import pytest

    with pytest.raises(ValueError):
        _service().update_config("media_fetch", ["not", "a", "dict"])


def test_update_config_rejects_wrong_types():
    import pytest

    with pytest.raises(ValueError):
        _service().update_config("media_fetch", {"enabled": "yes"})
    with pytest.raises(ValueError):
        _service().update_config("runtime_fallback", {"retry_attempts": 2.5})


def test_update_config_rejects_non_positive_int():
    import pytest

    with pytest.raises(ValueError):
        _service().update_config("runtime_fallback", {"retry_attempts": 0})
    with pytest.raises(ValueError):
        _service().update_config("media_fetch", {"max_bytes_fallback": -1})


def test_update_config_rejects_invalid_policy():
    import pytest

    with pytest.raises(ValueError):
        _service().update_config("image_request_policy", {"policy": "aggressive"})


def test_update_config_accepts_valid_policy():
    svc = _service()
    assert svc.update_config("image_request_policy", {"policy": "auto_upgrade"}) == {
        "policy": "auto_upgrade"
    }


def test_ensure_default_config_idempotent():
    svc = _service()
    svc.ensure_default_config()
    svc.ensure_default_config()  # 第二次不再新增
    assert svc.session.row is not None
    assert svc.session.committed == 1


def test_get_config_returns_model_key_pool_defaults():
    svc = _service()
    assert svc.get_config("model_key_pool") == {"failure_threshold": 3, "cooldown_seconds": 300}


def test_model_key_pool_is_registered_as_supported_section():
    assert "model_key_pool" in SUPPORTED_SECTIONS
    assert "model_key_pool" in DEFAULT_CONFIGS


def test_update_model_key_pool_rejects_non_positive_threshold():
    import pytest

    with pytest.raises(ValueError, match="必须大于 0"):
        _service().update_config("model_key_pool", {"failure_threshold": 0})


def test_update_model_key_pool_ignores_unknown_key():
    cfg = _service().update_config("model_key_pool", {"unknown_key": 1})

    assert "unknown_key" not in cfg
    assert cfg["failure_threshold"] == 3


def test_routing_confidence_is_registered_as_supported_section():
    assert "routing_confidence" in SUPPORTED_SECTIONS
    assert "routing_confidence" in DEFAULT_CONFIGS


def test_get_config_returns_routing_confidence_defaults():
    assert _service().get_config("routing_confidence") == {
        "task_classification_min_confidence": 0.0,
        "intent_recognition_min_confidence": 0.0,
    }


def test_update_routing_confidence_accepts_float_in_unit_interval():
    cfg = _service().update_config(
        "routing_confidence", {"task_classification_min_confidence": 0.6}
    )
    # 未提供的字段保持默认值（0.0 = 不门控）
    assert cfg == {
        "task_classification_min_confidence": 0.6,
        "intent_recognition_min_confidence": 0.0,
    }


def test_update_routing_confidence_accepts_int_as_float():
    cfg = _service().update_config(
        "routing_confidence", {"intent_recognition_min_confidence": 1}
    )
    assert cfg["intent_recognition_min_confidence"] == 1.0


def test_update_routing_confidence_rejects_out_of_range():
    import pytest

    with pytest.raises(ValueError, match="必须在 0 到 1 之间"):
        _service().update_config(
            "routing_confidence", {"task_classification_min_confidence": 1.5}
        )
    with pytest.raises(ValueError, match="必须在 0 到 1 之间"):
        _service().update_config(
            "routing_confidence", {"intent_recognition_min_confidence": -0.1}
        )


def test_update_routing_confidence_rejects_non_numeric():
    import pytest

    with pytest.raises(ValueError, match="必须是数字"):
        _service().update_config(
            "routing_confidence", {"task_classification_min_confidence": "high"}
        )
    # bool 是 int 的子类，必须显式拒绝
    with pytest.raises(ValueError, match="必须是数字"):
        _service().update_config(
            "routing_confidence", {"task_classification_min_confidence": True}
        )


def test_approval_suspend_resume_section_registered_and_writable():
    """阶段 2b 的挂起-复活开关：必须可经 admin 全局控制配置读写（否则页面开不了）。"""
    assert "approval_suspend_resume" in SUPPORTED_SECTIONS
    assert DEFAULT_CONFIGS["approval_suspend_resume"] == {"enabled": False}

    svc = _service()
    assert svc.get_config("approval_suspend_resume") == {"enabled": False}
    cfg = svc.update_config("approval_suspend_resume", {"enabled": True})
    assert cfg == {"enabled": True}
    assert svc.get_config("approval_suspend_resume")["enabled"] is True


def test_approval_suspend_resume_rejects_non_bool():
    svc = _service()
    try:
        svc.update_config("approval_suspend_resume", {"enabled": "yes"})
    except ValueError as exc:
        assert "必须是布尔值" in str(exc)
    else:  # pragma: no cover - 断言分支
        raise AssertionError("非布尔值应被拒绝")


def test_runtime_limits_section_registered_with_defaults():
    """运行时限额与调度（2026-10-11 从 env 收编）：section 与默认值必须与迁移前一致。"""
    assert "runtime_limits" in SUPPORTED_SECTIONS
    assert DEFAULT_CONFIGS["runtime_limits"] == {
        "agent_listen_timeout_seconds": 86400,
        "agent_max_iterations": 60,
        "agent_max_iterations_limit": 500,
        # 硬上限默认关闭（0）；无进展提醒默认 15 分钟（2026-11-15 对齐 ZCode）
        "agent_hard_runtime_seconds": 0,
        "agent_stall_warning_seconds": 900,
        "auto_resume_lost_subtasks": False,
        "tool_confirmation_wait_seconds": 1200,
        "midturn_redirect_ttl_seconds": 600,
        "schedule_stale_run_hours": 8,
        "app_timezone": "Asia/Shanghai",
        # 设备侧长任务时限（2026-11-22 收编 admin；worker env 仅作绝对上限兜底）
        "device_background_max_timeout_seconds": 14400,
        "device_background_soft_budget_seconds": 1800,
        "device_defrag_max_timeout_seconds": 14400,
        "device_mover_timeout_seconds": 7200,
    }
    assert _service().get_config("runtime_limits")["app_timezone"] == "Asia/Shanghai"


def test_runtime_limits_reject_actual_iterations_above_admin_limit():
    import pytest

    svc = _service()
    with pytest.raises(ValueError, match="不能超过管理员可调上限"):
        svc.update_config(
            "runtime_limits",
            {"agent_max_iterations": 800, "agent_max_iterations_limit": 500},
        )

    cfg = svc.update_config(
        "runtime_limits",
        {"agent_max_iterations": 800, "agent_max_iterations_limit": 1000},
    )
    assert cfg["agent_max_iterations"] == 800
    assert cfg["agent_max_iterations_limit"] == 1000


def test_update_runtime_limits_accepts_valid_values():
    svc = _service()
    cfg = svc.update_config(
        "runtime_limits",
        {
            "agent_listen_timeout_seconds": 3600,
            "tool_confirmation_wait_seconds": 600,
            "midturn_redirect_ttl_seconds": 300,
            "schedule_stale_run_hours": 4,
            "app_timezone": "UTC",
        },
    )
    assert cfg["agent_listen_timeout_seconds"] == 3600
    assert cfg["app_timezone"] == "UTC"
    # 未提交的字段保持默认
    assert svc.get_config("runtime_limits")["midturn_redirect_ttl_seconds"] == 300


def test_update_runtime_limits_rejects_invalid_timezone():
    import pytest

    with pytest.raises(ValueError, match="调度时区无效"):
        _service().update_config("runtime_limits", {"app_timezone": "Not/AZone"})


def test_update_runtime_limits_rejects_non_positive_values():
    import pytest

    with pytest.raises(ValueError, match="必须大于 0"):
        _service().update_config("runtime_limits", {"schedule_stale_run_hours": 0})


def test_get_runtime_limit_reads_section_and_signals_missing(monkeypatch):
    """core 运行时读取入口：有值时返回整数，DB 异常时返回 None（由调用方回退 env）。"""

    class _Svc(GlobalControlConfigService):
        def __init__(self):  # noqa: D107 - 测试替身不接 session
            pass

        def get_config(self, section):
            if section == "runtime_limits":
                return {"agent_listen_timeout_seconds": 120}
            return {}

    GlobalControlConfigService._runtime_limit_cache.clear()
    monkeypatch.setattr(
        GlobalControlConfigService,
        "get_config",
        _Svc.get_config,
    )
    assert GlobalControlConfigService.get_runtime_limit("agent_listen_timeout_seconds") == 120
    assert GlobalControlConfigService.get_runtime_limit("not_a_key") is None
    GlobalControlConfigService._runtime_limit_cache.clear()


def test_get_runtime_limit_returns_none_when_db_unavailable(monkeypatch):
    GlobalControlConfigService._runtime_limit_cache.clear()

    def _boom(self, _section):
        raise RuntimeError("db down")

    monkeypatch.setattr(GlobalControlConfigService, "get_config", _boom)
    assert GlobalControlConfigService.get_runtime_limit("schedule_stale_run_hours") is None
    GlobalControlConfigService._runtime_limit_cache.clear()


def test_turn_context_section_registered_with_defaults():
    assert "turn_context" in SUPPORTED_SECTIONS
    defaults = DEFAULT_CONFIGS["turn_context"]
    cfg = _service().get_config("turn_context")
    assert cfg == defaults
    assert cfg["enabled"] is True
    assert cfg["work_items_enabled"] is True
    assert cfg["work_items_max_chars"] > 0
    assert cfg["total_max_chars"] >= cfg["work_items_max_chars"]


def test_update_turn_context_validates_types_and_positive_ints():
    import pytest

    svc = _service()
    cfg = svc.update_config(
        "turn_context",
        {"schedules_enabled": False, "schedules_max_chars": 180, "max_items": 2},
    )
    assert cfg["schedules_enabled"] is False
    assert cfg["schedules_max_chars"] == 180
    assert cfg["max_items"] == 2
    assert svc.session.row.configs["turn_context"]["schedules_max_chars"] == 180

    with pytest.raises(ValueError):
        svc.update_config("turn_context", {"work_items_enabled": "yes"})
    with pytest.raises(ValueError):
        svc.update_config("turn_context", {"work_items_max_chars": 0})
    with pytest.raises(ValueError):
        svc.update_config("turn_context", {"relevance_min_overlap": -1})
    with pytest.raises(ValueError):
        svc.update_config("turn_context", {"window_hours": 1.5})


def test_get_turn_context_returns_defaults_when_db_unavailable(monkeypatch):
    GlobalControlConfigService._turn_context_cache.clear()

    def _boom(self, _section):
        raise RuntimeError("db down")

    monkeypatch.setattr(GlobalControlConfigService, "get_config", _boom)
    assert GlobalControlConfigService.get_turn_context() == DEFAULT_CONFIGS["turn_context"]
    GlobalControlConfigService._turn_context_cache.clear()


def test_tool_catalog_defaults_enable_modelscope():
    cfg = _service().get_config("tool_catalog")
    assert cfg["modelscope_enabled"] is True
    assert cfg["mcp_registry_enabled"] is False
    assert cfg["smithery_enabled"] is False
    assert cfg["sync_page_limit"] == 10


def test_tool_catalog_update_accepts_modelscope_switch():
    svc = _service()
    cfg = svc.update_config(
        "tool_catalog",
        {"modelscope_enabled": False, "mcp_registry_enabled": True, "sync_page_limit": 5},
    )
    assert cfg["modelscope_enabled"] is False
    assert cfg["mcp_registry_enabled"] is True
    assert cfg["sync_page_limit"] == 5
    assert svc.session.row.configs["tool_catalog"] == cfg
