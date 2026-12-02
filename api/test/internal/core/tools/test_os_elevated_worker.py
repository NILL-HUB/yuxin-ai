"""worker 侧提权单次模式（`--elevated-once`）与 `/elevate` 端点校验（2026-12-03）。

## 为什么必须单独测

提权子进程是**管理员身份**跑任意 purpose 的执行体。这里任何一处校验漏掉，
就等于给了 Agent 一个无审计的 root shell。本文件锁四条线：

1. 未在白名单的 purpose 一律拒绝（含 `/elevate` 自身，防提权放大器）；
2. 缺载荷 / 载荷非法 → 立即失败，不尝试执行任何操作；
3. 单次模式**不分派**未支持的端点（`/exec_background` 这类不在表里）；
4. 结果写父进程指定的文件；缺路径时退回 stdout，便于人工排障。

全部用替身接管 IO，不真的提权、不真的弹 UAC。
"""
import base64
import json
import sys
from pathlib import Path

import pytest

WORKER_PATH = Path(__file__).resolve().parents[4] / "scripts/os_automation_worker.py"
sys.path.insert(0, str(WORKER_PATH.parent))
sys.path.insert(0, str(WORKER_PATH.parent.parent))

worker = __import__("importlib").import_module("scripts.os_automation_worker")


