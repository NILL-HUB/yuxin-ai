"""从品牌 SVG 生成桌面端图标资源（托盘 / 窗口 / 安装包共用同一份矢量母版）。

用法：
    python desktop/scripts/generate-icons.py

母版：desktop/assets/brand/logo-seal-bold.svg（「篆钰 · 朱文」的图标加粗版；
      `logo-seal.svg` 是展示用标准版，线条更细，不适合 16px 托盘）
产物：desktop/assets/{icon.ico, app-icon.png, tray-icon.png, tray-icon@2x.png}

为什么用 chrome-headless-shell 栅格化：图标必须与 SVG 母版逐像素一致，
不能再在 Python 里重画一套路径（两套几何一定会漂移）。Chromium 是仓库渲染
运行时本来就要分发的依赖，直接用它的无头模式截图，透明背景可控。

前置条件：先跑 `cd desktop && npm run stage:render`（或已有 vendor/render-runtime）。
也可用 CHROME_HEADLESS_SHELL 环境变量指向任意 chrome-headless-shell 可执行文件。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

from PIL import Image

DESKTOP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(DESKTOP_DIR, "assets")
SOURCE_SVG = os.path.join(ASSETS_DIR, "brand", "logo-seal-bold.svg")

# 母版画布 512×512 中印面位于 56..456；裁到 40..472 让图标在任务栏里更饱满
ICON_VIEWBOX = "40 40 432 432"
MASTER_SIZE = 1024
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def _headless_shell() -> str:
    explicit = os.environ.get("CHROME_HEADLESS_SHELL", "").strip()
    if explicit and os.path.exists(explicit):
        return explicit
    exe = "chrome-headless-shell.exe" if os.name == "nt" else "chrome-headless-shell"
    candidates = [
        os.path.join(DESKTOP_DIR, "vendor", "render-runtime", exe),
        os.path.join(DESKTOP_DIR, "dist-nsis", "win-unpacked", "resources", "render-runtime", exe),
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    raise SystemExit(
        "找不到 chrome-headless-shell。请先执行 `cd desktop && npm run stage:render`，"
        "或用 CHROME_HEADLESS_SHELL 指向可执行文件。"
    )


def _inline_svg() -> str:
    with open(SOURCE_SVG, encoding="utf-8") as handle:
        svg = handle.read()
    # 去掉母版自带的尺寸/视口，改用图标裁切视口与 1024 画布
    def _rewrite(match: re.Match) -> str:
        attrs = re.sub(r'\s(?:width|height|viewBox)="[^"]*"', "", match.group(1))
        return (
            f'<svg{attrs} width="{MASTER_SIZE}" height="{MASTER_SIZE}" '
            f'viewBox="{ICON_VIEWBOX}" style="display:block">'
        )

    return re.sub(r"<svg\b([^>]*)>", _rewrite, svg, count=1)


def _render_master() -> Image.Image:
    html = (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        "<style>html,body{margin:0;padding:0;background:transparent;overflow:hidden}</style>"
        f"</head><body>{_inline_svg()}</body></html>"
    )
    with tempfile.TemporaryDirectory(prefix="yujianwo-icons-") as tmp:
        html_path = os.path.join(tmp, "icon.html")
        png_path = os.path.join(tmp, "icon.png")
        with open(html_path, "w", encoding="utf-8") as handle:
            handle.write(html)
        command = [
            _headless_shell(),
            "--headless",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--default-background-color=00000000",
            f"--screenshot={png_path}",
            f"--window-size={MASTER_SIZE},{MASTER_SIZE}",
            "file:///" + html_path.replace("\\", "/"),
        ]
        subprocess.run(command, check=True, capture_output=True)
        if not os.path.exists(png_path):
            raise SystemExit("chrome-headless-shell 未产出截图，图标生成失败")
        return Image.open(png_path).convert("RGBA")


def main() -> int:
    master = _render_master()
    if master.getpixel((0, 0))[3] != 0:
        raise SystemExit("图标母版的四角不是透明的，检查 SVG 背景与截图参数")

    os.makedirs(ASSETS_DIR, exist_ok=True)
    app_icon = master.resize((256, 256), Image.LANCZOS)
    app_icon.save(os.path.join(ASSETS_DIR, "app-icon.png"))
    app_icon.save(os.path.join(ASSETS_DIR, "icon.ico"), sizes=[(size, size) for size in ICON_SIZES])
    master.resize((32, 32), Image.LANCZOS).save(os.path.join(ASSETS_DIR, "tray-icon.png"))
    master.resize((64, 64), Image.LANCZOS).save(os.path.join(ASSETS_DIR, "tray-icon@2x.png"))

    for name in ("app-icon.png", "icon.ico", "tray-icon.png", "tray-icon@2x.png"):
        path = os.path.join(ASSETS_DIR, name)
        print(f"[icons] {path} ({os.path.getsize(path)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
