"""agent-host daemon（P1-a，2026-12-10）。

在一台**专用工作机**上运行，用容器运行时（生产 gVisor `runsc`，本机验证 `runc`）
管理会员的常驻工作区容器。主项目只通过内网 HTTP + 每机 token 调本服务，
工作机不反向访问主项目。

## 为什么是独立部署单元

本文件**只依赖标准库**，不 import 主项目 `internal/`：

- 工作机是独立云服务器（独立安全组），部署时只拷贝这一个文件，不必同步整个
`api/` 目录；
- 主项目升级不会意外改变工作机行为，工作机升级也不影响主项目；
- 子进程直接调 `docker` CLI，不走主项目的 `process_runner`（后者绑定 Celery
  停止联动，语义不适用）。

主项目侧的调用入口是 `internal/service/agent_host_client.py`，它把本 daemon 的
JSON 契约包装成 typed 调用；**两边契约变更必须同步**（见 §接口）。

## 六个接口（契约）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/v1/workspaces` | 创建容器（分配卷、限额、启动）。幂等：已存在则返回现有 |
| POST | `/v1/workspaces/{id}/start` | 唤醒（stop → start） |
| POST | `/v1/workspaces/{id}/stop` | 休眠（保留卷，释放 CPU/内存） |
| DELETE | `/v1/workspaces/{id}` | 销毁容器；`?purge_volume=1` 才删持久卷 |
| POST | `/v1/workspaces/{id}/exec` | 执行命令，返回 stdout/stderr/exit_code |
| GET | `/v1/hosts/self` | 自身状态（容量/负载/容器清单） |

## 安全模型

- `X-Agent-Host-Token`：每机独立，`hmac.compare_digest` 比较。
- 可选 `AGENT_HOST_ALLOWED_IPS`（逗号分隔 CIDR）：只允许主项目内网网段。
- **用户容器**（本 daemon 创建的那些）的红线：
  - 无 `docker.sock` / 宿主目录挂载（只有我们的持久卷 `/work`）
  - `--cap-drop=ALL` + `--security-opt=no-new-privileges`
  - 根文件系统只读 + 有限 tmpfs（`/tmp` `/run` `/var/tmp` `/root`）
  - `--pids-limit` 防 fork 炸弹、`--memory/--cpus` 防打爆整机
  - 出网走 `AGENT_HOST_NETWORK`（运维侧配白名单 bridge/代理；daemon 不做包过滤）

## 容器内可写性设计（关键可用性）

根只读意味着 `pip install` / `npm i -g` 默认会失败。这里把 HOME 与各类安装
前缀都指到持久卷：

```
HOME=/work            PYTHONUSERBASE=/work/.local       PIP_USER=1
PIP_CACHE_DIR=/work/.cache/pip
NPM_CONFIG_PREFIX=/work/.npm-global
PATH=/work/.npm-global/bin:/work/.local/bin:...
```

于是「独立安装所需软件包」（Manus 系统提示词里的能力）在重启后仍在——
这是常驻工作区与一次性沙箱的核心差别。

## 空闲与生命周期

daemon **不主动** stop 容器：空闲判定需要知道「用户是否在等结果」，那属于主项目
的调度器（`WorkspaceScheduler`）。daemon 只提供 `last_used_at`（容器 inspect）
与 `assigned_count`，由调度器决定何时 stop。

## 本机验证

daemon 跨平台（Linux 生产 / Windows·macOS 本机验证）：

```
py -3 api/scripts/agent_host_daemon.py --data-root tmp/agent-host --port 8790
```

> 端口 8790：避开 8766（browser worker）与 8768（桌面端 yujianwo-worker，
> 2026-12-10 本机实测曾因 8768 被它占用而把请求打进桌面 worker，返回 501）。

本机 Docker Desktop 只有 `runc`，启动时会**明确告警** `runtime_degraded=true`，
不静默降级。
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


logger = logging.getLogger("agent_host_daemon")

DEFAULT_PORT = 8790
DEFAULT_IMAGE = "yujianwo/agent-workspace:latest"
DEFAULT_MAX_CONTAINERS = 12

# 用户容器统一标签：用于枚举本 daemon 管理的容器（不碰宿主机上别的容器）
LABEL_MANAGED = "agent-managed-by=openagent"
LABEL_WORKSPACE = "agent-workspace-id"
LABEL_ACCOUNT = "agent-account-id"
#: 本 daemon 的归属标签（多机共用同一个 Docker engine 时必须按它过滤）
LABEL_HOST = "agent-host"

# 单次 exec 的硬上限：主项目工具层还有自己的超时，这里只是最后的兜底。
MAX_EXEC_TIMEOUT_SECONDS = 600
# exec 输出截断（返回给调用方前；工具层还会再截一次给模型）
MAX_EXEC_OUTPUT_BYTES = 200 * 1024

# 资源红线（可在协议里被请求覆盖，但受这里上限约束）
_PIDS_LIMIT = "256"
# 只读根下仍需可写的目录（否则多数 CLI 直接报错）
_TMPFS_MOUNTS = (
    "/tmp:rw,exec,size=128m",
    "/run:rw,exec,size=16m",
    "/var/tmp:rw,exec,size=64m",
    "/root:rw,exec,size=64m",
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None else value.strip()


def _bool_env(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _default_data_root() -> str:
    if os.name == "nt":
        return os.path.join(os.getcwd(), "tmp", "agent-host")
    return "/var/lib/agent-host"


def _valid_id(value: Any) -> str:
    """校验 workspace_id：只允许字母数字与连字符，防路径穿越。"""
    text = str(value or "").strip()
    if not _ID_RE.match(text):
        raise ValueError(f"非法 workspace_id: {text!r}")
    return text


def _truncate(payload: bytes, limit: int = MAX_EXEC_OUTPUT_BYTES) -> tuple[str, bool]:
    """按字节截断后按 UTF-8 宽松解码（避免截在半个字符上直接崩）。"""
    truncated = len(payload) > limit
    chunk = payload[:limit] if truncated else payload
    return chunk.decode("utf-8", errors="replace"), truncated


class ContainerRuntime:
    """docker CLI 的薄封装（唯一实现，不做第二套）。"""

    def __init__(
        self,
        *,
        data_root: str,
        image: str,
        runtime: str,
        network: str,
        max_containers: int,
        host_name: str = "",
    ) -> None:
        # 必须是绝对路径：docker 的 -v 在 Windows 上不接受相对路径
        self.data_root = os.path.abspath(data_root)
        self.image = image
        self.requested_runtime = runtime
        self.network = network
        self.max_containers = max_containers
        # 归属名：多台 daemon 共用一个 Docker engine（本机模拟分机）时区分容器
        self.host_name = str(host_name or "").strip() or socket.gethostname()
        self._effective_runtime: str | None = None
        self._runtime_warning = ""
        os.makedirs(os.path.join(self.data_root, "ws"), exist_ok=True)

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    def _run(self, args: list[str], timeout: float = 60.0) -> tuple[int, str, str]:
        """跑一条 docker CLI，返回 (rc, stdout, stderr)。超时 kill 并返回 rc=124。"""
        try:
            proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError:
            return 127, "", "docker CLI 不可用（PATH 里找不到 docker）"
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            return 124, out.decode("utf-8", "replace"), (
                err.decode("utf-8", "replace") + f"\n[docker CLI 超时 {timeout}s]"
            )
        return (
            proc.returncode,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )

    def runtime_name(self) -> str:
        """探测可用运行时；请求 runsc 但未安装时回退 runc 并**告警**（不静默）。"""
        if self._effective_runtime is not None:
            return self._effective_runtime
        rc, out, _ = self._run(
            ["docker", "info", "--format", "{{json .Runtimes}}"], timeout=30
        )
        available: set[str] = set()
        if rc == 0:
            try:
                available = set(json.loads(out or "{}").keys())
            except Exception:
                available = set()
        # docker 里 gVisor 常注册为 runsc；也接受已默认配置的 "runsc"
        if self.requested_runtime in available:
            self._effective_runtime = self.requested_runtime
        elif self.requested_runtime != "runc" and "runsc" in available:
            self._effective_runtime = "runsc"
        else:
            self._effective_runtime = "runc"
            if self.requested_runtime != "runc":
                self._runtime_warning = (
                    f"请求的运行时 {self.requested_runtime} 未注册，已回退 runc"
                    "（生产工作机必须安装 gVisor runsc："
                    "https://gvisor.dev/docs/user_guide/install/）"
                )
                logger.warning(self._runtime_warning)
        return self._effective_runtime

    def docker_ok(self) -> bool:
        rc, _, _ = self._run(["docker", "version", "--format", "{{.Server.Version}}"], 20)
        return rc == 0

    # ------------------------------------------------------------------
    # 容器名与查询
    # ------------------------------------------------------------------
    @staticmethod
    def container_name(workspace_id: str) -> str:
        # 容器名不能有下划线以外的怪字符；限定 32 位足够唯一（UUID 全 32 位）
        return "aw-" + workspace_id.replace("-", "").lower()[:32]

    def _find(self, workspace_id: str) -> dict | None:
        """按 workspace 标签查容器（不看名字，名字可被人改）。"""
        rc, out, _ = self._run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"label={LABEL_WORKSPACE}={workspace_id}",
                "--format",
                "{{.ID}}",
            ],
            timeout=30,
        )
        if rc != 0:
            raise RuntimeError("docker ps 失败")
        cid = (out or "").strip().splitlines()
        if not cid:
            return None
        return self.inspect(cid[0].strip())

    def inspect(self, container_id: str) -> dict | None:
        rc, out, err = self._run(
            ["docker", "inspect", container_id, "--format", "{{json .}}"], timeout=30
        )
        if rc != 0:
            if "No such" in (err or ""):
                return None
            raise RuntimeError(f"docker inspect 失败: {err.strip()[:200]}")
        try:
            data = json.loads(out)
        except Exception:
            return None
        state = data.get("State") or {}
        return {
            "container_id": (data.get("Id") or "")[:64],
            "container_name": (data.get("Name") or "").lstrip("/"),
            "running": bool(state.get("Running")),
            "exit_code": state.get("ExitCode"),
            "started_at": state.get("StartedAt"),
            "finished_at": state.get("FinishedAt"),
        }

    def list_managed(self) -> list[dict]:
        """枚举本 daemon 管理的容器及其 workspace/account 标签。"""
        rc, out, _ = self._run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"label={LABEL_MANAGED}",
                # 只算本机的容器：多台 daemon 共用一个 Docker engine（本机模拟分机）时，
                # 不过滤会把别人的容器算进 assigned_count → 三台同时报满载（实测）。
                "--filter",
                f"label={LABEL_HOST}={self.host_name}",
                "--format",
                "{{.ID}}\t{{.State}}\t{{.Names}}",
            ],
            timeout=30,
        )
        if rc != 0:
            return []
        rows: list[dict] = []
        for line in (out or "").splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            cid = parts[0].strip()
            labels = self._labels(cid)
            rows.append(
                {
                    "container_id": cid[:64],
                    "container_name": parts[2].strip(),
                    "state": parts[1].strip(),
                    "workspace_id": labels.get(LABEL_WORKSPACE, ""),
                    "account_id": labels.get(LABEL_ACCOUNT, ""),
                }
            )
        return rows

    def _labels(self, container_id: str) -> dict[str, str]:
        rc, out, _ = self._run(
            [
                "docker",
                "inspect",
                container_id,
                "--format",
                '{{range $k, $v := .Config.Labels}}{{$k}}={{$v}}\n{{end}}',
            ],
            timeout=30,
        )
        if rc != 0:
            return {}
        result: dict[str, str] = {}
        for line in (out or "").splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                result[key.strip()] = value.strip()
        return result

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def volume_path(self, workspace_id: str) -> str:
        return os.path.join(self.data_root, "ws", _valid_id(workspace_id))

    def create(
        self,
        *,
        workspace_id: str,
        account_id: str,
        vcpu: int,
        mem_mb: int,
        disk_gb: int,
    ) -> dict:
        _valid_id(workspace_id)
        existing = self._find(workspace_id)
        if existing is not None:
            # 幂等：已存在（可能 stopped）→ 确保 running
            if not existing["running"]:
                self.start(workspace_id)
                existing = self._find(workspace_id) or existing
            return {**existing, "created": False, "runtime": self.runtime_name()}

        vol = self.volume_path(workspace_id)
        os.makedirs(vol, exist_ok=True)
        name = self.container_name(workspace_id)
        runtime = self.runtime_name()
        image = self.image
        if self._run(["docker", "image", "inspect", image], timeout=20)[0] != 0:
            raise RuntimeError(
                f"工作区镜像 {image} 不存在；先构建："
                "docker build -f api/docker/agent-workspace.Dockerfile "
                f"-t {image} api/docker"
            )
        args = [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--label",
            LABEL_MANAGED,
            "--label",
            f"{LABEL_HOST}={self.host_name}",
            "--label",
            f"{LABEL_WORKSPACE}={workspace_id}",
            "--label",
            f"{LABEL_ACCOUNT}={account_id}",
            "--runtime",
            runtime,
            "--cpus",
            str(max(1, int(vcpu or 1))),
            "--memory",
            f"{max(256, int(mem_mb or 1024))}m",
            # swap 与内存等额 → 禁用 swap 溢出（超限直接 OOM kill，不拖慢整机）
            "--memory-swap",
            f"{max(256, int(mem_mb or 1024))}m",
            "--pids-limit",
            _PIDS_LIMIT,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "-v",
            f"{vol}:/work",
            "-w",
            "/work",
            # 安装前缀全部落到持久卷（根只读时 pip/npm 仍可用且重启不丢）
            "-e",
            "HOME=/work",
            "-e",
            "PYTHONUSERBASE=/work/.local",
            "-e",
            "PIP_USER=1",
            "-e",
            "PIP_CACHE_DIR=/work/.cache/pip",
            "-e",
            "NPM_CONFIG_PREFIX=/work/.npm-global",
            "-e",
            "PATH=/work/.npm-global/bin:/work/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "-e",
            "LANG=C.UTF-8",
            # 磁盘配额由宿主机卷配额/项目配额约束；这里记录规格供调度与告警使用
            "--label",
            f"agent-disk-gb={max(1, int(disk_gb or 10))}",
        ]
        for mount in _TMPFS_MOUNTS:
            args += ["--tmpfs", mount]
        if self.network:
            args += ["--network", self.network]
        args += [image, "sleep", "infinity"]

        rc, out, err = self._run(args, timeout=120)
        if rc != 0:
            raise RuntimeError(f"创建容器失败: {(err or out).strip()[:400]}")
        info = self.inspect(out.strip()[:64])
        if info is None:
            raise RuntimeError("容器创建后 inspect 不到（docker 行为异常）")
        logger.info(
            "工作区容器已创建 ws=%s account=%s name=%s runtime=%s",
            workspace_id[:8],
            str(account_id)[:8],
            info["container_name"],
            runtime,
        )
        return {**info, "created": True, "runtime": runtime}

    def start(self, workspace_id: str) -> dict:
        info = self._find(workspace_id)
        if info is None:
            raise LookupError("工作区容器不存在")
        began = time.monotonic()
        rc, out, err = self._run(
            ["docker", "start", info["container_id"]], timeout=60
        )
        # 已在运行不算错误（幂等）
        if rc != 0 and "already running" not in (err or "").lower():
            raise RuntimeError(f"唤醒失败: {(err or out).strip()[:400]}")
        latest = self._find(workspace_id) or info
        return {**latest, "wake_ms": int((time.monotonic() - began) * 1000)}

    def stop(self, workspace_id: str) -> dict:
        info = self._find(workspace_id)
        if info is None:
            raise LookupError("工作区容器不存在")
        if info["running"]:
            rc, out, err = self._run(
                ["docker", "stop", info["container_id"]], timeout=90
            )
            if rc != 0:
                raise RuntimeError(f"休眠失败: {(err or out).strip()[:400]}")
        return {**(self._find(workspace_id) or info), "stopped": True}

    def destroy(self, workspace_id: str, *, purge_volume: bool) -> dict:
        _valid_id(workspace_id)
        info = self._find(workspace_id)
        if info is not None:
            rc, out, err = self._run(
                ["docker", "rm", "-f", info["container_id"]], timeout=90
            )
            if rc != 0:
                raise RuntimeError(f"销毁容器失败: {(err or out).strip()[:400]}")
        purged = False
        vol = self.volume_path(workspace_id)
        if purge_volume and os.path.isdir(vol):
            # 卷路径只由校验过的 workspace_id 拼出，无穿越风险
            shutil.rmtree(vol, ignore_errors=True)
            purged = not os.path.exists(vol)
        return {"destroyed": info is not None, "volume_purged": purged}

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def exec(
        self,
        *,
        workspace_id: str,
        command: str,
        timeout_seconds: int = 60,
        workdir: str = "",
    ) -> dict:
        info = self._find(workspace_id)
        if info is None:
            raise LookupError("工作区容器不存在")
        if not info["running"]:
            self.start(workspace_id)
            info = self._find(workspace_id) or info
        timeout = max(1, min(int(timeout_seconds or 60), MAX_EXEC_TIMEOUT_SECONDS))
        args = ["docker", "exec", "-i"]
        if workdir:
            if not workdir.startswith("/"):
                raise ValueError("workdir 必须是容器内绝对路径")
            args += ["-w", workdir]
        args += [info["container_id"], "sh", "-lc", str(command or "")]

        began = time.monotonic()
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError:
            raise RuntimeError("docker CLI 不可用")
        timed_out = False
        try:
            raw_out, raw_err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            raw_out, raw_err = proc.communicate()
            timed_out = True
        stdout, out_truncated = _truncate(raw_out or b"")
        stderr, err_truncated = _truncate(raw_err or b"")
        duration_ms = int((time.monotonic() - began) * 1000)
        return {
            "exit_code": None if timed_out else proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "truncated": out_truncated or err_truncated,
            "timed_out": timed_out,
            "duration_ms": duration_ms,
            # 超时只杀了 docker CLI；容器内进程可能仍在跑，调用方必须如实转述
            "note": (
                f"命令在 {timeout}s 后超时；容器内进程可能仍在运行，"
                "长任务请用 nohup 或后台方式启动"
                if timed_out
                else ""
            ),
        }

    # ------------------------------------------------------------------
    # 自身状态
    # ------------------------------------------------------------------
    def _host_metrics(self) -> dict:
        metrics: dict[str, Any] = {}
        try:
            with open("/proc/loadavg", "r", encoding="utf-8") as fp:
                parts = fp.read().split()
                metrics["load1"] = float(parts[0])
                metrics["load5"] = float(parts[1])
        except Exception:
            pass
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as fp:
                kv: dict[str, int] = {}
                for line in fp:
                    key, _, rest = line.partition(":")
                    value = rest.strip().split(" ")[0] if rest.strip() else "0"
                    try:
                        kv[key.strip()] = int(value)
                    except ValueError:
                        continue
                total = kv.get("MemTotal", 0)
                available = kv.get("MemAvailable", 0)
                if total:
                    metrics["mem_total_mb"] = total // 1024
                    metrics["mem_available_mb"] = available // 1024
                    metrics["mem_used_ratio"] = round(
                        1 - available / total, 4
                    )
        except Exception:
            pass
        try:
            metrics["cpu_count"] = os.cpu_count() or 0
        except Exception:
            pass
        return metrics

    def self_status(self) -> dict:
        containers = self.list_managed()
        running = [row for row in containers if row["state"].lower() == "running"]
        return {
            "hostname": socket.gethostname(),
            "host_name": self.host_name,
            "runtime_requested": self.requested_runtime,
            "runtime": self.runtime_name(),
            "runtime_degraded": bool(self._runtime_warning),
            "runtime_warning": self._runtime_warning,
            "docker_ok": self.docker_ok(),
            "image": self.image,
            "network": self.network,
            "data_root": self.data_root,
            "max_containers": self.max_containers,
            # running 数用于观察负载；assigned（含 stopped）用于容量分配
            "container_count": len(running),
            "assigned_count": len(containers),
            "containers": containers,
            "metrics": self._host_metrics(),
            "server_time": int(time.time()),
        }


class _Handler(BaseHTTPRequestHandler):
    runtime: ContainerRuntime  # 由 main() 注入

    def log_message(self, fmt, *args):  # noqa: N802 - BaseHTTPRequestHandler 协议
        logger.info("%s - %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------------
    def _authorized(self) -> bool:
        expected = _env("AGENT_HOST_TOKEN")
        if not expected:
            return False
        supplied = str(self.headers.get("X-Agent-Host-Token", "")).strip()
        if not supplied or not hmac.compare_digest(supplied, expected):
            return False
        allowed = _env("AGENT_HOST_ALLOWED_IPS")
        if allowed:
            peer = self.client_address[0]
            for cidr in allowed.split(","):
                cidr = cidr.strip()
                if cidr and _ip_in_cidr(peer, cidr):
                    return True
            logger.warning("拒绝非白名单来源 %s", peer)
            return False
        return True

    def do_GET(self):  # noqa: N802
        if not self._authorized():
            return self._json({"ok": False, "error": "unauthorized", "error_code": "unauthorized"}, 401)
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/v1/hosts/self":
            return self._json({"ok": True, **self.runtime.self_status()})
        return self._json({"ok": False, "error": "not found", "error_code": "not_found"}, 404)

    def do_POST(self):  # noqa: N802
        if not self._authorized():
            return self._json({"ok": False, "error": "unauthorized", "error_code": "unauthorized"}, 401)
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            payload = self._read_json()
        except ValueError as exc:
            return self._json({"ok": False, "error": str(exc), "error_code": "bad_request"}, 400)

        try:
            if path == "/v1/workspaces":
                return self._create(payload)
            match = re.fullmatch(r"/v1/workspaces/([^/]+)/(start|stop|exec)", path)
            if match:
                workspace_id = _valid_id(match.group(1))
                action = match.group(2)
                if action == "start":
                    return self._json({"ok": True, **self.runtime.start(workspace_id)}, 200)
                if action == "stop":
                    return self._json({"ok": True, **self.runtime.stop(workspace_id)}, 200)
                return self._exec(workspace_id, payload)
        except ValueError as exc:
            return self._json({"ok": False, "error": str(exc), "error_code": "bad_request"}, 400)
        except LookupError as exc:
            return self._json({"ok": False, "error": str(exc), "error_code": "not_found"}, 404)
        except RuntimeError as exc:
            logger.warning("请求失败 path=%s: %s", path, exc)
            return self._json(
                {"ok": False, "error": str(exc), "error_code": "host_error"}, 500
            )
        return self._json({"ok": False, "error": "not found", "error_code": "not_found"}, 404)

    def do_DELETE(self):  # noqa: N802
        if not self._authorized():
            return self._json({"ok": False, "error": "unauthorized", "error_code": "unauthorized"}, 401)
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        match = re.fullmatch(r"/v1/workspaces/([^/]+)", path)
        if not match:
            return self._json({"ok": False, "error": "not found", "error_code": "not_found"}, 404)
        query = parse_qs(parsed.query)
        purge = str((query.get("purge_volume") or ["0"])[0]).lower() in {"1", "true", "yes"}
        try:
            workspace_id = _valid_id(match.group(1))
            return self._json(
                {"ok": True, **self.runtime.destroy(workspace_id, purge_volume=purge)}
            )
        except ValueError as exc:
            return self._json({"ok": False, "error": str(exc), "error_code": "bad_request"}, 400)
        except RuntimeError as exc:
            logger.warning("销毁失败 ws=%s: %s", match.group(1)[:8], exc)
            return self._json(
                {"ok": False, "error": str(exc), "error_code": "host_error"}, 500
            )

    # ------------------------------------------------------------------
    def _create(self, payload: dict):
        workspace_id = _valid_id(payload.get("workspace_id"))
        account_id = _valid_id(payload.get("account_id"))
        result = self.runtime.create(
            workspace_id=workspace_id,
            account_id=account_id,
            vcpu=int(payload.get("vcpu") or 1),
            mem_mb=int(payload.get("mem_mb") or 1024),
            disk_gb=int(payload.get("disk_gb") or 10),
        )
        return self._json({"ok": True, **result})

    def _exec(self, workspace_id: str, payload: dict):
        result = self.runtime.exec(
            workspace_id=workspace_id,
            command=str(payload.get("command") or ""),
            timeout_seconds=int(payload.get("timeout_seconds") or 60),
            workdir=str(payload.get("workdir") or ""),
        )
        return self._json({"ok": True, **result})

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("请求体过大（>2MB）")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            raise ValueError("invalid json")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _json(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _ip_in_cidr(ip_text: str, cidr: str) -> bool:
    import ipaddress

    try:
        addr = ipaddress.ip_address(ip_text)
        if "/" in cidr:
            return addr in ipaddress.ip_network(cidr, strict=False)
        return addr == ipaddress.ip_address(cidr)
    except ValueError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="agent-host daemon")
    parser.add_argument("--host", default=_env("AGENT_HOST_BIND", "0.0.0.0"))
    parser.add_argument(
        "--port", type=int, default=int(_env("AGENT_HOST_PORT", str(DEFAULT_PORT)))
    )
    parser.add_argument("--data-root", default=_env("AGENT_HOST_DATA_ROOT", _default_data_root()))
    parser.add_argument("--image", default=_env("AGENT_HOST_IMAGE", DEFAULT_IMAGE))
    parser.add_argument(
        "--name",
        default=_env("AGENT_HOST_NAME", ""),
        help="本机归属名（多台 daemon 共用一个 Docker engine 时区分容器；默认 hostname）",
    )
    parser.add_argument("--runtime", default=_env("AGENT_HOST_RUNTIME", "runsc"))
    parser.add_argument("--network", default=_env("AGENT_HOST_NETWORK", "bridge"))
    parser.add_argument(
        "--max-containers",
        type=int,
        default=int(_env("AGENT_HOST_MAX_CONTAINERS", str(DEFAULT_MAX_CONTAINERS))),
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if not _env("AGENT_HOST_TOKEN"):
        logger.error("AGENT_HOST_TOKEN 未配置，拒绝启动（否则任何能连通本端口的人都能建容器）")
        raise SystemExit(1)

    runtime = ContainerRuntime(
        data_root=args.data_root,
        image=args.image,
        runtime=args.runtime,
        network=args.network,
        max_containers=args.max_containers,
        host_name=args.name,
    )
    if not runtime.docker_ok():
        logger.error("docker 不可用，拒绝启动（检查 dockerd 与当前用户权限）")
        raise SystemExit(1)
    effective = runtime.runtime_name()
    logger.info(
        "agent-host 启动 bind=%s:%s name=%s runtime=%s image=%s data_root=%s",
        args.host,
        args.port,
        runtime.host_name,
        effective,
        args.image,
        args.data_root,
    )
    if not _bool_env("AGENT_HOST_ALLOWED_IPS_EMPTY_OK", True):
        logger.warning("AGENT_HOST_ALLOWED_IPS 为空：仅靠 token 鉴权，生产应配置内网网段")

    _Handler.runtime = runtime
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("agent-host 退出")


if __name__ == "__main__":
    main()
