"""探针：本机终端能否看到 ffmpeg/ffprobe（小钰自主质检成片的前提）。

用法（容器内）：docker exec -e PYTHONPATH=/app/api -w /app/api llmops-api \
    python scripts/probe_desktop_shell.py [--command "..."]
"""
from __future__ import annotations

import json
import sys
from uuid import UUID

import app.http.app  # noqa: F401 —— 初始化 DI 容器
from app.http.module import injector
from internal.core.tools.builtin_tools.providers.host_os.os_terminal import OsTerminalTool
from internal.service.account_service import AccountService

PROBES = [
    ("gitbash", "which ffprobe ffmpeg || echo '--- not on PATH ---'"),
    ("cmd", "where ffprobe"),
    (
        "gitbash",
        'for d in "/d/DEMO/openagent-main/desktop/vendor/render-runtime" '
        '"$LOCALAPPDATA/Programs/yujianwo-desktop/resources/render-runtime"; do '
        'if [ -x "$d/ffprobe.exe" ]; then echo "FOUND $d"; "$d/ffprobe.exe" -version 2>&1 | head -1; fi; done',
    ),
]


def main() -> int:
    commands = PROBES
    if "--command" in sys.argv:
        commands = [("gitbash", sys.argv[sys.argv.index("--command") + 1])]

    account = injector.get(AccountService).get_account_by_identifier("NILL")
    if account is None:
        print("找不到账号 NILL")
        return 2
    # OsTerminalTool 的账号字段是 requester（不是 account_id）——传错会静默失去
    # 按账号解析 bridge 的能力、回退静态 token → 桥拒收 401。
    tool = OsTerminalTool(requester=str(account.id))
    for shell, command in commands:
        out = json.loads(tool._run(command=command, shell=shell, timeout_seconds=30))
        print(f"--- [{shell}] {command[:90]}")
        print("   ok:", out.get("ok"), "| exit:", out.get("exit_code"))
        text = (out.get("stdout") or "") + (out.get("stderr") or "") + (out.get("error") or "")
        print("   ", text[:800].replace("\n", "\n    "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
