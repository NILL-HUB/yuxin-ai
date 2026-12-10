"""agent-host daemon 的契约与安全红线（P1-a，2026-12-10）。

daemon 跑在**独立工作机**上（不进主项目进程），是会员常驻工作区的唯一
创建/执行入口。它的失效模式与业务代码不同：一旦参数写漏，就是**整机被
打爆**或**用户能碰宿主**。所以这里既测纯函数，也用源码守卫钉住容器参数。

分三层：

1. 纯函数：id 校验（防路径穿越）、输出截断、CIDR 判断
2. 契约守卫（源码）：六接口、token 比较用常量时间、不 import 主项目 internal
3. 安全/可用性红线（源码）：cap-drop ALL、只读根、pids/memory 限额、
   无 docker.sock、安装前缀落 /work

真实 docker 端到端在 `TestDaemonWithDocker`，没有 docker 的环境自动跳过。
"""

from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest


_DAEMON_PATH = Path(__file__).resolve().parents[3] / "scripts" / "agent_host_daemon.py"


def _load_daemon():
    spec = importlib.util.spec_from_file_location("agent_host_daemon", _DAEMON_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def daemon():
    return _load_daemon()


@pytest.fixture(scope="module")
def source() -> str:
    return _DAEMON_PATH.read_text(encoding="utf-8")


class TestPureHelpers:
    def test_valid_id_accepts_uuid(self, daemon):
        value = str(uuid.uuid4())
        assert daemon._valid_id(value) == value

    @pytest.mark.parametrize(
        "bad",
        ["", "  ", "../etc", "a/b", "a b", "a_b", "-leading", "x" * 65, None],
    )
    def test_valid_id_rejects(self, daemon, bad):
        with pytest.raises(ValueError):
            daemon._valid_id(bad)

    def test_truncate_marks_and_limits(self, daemon):
        text, truncated = daemon._truncate(b"x" * 100, limit=10)
        assert truncated is True
        assert len(text) == 10
        assert daemon._truncate(b"short", limit=10) == ("short", False)

    def test_truncate_does_not_split_utf8(self, daemon):
        # 3 字节汉字被截在中间时应宽松解码，绝不能抛异常
        raw = "中文中文".encode("utf-8")
        text, truncated = daemon._truncate(raw, limit=4)
        assert truncated is True
        assert isinstance(text, str)

    def test_ip_in_cidr(self, daemon):
        assert daemon._ip_in_cidr("10.1.2.3", "10.0.0.0/8") is True
        assert daemon._ip_in_cidr("192.168.1.5", "10.0.0.0/8") is False
        assert daemon._ip_in_cidr("10.1.2.3", "10.1.2.3") is True
        assert daemon._ip_in_cidr("not-an-ip", "10.0.0.0/8") is False
        assert daemon._ip_in_cidr("10.1.2.3", "garbage") is False

    def test_container_name_is_deterministic_and_safe(self, daemon):
        ws = str(uuid.uuid4())
        name = daemon.ContainerRuntime.container_name(ws)
        assert name == daemon.ContainerRuntime.container_name(ws)
        assert name.startswith("aw-")
        assert len(name) <= 40
        assert all(c.isalnum() or c == "-" for c in name)


class TestContractSourceGuards:
    """六接口与鉴权必须存在，且 daemon 保持独立部署。"""

    def test_six_endpoints_present(self, source):
        for path in (
            '"/v1/workspaces"',
            "(start|stop|exec)",
            '"/v1/hosts/self"',
            "do_DELETE",
        ):
            assert path in source, f"缺少端点/方法：{path}"

    def test_token_compared_in_constant_time(self, source):
        assert "hmac.compare_digest" in source, (
            "token 必须用常量时间比较，避免时序侧信道"
        )

    def test_refuses_start_without_token(self, source):
        assert "AGENT_HOST_TOKEN 未配置，拒绝启动" in source, (
            "未配置 token 时必须拒绝启动，否则任何能连通端口的人都能建容器"
        )

    def test_independent_deployment_no_internal_import(self, source):
        """daemon 部署在独立工作机，不得依赖主项目 internal 包。"""
        tree = ast.parse(source)
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
            elif isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
        offenders = [name for name in imported if name.split(".")[0] == "internal"]
        assert not offenders, f"daemon 不得 import 主项目模块：{offenders}"

    def test_port_does_not_collide_with_workers(self, daemon):
        # 8766 browser worker / 8768 桌面端 yujianwo-worker（2026-12-10 实测冲突）
        assert daemon.DEFAULT_PORT not in {8766, 8768, 9876}
        assert daemon.DEFAULT_PORT == 8790


class TestContainerRedLinesSourceGuards:
    """容器参数红线——这些是「单用户不得打爆整机」的唯一保障。"""

    def test_drops_all_capabilities(self, source):
        assert '"--cap-drop"' in source and '"ALL"' in source

    def test_root_filesystem_readonly(self, source):
        assert '"--read-only"' in source

    def test_pids_and_memory_limits(self, source):
        assert '"--pids-limit"' in source
        assert '"--memory"' in source
        assert '"--memory-swap"' in source, "必须同时限制 swap，否则超限会拖慢整机"

    def test_no_new_privileges(self, source):
        assert "no-new-privileges" in source

    def test_never_mounts_docker_socket_into_user_container(self, source):
        """用户容器只能挂持久卷；挂 docker.sock 等于给宿主 root。

        只检查 `create()` 里真正拼给 `docker run` 的参数——文件头 docstring
        说明红线时也会出现 "docker.sock" 字样，那是文档不是配置。
        """
        start = source.find("    def create(")
        end = source.find("    def start(")
        assert start > 0 and end > start
        create_src = source[start:end]
        assert "docker.sock" not in create_src, (
            "用户容器绝不能挂 docker.sock（等于给宿主 root）"
        )
        assert 'f"{vol}:/work"' in create_src, "唯一挂载必须是持久卷 /work"

    def test_persistent_volume_only_under_data_root(self, source):
        assert 'os.path.join(self.data_root, "ws", _valid_id(workspace_id))' in source, (
            "持久卷路径必须由校验过的 workspace_id 拼出（防穿越）"
        )

    def test_install_prefixes_on_persistent_volume(self, source):
        for env_name in (
            "HOME=/work",
            "PYTHONUSERBASE=/work/.local",
            "NPM_CONFIG_PREFIX=/work/.npm-global",
        ):
            assert env_name in source, (
                f"缺少 {env_name}：根只读时 pip/npm 会失败，"
                "且「独立安装软件包」能力会在重启后丢失"
            )

    def test_exec_timeout_has_hard_cap(self, daemon):
        assert daemon.MAX_EXEC_TIMEOUT_SECONDS <= 600
        assert daemon.MAX_EXEC_TIMEOUT_SECONDS >= 60

    def test_host_ownership_label(self, source):
        """多台 daemon 共用一个 Docker engine（本机模拟分机）时必须按归属过滤。

        实测：不过滤时三台都把全部容器算进 assigned_count，三台同时报满载。
        """
        assert "LABEL_HOST" in source
        assert 'f"label={LABEL_HOST}={self.host_name}"' in source, (
            "枚举容器必须按本机归属过滤"
        )
        assert 'f"{LABEL_HOST}={self.host_name}"' in source, "创建容器必须打归属标签"
        assert "--name" in source, "必须能用 --name / AGENT_HOST_NAME 设置归属名"

    def test_exec_timeout_reported_not_hidden(self, source):
        assert "timed_out" in source and "容器内进程可能仍在运行" in source, (
            "超时必须如实返回并提示进程可能仍在跑，不能伪装成普通失败"
        )


class TestRuntimeDegradeLoud:
    def test_runsc_missing_falls_back_loudly(self, source):
        assert "runtime_degraded" in source
        assert "已回退 runc" in source, (
            "请求 runsc 但未安装时必须明确告警，禁止静默降级（否则生产以为有 gVisor）"
        )


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        proc = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            capture_output=True,
            timeout=20,
        )
    except Exception:
        return False
    return proc.returncode == 0


