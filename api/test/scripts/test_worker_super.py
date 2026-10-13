"""worker_super：单一 worker exe 的子命令分发测试。"""
import importlib
import os
import sys

import pytest

from scripts import worker_super


class _FakeWorker:
    """记录 worker main 收到 argv 的假 worker，用于断言注入结果。"""

    def __init__(self, main):
        self.main = main


class _FakeImportlib:
    def __init__(self, main):
        self._main = main

    def import_module(self, name):
        return _FakeWorker(self._main)


def _stub_worker(monkeypatch, main, argv=None):
    """替换 worker 模块解析与 sys.argv，返回假 entry。"""
    monkeypatch.setattr(worker_super, "_module_and_entry", lambda service: (None, "main"))
    monkeypatch.setattr(worker_super, "importlib", _FakeImportlib(main))
    original = ["yujianwo-worker.exe"] if argv is None else list(argv)
    monkeypatch.setattr(sys, "argv", original)
    return original


class TestDispatch:
    def test_parse_subcommand(self):
        args = worker_super.parse_args(["os", "--port", "8765"])
        assert args.service == "os"
        assert args.port == 8765

    def test_rejects_unknown_service(self):
        with pytest.raises(SystemExit):
            worker_super.parse_args(["unknown"])

    def test_imports_each_worker_module(self):
        # 各 worker 模块可被 import（PyInstaller 隐藏导入的验证依据）
        for mod in ("os_automation_worker", "browser_automation_worker",
                    "computer_control_worker", "wake_word_worker"):
            importlib.import_module(f"scripts.{mod}")


class TestArgvInjection:
    """按服务白名单把 --host/--port 注入 worker argv，绝不把 host/port 塞给 wake。"""

    def test_os_injects_host_and_port(self, monkeypatch):
        seen = {}

        def fake_main():
            seen["argv"] = list(sys.argv)
            return 0

        _stub_worker(monkeypatch, fake_main)
        assert worker_super.main(["os", "--host", "0.0.0.0", "--port", "8899"]) == 0
        assert seen["argv"] == ["yujianwo-worker.exe", "--host", "0.0.0.0", "--port", "8899"]

    def test_wake_never_receives_host_port(self, monkeypatch):
        seen = {}

        def fake_main():
            seen["argv"] = list(sys.argv)
            return 0

        _stub_worker(monkeypatch, fake_main)
        assert worker_super.main(["wake", "--host", "0.0.0.0", "--port", "8899"]) == 0
        assert seen["argv"] == ["yujianwo-worker.exe"]

    def test_default_injects_nothing(self, monkeypatch):
        seen = {}

        def fake_main():
            seen["argv"] = list(sys.argv)
            return 0

        _stub_worker(monkeypatch, fake_main)
        assert worker_super.main(["os"]) == 0
        assert seen["argv"] == ["yujianwo-worker.exe"]

    def test_restores_sys_argv_on_exit(self, monkeypatch):
        original = _stub_worker(
            monkeypatch,
            lambda: (_ for _ in ()).throw(SystemExit(2)),
            argv=["python", "worker_super.py"],
        )
        with pytest.raises(SystemExit) as excinfo:
            worker_super.main(["os", "--port", "8899"])
        assert excinfo.value.code == 2
        assert sys.argv == original


class TestExitCodeWrapping:
    def test_system_exit_code_2_reported_and_reraised(self, monkeypatch, capsys):
        _stub_worker(monkeypatch, lambda: (_ for _ in ()).throw(SystemExit(2)))
        with pytest.raises(SystemExit) as excinfo:
            worker_super.main(["os"])
        assert excinfo.value.code == 2
        assert "yujianwo-worker os 启动失败" in capsys.readouterr().err

    def test_system_exit_zero_passthrough_without_message(self, monkeypatch, capsys):
        _stub_worker(monkeypatch, lambda: (_ for _ in ()).throw(SystemExit(0)))
        with pytest.raises(SystemExit) as excinfo:
            worker_super.main(["wake"])
        assert excinfo.value.code == 0
        assert capsys.readouterr().err == ""


