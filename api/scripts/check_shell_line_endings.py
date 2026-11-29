"""守卫：部署相关 shell 脚本必须是 LF 换行。

背景（两次生产事故）：
- 2026-11-28：Windows 工作区的 docker/nginx/entrypoint.sh 带 CRLF，手工 tar 上传
  后 nginx 报 `set: illegal option -` 并无限重启，整站 502；
- 2026-11-29：同一文件被脚本写入时又带上 CRLF，重启后再次 502。

为什么 guard 放在仓库而不是只靠 .gitattributes：`.gitattributes` 只影响 git
检出，无法阻止「本机编辑后直接 tar 上传」这条路径。部署前跑一次即可。

用法：
    python api/scripts/check_shell_line_endings.py          # 检查
    python api/scripts/check_shell_line_endings.py --fix    # 就地转 LF
退出码：0 全部 LF；1 存在 CRLF（--fix 时恒 0）。
"""

from __future__ import annotations

import pathlib
import sys

ROOTS = ("docker", "mobile", "desktop/scripts")
SKIP_PARTS = {"volumes", "node_modules", "build", ".gradle", "dist-nsis", "vendor"}
CRLF = b"\r\n"


def iter_shell_files() -> list[pathlib.Path]:
    repo = pathlib.Path(__file__).resolve().parents[2]
    found: list[pathlib.Path] = []
    for root in ROOTS:
        base = repo / root
        if not base.exists():
            continue
        for path in base.rglob("*.sh"):
            if any(part in SKIP_PARTS for part in path.parts):
                continue
            found.append(path)
    return found


def main() -> int:
    fix = "--fix" in sys.argv
    files = iter_shell_files()
    offenders: list[pathlib.Path] = []
    for path in files:
        raw = path.read_bytes()
        if CRLF not in raw:
            continue
        offenders.append(path)
        if fix:
            path.write_bytes(raw.replace(CRLF, b"\n"))
    if not offenders:
        print(f"SHELL_LF_OK（{len(files)} 个脚本）")
        return 0
    if fix:
        for path in offenders:
            print(f"fixed: {path}")
        print(f"SHELL_LF_FIXED（{len(offenders)} 个）")
        return 0
    print("CRLF 脚本（在 Linux 容器里会导致 `set: illegal option -` 并让服务无限重启）：")
    for path in offenders:
        print(f"  {path}")
    print("修复：python api/scripts/check_shell_line_endings.py --fix")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
