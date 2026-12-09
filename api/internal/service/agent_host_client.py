"""主项目 → agent-host daemon 的 HTTP 客户端（P1，2026-12-10）。

## 定位

`internal/service/agent_workspace_service.py` 的唯一出网通道。工作机在
**独立云服务器**上，主项目只通过内网 HTTP + 每机 token 调用它；工作机不反向
访问主项目。

daemon 侧契约见 `api/scripts/agent_host_daemon.py` 文件头（六个接口）。
**两边契约变更必须同步**：这里多传/少传字段，daemon 会 400 或静默忽略。

## 为什么不用 requests / httpx

主项目已有 `requests`，但这里刻意用标准库 `urllib`：

- 调用链是「低频管理操作」（创建/唤醒/执行各一次），不需要连接池；
- urllib 的行为在容器内最稳定（不依赖 certifi/代理环境变量语义）；
- 少一个可被 agent 写入影响的依赖面。

## 错误约定

所有失败抛 `AgentHostError`，带：

| 字段 | 含义 |
|---|---|
| `message` | 可直接给用户看的中文原因 |
| `error_code` | `unauthorized` / `not_found` / `host_error` / `unreachable` / `bad_response` |
| `status` | HTTP 状态码（网络不可达时为 0） |

禁止把 token 写进日志或异常消息。
"""

from __future__ import annotations

import json
import logging
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)


class AgentHostError(RuntimeError):
    """工作机调用失败（可读原因 + 机器可判的 error_code）。"""

    def __init__(self, message: str, *, error_code: str = "host_error", status: int = 0):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status = status


class AgentHostClient:
    """一台工作机的 daemon 客户端（无状态，可复用/可短命）。"""

    def __init__(self, endpoint: str, token: str, *, connect_timeout: float = 10.0):
        endpoint = str(endpoint or "").strip().rstrip("/")
        if not endpoint.startswith(("http://", "https://")):
            raise AgentHostError(
                f"工作机地址非法（需 http/https）：{endpoint[:60]}",
                error_code="bad_endpoint",
            )
        if not str(token or "").strip():
            raise AgentHostError("工作机 token 未配置", error_code="bad_token")
        self.endpoint = endpoint
        self._token = token
        self.connect_timeout = connect_timeout

    # ------------------------------------------------------------------
    # 接口
    # ------------------------------------------------------------------
    def self_status(self) -> dict:
        return self._request("GET", "/v1/hosts/self", timeout=15.0)

    def create_workspace(
        self,
        *,
        workspace_id: str,
        account_id: str,
        vcpu: int,
        mem_mb: int,
        disk_gb: int,
    ) -> dict:
        return self._request(
            "POST",
            "/v1/workspaces",
            {
                "workspace_id": workspace_id,
                "account_id": account_id,
                "vcpu": vcpu,
                "mem_mb": mem_mb,
                "disk_gb": disk_gb,
            },
            timeout=180.0,  # 首次拉镜像/启动可能较慢
        )

    def start(self, workspace_id: str) -> dict:
        return self._request(
            "POST", f"/v1/workspaces/{_quote(workspace_id)}/start", timeout=90.0
        )

    def stop(self, workspace_id: str) -> dict:
        return self._request(
            "POST", f"/v1/workspaces/{_quote(workspace_id)}/stop", timeout=120.0
        )

    def destroy(self, workspace_id: str, *, purge_volume: bool = False) -> dict:
        query = "?purge_volume=1" if purge_volume else ""
        return self._request(
            "DELETE",
            f"/v1/workspaces/{_quote(workspace_id)}{query}",
            timeout=120.0,
        )

    def exec(
        self,
        *,
        workspace_id: str,
        command: str,
        timeout_seconds: int = 60,
        workdir: str = "",
    ) -> dict:
        # 读超时 = 命令预算 + 缓冲（daemon 侧还有自己的硬上限）
        return self._request(
            "POST",
            f"/v1/workspaces/{_quote(workspace_id)}/exec",
            {
                "command": command,
                "timeout_seconds": int(timeout_seconds),
                "workdir": workdir,
            },
            timeout=float(timeout_seconds) + 30.0,
        )

    # ------------------------------------------------------------------
    def _request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict:
        url = f"{self.endpoint}{path}"
        body = None
        headers = {
            "X-Agent-Host-Token": self._token,
            "Accept": "application/json",
        }
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = _safe_json(exc.read())
            message, code = _describe_error(exc.code, detail)
            raise AgentHostError(message, error_code=code, status=exc.code) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AgentHostError(
                f"工作机不可达（{self.endpoint}）：{reason}",
                error_code="unreachable",
            ) from None
        except OSError as exc:
            raise AgentHostError(
                f"工作机连接失败（{self.endpoint}）：{exc}", error_code="unreachable"
            ) from None

        data = _safe_json(raw)
        if not isinstance(data, dict):
            raise AgentHostError(
                "工作机返回非 JSON 响应（可能不是 agent-host daemon）",
                error_code="bad_response",
            )
        if data.get("ok") is False:
            raise AgentHostError(
                str(data.get("error") or "工作机操作失败"),
                error_code=str(data.get("error_code") or "host_error"),
            )
        return data


def _quote(value: str) -> str:
    return urllib.parse.quote(str(value or ""), safe="")


def _safe_json(raw: bytes | None) -> Any:
    try:
        return json.loads((raw or b"").decode("utf-8") or "{}")
    except Exception:
        return None


def _describe_error(status: int, detail: Any) -> tuple[str, str]:
    """把 daemon 的错误翻译成用户能看懂的中文（保留 error_code 供分支判断）。"""
    if isinstance(detail, dict):
        message = str(detail.get("error") or "").strip()
        code = str(detail.get("error_code") or "").strip()
    else:
        message, code = "", ""
    if status == 401:
        return (
            "工作机鉴权失败：请检查 agent_host 的 token 配置是否与主项目一致",
            "unauthorized",
        )
    if status == 404:
        return (message or "工作区容器不存在", code or "not_found")
    if status == 400:
        return (message or "工作机拒绝了请求参数", code or "bad_request")
    return (message or f"工作机返回 {status}", code or "host_error")