class TestHostWatchdog:
    """宿主存活看门狗：注入 YUJIANWO_HOST_PID 后，worker 应检测宿主并自杀。"""

    def test_parse_host_pid_from_env(self, monkeypatch):
        monkeypatch.setenv(worker_super.HOST_PID_ENV, "12345")
        assert worker_super._parse_host_pid() == 12345

    def test_parse_host_pid_absent(self, monkeypatch):
        monkeypatch.delenv(worker_super.HOST_PID_ENV, raising=False)
        assert worker_super._parse_host_pid() is None

    def test_parse_host_pid_invalid(self, monkeypatch):
        monkeypatch.setenv(worker_super.HOST_PID_ENV, "abc")
        assert worker_super._parse_host_pid() is None

    def test_pid_exists_for_current_process(self):
        assert worker_super._pid_exists(os.getpid())

    def test_pid_exists_for_unknown(self):
        # 找一个必然不存在的 PID
        unknown = 2**30
        while worker_super._pid_exists(unknown):
            unknown += 1
        assert not worker_super._pid_exists(unknown)

    def test_host_alive_returns_true_for_self(self):
        assert worker_super._host_alive(os.getpid()) is True

    def test_run_with_watchdog_returns_entry_result(self, monkeypatch):
        host_pid = os.getpid()
        monkeypatch.setattr(worker_super, "_start_host_watchdog", lambda *_: None)
        result = worker_super._run_with_host_watchdog(host_pid, lambda: 7, "os")
        assert result == 7

    def test_run_with_watchdog_reraise_system_exit(self, monkeypatch, capsys):
        host_pid = os.getpid()
        monkeypatch.setattr(worker_super, "_start_host_watchdog", lambda *_: None)

        def boom():
            raise SystemExit(3)

        with pytest.raises(SystemExit) as excinfo:
            worker_super._run_with_host_watchdog(host_pid, boom, "os")
        assert excinfo.value.code == 3
        assert "yujianwo-worker os 启动失败" in capsys.readouterr().err


def test_render_subcommand_is_accepted():
    """render 必须在 choices 白名单内，否则 argparse 直接拒绝。"""
    from scripts.worker_super import parse_args

    args = parse_args(["render", "--port", "8768"])
    assert args.service == "render"
    assert args.port == 8768


def test_render_subcommand_maps_to_render_worker_module():
    """render 必须映射到 scripts.render_worker，否则 KeyError。"""
    from scripts.worker_super import _module_and_entry

    module_name, entry_name = _module_and_entry("render")
    assert module_name == "scripts.render_worker"
    assert entry_name == "main"


def test_render_worker_module_is_importable():
    import importlib

    module = importlib.import_module("scripts.render_worker")
    assert hasattr(module, "main")


def test_render_supports_host_port_injection():
    """render worker 的 main 声明了 --host/--port，须在白名单内。"""
    from scripts.worker_super import _SERVICE_SUPPORTS_HOST_PORT

    assert "render" in _SERVICE_SUPPORTS_HOST_PORT


# ── 宿主看门狗：防 PID 复用（2026-10-13 实测孤儿 worker） ────────────────────
#
# 背景：宿主 Electron 被杀后，Windows 可能立刻把它的 PID 分配给新进程，看门狗只认
# PID 就会一直判「宿主还活着」→ worker 永不自退、残留占住 8765-8769 端口，后续
# 实例被迫漂移端口。加固：PID 存活之外再校验**宿主镜像路径**。


def test_pid_exists_with_wrong_expected_image_is_false():
    """当前进程存活，但给出的期望镜像路径不符 → 必须判为「宿主已死」。"""
    assert worker_super._pid_exists(os.getpid()) is True
    assert (
        worker_super._pid_exists(
            os.getpid(), expected_image=r"C:\definitely\not\this\exe.exe"
        )
        is False
    )


def test_pid_exists_with_matching_expected_image_is_true():
    """期望镜像路径与真实一致（Windows 取镜像路径、POSIX 取 /proc/<pid>/exe）→ 存活。"""
    import sys as _sys

    real = _sys.executable or ""
    if not real:
        pytest.skip("当前解释器路径不可得")
    assert worker_super._pid_exists(os.getpid(), expected_image=real) is True


def test_host_alive_uses_host_exe_env(monkeypatch):
    """_host_alive 读取 YUJIANWO_HOST_EXE 并交给镜像校验（不符即视为宿主已死）。"""
    monkeypatch.setenv(worker_super.HOST_EXE_ENV, r"C:\stale\electron.exe")
    assert worker_super._host_alive(os.getpid()) is False

    monkeypatch.delenv(worker_super.HOST_EXE_ENV, raising=False)
    assert worker_super._host_alive(os.getpid()) is True
