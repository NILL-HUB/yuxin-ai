"""host_background_job 单测：超时裁剪与状态归一的纯函数部分。"""

from internal.core.tools.builtin_tools.providers.host_background_job import (
    background_job_result,
    clamp_foreground_timeout,
    clamp_job_timeout,
    resolve_device_timeouts,
)


def test_clamp_foreground_timeout_defaults_and_caps():
    assert clamp_foreground_timeout(None) == 60
    assert clamp_foreground_timeout(0) == 60
    assert clamp_foreground_timeout("abc") == 60
    assert clamp_foreground_timeout(30) == 30
    # 前台请求上限 300s，传更大也要被钳住
    assert clamp_foreground_timeout(9999) == 300
    # 工具可再收窄（如视频拆解留 10s 收尾）
    assert clamp_foreground_timeout(9999, cap=290) == 290


def test_clamp_job_timeout_ceiling_leaves_grace():
    assert clamp_job_timeout(None) == 3600
    assert clamp_job_timeout(120) == 120
    # 硬天花板 4h 留 60s 收尾余量
    assert clamp_job_timeout(10**9) == 4 * 3600 - 60
    # 过小值抬到 60s 下限
    assert clamp_job_timeout(1) == 60


def test_background_job_result_prefers_worker_result():
    status = {
        "status": "success",
        "result": {"ok": True, "stdout": "done", "exit_code": 0},
        "output_preview": "preview",
    }
    assert background_job_result(status)["stdout"] == "done"


def test_background_job_result_falls_back_to_status_fields():
    status = {
        "status": "error",
        "exit_code": 4,
        "error": "boom",
        "output_preview": "partial",
    }
    result = background_job_result(status)
    assert result["ok"] is False
    assert result["exit_code"] == 4
    assert result["error"] == "boom"
    assert result["stdout"] == "partial"


def test_resolve_device_timeouts_prefers_admin_config(monkeypatch):
    """设备时限以 admin runtime_limits 为权威（env 只是 worker 侧兜底）。"""
    from internal.service import global_control_config_service as gcc

    class _Fake:
        def get_config(self, section):
            assert section == "runtime_limits"
            return {"device_mover_timeout_seconds": 10800}

    monkeypatch.setattr(gcc, "GlobalControlConfigService", lambda: _Fake())
    resolved = resolve_device_timeouts()
    assert resolved["device_mover_timeout_seconds"] == 10800
    # 未配置的键回退默认
    assert resolved["device_background_max_timeout_seconds"] == 4 * 3600


def test_resolve_device_timeouts_clamps_absurd_values(monkeypatch):
    """admin 配成天文数字也不能突破绝对上限（否则设备进程可能跑到天荒地老）。"""
    from internal.service import global_control_config_service as gcc

    class _Fake:
        def get_config(self, section):
            return {
                "device_background_max_timeout_seconds": 10**9,
                "device_defrag_max_timeout_seconds": 10**9,
                "device_mover_timeout_seconds": 10**9,
            }

    monkeypatch.setattr(gcc, "GlobalControlConfigService", lambda: _Fake())
    resolved = resolve_device_timeouts()
    assert resolved["device_background_max_timeout_seconds"] == 24 * 3600
    assert resolved["device_defrag_max_timeout_seconds"] == 12 * 3600
    assert resolved["device_mover_timeout_seconds"] == 4 * 3600


def test_clamp_job_timeout_honours_ceiling():
    assert clamp_job_timeout(10**9, ceiling=2 * 3600) == 2 * 3600 - 60
    assert clamp_job_timeout(600, ceiling=2 * 3600) == 600