def _envelope(purpose: str, payload: dict) -> str:
    return base64.b64encode(
        json.dumps({"purpose": purpose, "payload": payload}, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")


class TestElevateOnceGuards:
    def test_missing_payload_fails(self, monkeypatch):
        monkeypatch.delenv(worker.ELEVATED_PAYLOAD_ENV, raising=False)
        assert worker._run_elevated_once() == 2

    def test_invalid_payload_fails(self, monkeypatch):
        monkeypatch.setenv(worker.ELEVATED_PAYLOAD_ENV, "not-base64!!!")
        assert worker._run_elevated_once() == 2

    def test_non_whitelisted_purpose_fails(self, monkeypatch):
        """★ 关键断言：管理员子进程只能执行白名单端点。"""
        monkeypatch.setenv(worker.ELEVATED_PAYLOAD_ENV, _envelope("/elevate", {}))
        assert worker._run_elevated_once() == 2

    def test_purpose_must_be_in_whitelist_set(self):
        assert "/elevate" not in worker.ELEVATABLE_PURPOSES
        assert "/exec_background" not in worker.ELEVATABLE_PURPOSES
        # 用户明确要求「命令行操作也能按需提权」→ /exec 必须在
        assert "/exec" in worker.ELEVATABLE_PURPOSES


class TestElevateOnceExecution:
    def test_result_written_to_file(self, monkeypatch, tmp_path):
        result_file = tmp_path / "out.json"
        monkeypatch.setenv(worker.ELEVATED_PAYLOAD_ENV, _envelope("/defrag", {"op": "analyze"}))
        monkeypatch.setenv(worker.ELEVATED_RESULT_ENV, str(result_file))
        called = {}

        def _fake(purpose, payload):
            called.update({"purpose": purpose, "payload": payload})
            return {"ok": True, "op": "analyze", "fragmentation_percent": 7}

        monkeypatch.setattr(worker, "_execute_one_purpose", _fake)

        rc = worker._run_elevated_once()
        assert rc == 0
        assert called == {"purpose": "/defrag", "payload": {"op": "analyze"}}
        body = json.loads(result_file.read_text(encoding="utf-8"))
        assert body["fragmentation_percent"] == 7

    def test_failure_returns_nonzero(self, monkeypatch, tmp_path):
        result_file = tmp_path / "out.json"
        monkeypatch.setenv(worker.ELEVATED_PAYLOAD_ENV, _envelope("/cleanup", {"op": "clean"}))
        monkeypatch.setenv(worker.ELEVATED_RESULT_ENV, str(result_file))
        monkeypatch.setattr(
            worker, "_execute_one_purpose", lambda p, pl: {"ok": False, "error": "拒绝访问"}
        )
        rc = worker._run_elevated_once()
        assert rc == 1
        assert "拒绝访问" in result_file.read_text(encoding="utf-8")

    def test_exception_is_captured_not_raised(self, monkeypatch, tmp_path):
        """子进程抛异常也要落结果，否则父进程只能等到超时。"""
        result_file = tmp_path / "out.json"
        monkeypatch.setenv(worker.ELEVATED_PAYLOAD_ENV, _envelope("/defrag", {}))
        monkeypatch.setenv(worker.ELEVATED_RESULT_ENV, str(result_file))

        def _boom(purpose, payload):
            raise RuntimeError("defrag.exe 崩溃")

        monkeypatch.setattr(worker, "_execute_one_purpose", _boom)
        assert worker._run_elevated_once() == 1
        assert "崩溃" in result_file.read_text(encoding="utf-8")


class TestDispatchTable:
    """单次模式的分派表必须与上游端点一一对应，且不含提权自身。"""

    def test_supported_endpoints(self):
        for purpose in ("/file", "/recycle", "/snapshot", "/exec",
                        "/system", "/cleanup", "/mover", "/defrag"):
            result = worker._execute_one_purpose(purpose, {})
            assert isinstance(result, dict), f"{purpose} 未返回 dict"

    def test_unknown_endpoint_rejected(self):
        result = worker._execute_one_purpose("/elevate", {})
        assert result["ok"] is False
        assert "不支持" in result["error"]


class TestElevationCapability:
    def test_windows_supported(self, monkeypatch):
        monkeypatch.setattr(worker.os, "name", "nt")
        ok, reason = worker._elevation_supported()
        assert ok is True and reason == ""

    def test_posix_honestly_unsupported(self, monkeypatch):
        """Linux/macOS：sudo 需要 tty → 明确不支持，不假装成功。"""
        monkeypatch.setattr(worker.os, "name", "posix")
        ok, reason = worker._elevation_supported()
        assert ok is False
        assert "仅支持 Windows" in reason


class TestRunElevatedChildValidation:
    def test_rejects_out_of_whitelist_before_uac(self, monkeypatch):
        """白名单校验必须在拉起 UAC **之前**——否则用户会白点一次授权框。"""
        monkeypatch.setattr(worker, "_elevation_supported", lambda: (True, ""))
        result = worker._run_elevated_child(purpose="/elevate", payload={})
        assert result["ok"] is False
        assert result["status"] == "rejected"

    def test_unsupported_platform_short_circuits(self, monkeypatch):
        monkeypatch.setattr(worker, "_elevation_supported", lambda: (False, "不支持"))
        result = worker._run_elevated_child(purpose="/defrag", payload={})
        assert result["status"] == "unsupported"
        assert result["error"] == "不支持"


class TestDriveNormalization:
    """盘符容错（2026-12-03 真机实测发现）：模型常传 `C` 而不是 `C:`。

    旧实现只接受严格 `C:` 并回一句「drive 形如 C:」——模型无法自行纠正，
    用户看到的是「这个功能一直失败」。这里锁住宽松归一。
    """

    @pytest.mark.parametrize(
        "raw", ["C", "c:", "C:" + chr(92), "C:/", "D", "d:"]
    )
    def test_lenient_normalization(self, raw):
        from scripts.os_disk_defrag import _validate_drive

        result = _validate_drive(raw)
        assert result["ok"] is True, f"{raw!r} 应被归一而非报错"
        assert result["drive"].endswith(":")
        assert len(result["drive"]) == 2

    def test_path_is_rejected_with_actionable_hint(self):
        """传路径而不是盘符时要给可读提示（告诉该怎么改），不是 `drive 形如 C:`。"""
        from scripts.os_disk_defrag import _validate_drive

        result = _validate_drive("C:" + chr(92) + "Windows")
        assert result["ok"] is False
        assert "无法识别盘符" in result["error"]
        assert "不要传路径" in result["error"]

    def test_empty_defaults_to_system_drive(self):
        from scripts.os_disk_defrag import _validate_drive

        result = _validate_drive("")
        assert result["ok"] is True
        assert result["drive"].endswith(":")