class TestDaemonWithDocker:
    """真实 docker 端到端：创建 → exec → stop → 自动唤醒且文件持久 → 销毁。

    用 `python:3.12-slim-bookworm` 这类小镜像即可验证生命周期；
    这里不走 daemon 的 HTTP 层（HTTP 层用纯函数/源码守卫覆盖），避免测试里
    拉起常驻进程。生产验证走 scripts 手测（见计划 §8）。
    """

    IMAGE = os.environ.get("AGENT_HOST_TEST_IMAGE", "python:3.12-slim-bookworm")

    @pytest.fixture(scope="class")
    def runtime(self, tmp_path_factory):
        if not _docker_ready():
            pytest.skip("本机无可用 docker")
        if subprocess.run(
            ["docker", "image", "inspect", self.IMAGE], capture_output=True
        ).returncode != 0:
            pytest.skip(f"缺少测试镜像 {self.IMAGE}（离线环境不自动拉取）")
        daemon = _load_daemon()
        return daemon.ContainerRuntime(
            data_root=str(tmp_path_factory.mktemp("agent-host")),
            image=self.IMAGE,
            runtime="runc",
            network="bridge",
            max_containers=2,
        )

    def test_lifecycle_and_persistence(self, runtime):
        workspace_id = str(uuid.uuid4())
        account_id = str(uuid.uuid4())
        try:
            created = runtime.create(
                workspace_id=workspace_id,
                account_id=account_id,
                vcpu=1,
                mem_mb=512,
                disk_gb=1,
            )
            assert created["running"] is True

            first = runtime.exec(
                workspace_id=workspace_id,
                command="echo persisted > probe.txt && cat probe.txt && id -u",
                timeout_seconds=30,
            )
            assert first["exit_code"] == 0
            assert "persisted" in first["stdout"]

            # 根只读 + 无 capability
            guard = runtime.exec(
                workspace_id=workspace_id,
                command=(
                    "touch /usr/local/nope 2>/dev/null || echo RO_OK; "
                    "grep CapEff /proc/self/status"
                ),
                timeout_seconds=20,
            )
            assert "RO_OK" in guard["stdout"]
            assert "0000000000000000" in guard["stdout"]

            runtime.stop(workspace_id)
            # exec 在 stopped 状态会自动唤醒，且文件仍在
            second = runtime.exec(
                workspace_id=workspace_id,
                command="cat probe.txt",
                timeout_seconds=30,
            )
            assert "persisted" in second["stdout"], "休眠后文件丢失——持久卷没挂对"

            # 幂等创建
            again = runtime.create(
                workspace_id=workspace_id,
                account_id=account_id,
                vcpu=1,
                mem_mb=512,
                disk_gb=1,
            )
            assert again["created"] is False
        finally:
            runtime.destroy(workspace_id, purge_volume=True)
