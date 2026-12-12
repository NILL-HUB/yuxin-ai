#!/usr/bin/env bash
# 钰见我 客户端/App 一键发布（2026-11-29）
#
# 做四件事，全部可重复执行、覆盖式发布：
#   1. 用当前 ui/dist 重新同步进 Android 工程并构建签名 release APK；
#   2. 计算 size/sha256，写 latest.json（App 更新清单）；
#   3. 把 APK + latest.json 发布到固定 key（覆盖式，下载地址永久有效）；
#   4. 把版本号/校验和写回 admin 全局控制配置（android_version / 下载直链）。
#
# 用法：
#   bash mobile/scripts/release.sh 0.1.1                 # 发布指定版本
#   bash mobile/scripts/release.sh 0.1.1 --skip-build    # 跳过构建，仅重发产物
#
# 前置：本机有 JDK 17/21（脚本会优先用 Android Studio 自带 JBR）、Android SDK、
#      以及可用的 Docker（发布与配置都经容器内的 CosService / DB）。
#
# ## ⚠️ 两条容易漏的发布通道（2026-12-03 实测踩坑）
#
# 1. **本脚本只发布到 COS，不更新 `yjwai.cn/app-releases/`**。
#    nginx 的 `location /app-releases/` 是 `alias` 到服务器本地
#    `desktop-updates/app-releases/` 目录，那是**独立副本**，不是 COS 代理。
#    只跑本脚本 → 用户从官网下载到的仍是旧 APK（App 内自动更新走 COS 才拿到新版）。
#    完整发布还需要：
#      scp app-release.apk  → server:desktop-updates/app-releases/yujianwo-<版本>.apk
#      scp app-release.apk  → server:desktop-updates/app-releases/yujianwo-latest.apk（兼容旧链接）
#      scp latest.json       → server:desktop-updates/app-releases/latest.json
#
# 2. **本脚本写的是**本地** `llmops-api` 容器的 DB**。若目标是生产，
#    必须再在生产容器里执行一次 `DesktopClientConfigService.update_config`，
#    否则 admin 里的 `android_version` 停在旧值，客户端据此判断「没有新版本」。
#
# 理想做法是把这两步也自动化（需生产 SSH 与 DB 权限），当前先显式记录步骤。
set -euo pipefail

VERSION="${1:-}"
if [[ -z "$VERSION" ]]; then
  echo "用法: bash mobile/scripts/release.sh <version> [--skip-build]" >&2
  exit 1
fi
# 版本号格式校验：必须形如 0.1.0（防止空值/非法值把 admin 配置写成空串）
if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "版本号必须是 x.y.z 形式（当前: '$VERSION'）" >&2
  exit 1
fi
SKIP_BUILD="${2:-}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MOBILE_DIR="$REPO_ROOT/mobile"
ANDROID_DIR="$MOBILE_DIR/android"
APK_PATH="$ANDROID_DIR/app/build/outputs/apk/release/app-release.apk"
CONTAINER="${LLMOPS_API_CONTAINER:-llmops-api}"

# JDK：Capacitor 6 / Gradle 8 不兼容 JDK 24，优先用 Android Studio 自带 JBR(21)
if [[ -x "/c/Program Files/Android/Android Studio/jbr/bin/java" ]]; then
  export JAVA_HOME="/c/Program Files/Android/Android Studio/jbr"
fi
export ANDROID_HOME="${ANDROID_HOME:-$HOME/AppData/Local/Android/Sdk}"
export ANDROID_SDK_ROOT="$ANDROID_HOME"

echo "==> 发布版本: $VERSION"

# App 更新公告：从 mobile/release-notes.md 读取当前版本小节，写进 latest.json 的
# notes（App 内更新弹窗直接展示）。缺失时仍允许发布，但明确警告，避免又回到
# “公告永远为空”的静默状态。
RELEASE_NOTES_FILE="$MOBILE_DIR/release-notes.md"
RELEASE_NOTES=""
if [[ -f "$RELEASE_NOTES_FILE" ]]; then
  RELEASE_NOTES="$(node "$MOBILE_DIR/scripts/extract-release-notes.mjs" "$RELEASE_NOTES_FILE" "$VERSION")"
fi
if [[ -z "$RELEASE_NOTES" ]]; then
  echo "    警告：$RELEASE_NOTES_FILE 没有 $VERSION 的更新内容，App 更新公告将为空" >&2
fi

# 0) **先**把版本写进 mobile/package.json：Android 的 versionName 由它推导
#    （见 android/app/build.gradle），而 App 内更新检查用 versionName 与服务端
#    发布清单比较。历史事故（2026-11-29）：这段原来在构建**之后**执行，打出来的
#    包 versionName 永远是上一版（甚至硬编码 1.0），更新提示因此永不触发。
echo "==> [0/4] 写入版本号（必须在构建前）"
# Python 解释器探测：Windows 上 `python3` 常是 Microsoft Store 的占位壳
# （执行即提示"未安装 Python"并返回非零之外的静默失败），必须优先用 `python`。
# 历史上这里直接写 `python3` 导致版本号没写进去、后续构建用旧 versionName（2026-12-03 实测）。
PYTHON_BIN=""
for candidate in python python3 py; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys' >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done
if [[ -z "$PYTHON_BIN" ]]; then
  echo "找不到可用的 Python 解释器（已尝试 python / python3 / py）" >&2
  exit 1
fi
echo "    使用解释器: $PYTHON_BIN"
"$PYTHON_BIN" - "$MOBILE_DIR/package.json" "$VERSION" <<'PY_VERSION'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8"))
previous = str(data.get("version") or "")
data["version"] = sys.argv[2]
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"mobile/package.json: {previous} -> {sys.argv[2]}")
PY_VERSION

# 严格校验：版本号必须真的写进去，否则打出来的包 versionName 仍是旧值，
# App 内更新检查永远不会触发（这类"静默失效"必须在构建前拦住）。
ACTUAL_VERSION=$("$PYTHON_BIN" -c 'import json,sys;print(json.load(open(sys.argv[1],encoding="utf-8"))["version"])' "$MOBILE_DIR/package.json")
if [[ "$ACTUAL_VERSION" != "$VERSION" ]]; then
  echo "版本号写入失败：期望 $VERSION，实际 $ACTUAL_VERSION" >&2
  exit 1
fi
echo "    校验通过: version=$ACTUAL_VERSION"

# 1) 同步 Web 产物 + 构建
if [[ "$SKIP_BUILD" != "--skip-build" ]]; then
  echo "==> [1/4] 同步 Web 产物到 Android 工程"
  # 权限守卫：Manifest 少声明危险权限 = 运行时静默无权限（2026-12-11 RECORD_AUDIO 事故）
  node "$MOBILE_DIR/scripts/check-android-permissions.mjs"
  ( cd "$MOBILE_DIR" && npx cap sync android )

  echo "==> [2/4] 构建签名 release APK"
  ( cd "$ANDROID_DIR" && ./gradlew assembleRelease --no-daemon -Djava.net.preferIPv4Stack=true )
else
  echo "==> [1-2/4] 跳过构建（--skip-build）"
fi

if [[ ! -f "$APK_PATH" ]]; then
  echo "APK 不存在: $APK_PATH" >&2
  exit 1
fi

# 2) 计算校验
SIZE=$(wc -c < "$APK_PATH" | tr -d ' ')
SHA256=$("$PYTHON_BIN" -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "$APK_PATH")
echo "==> APK: $("$PYTHON_BIN" -c "print(f'{int($SIZE)/1048576:.1f} MB')")  sha256=$SHA256"

# 3) 发布到固定 key + 写最新配置
echo "==> [3/4] 上传到稳定路径并更新配置"
# notes 走 base64 传给容器：多行/引号不会破坏 docker exec 的参数。
RELEASE_NOTES_B64="$("$PYTHON_BIN" -c "import base64,sys;print(base64.b64encode(sys.argv[1].encode('utf-8')).decode())" "$RELEASE_NOTES")"
docker cp "$APK_PATH" "$CONTAINER:/tmp/yujianwo-app-$VERSION.apk"
# 注意：`python -` 从 stdin 读脚本时**不接受位置参数**（`-` 之后会被当成脚本路径），
# 必须用环境变量传递（2026-11-29 实测：位置参数被忽略导致版本/地址被写成空串）。
docker exec -i   -e "RELEASE_VERSION=$VERSION"   -e "RELEASE_SHA256=$SHA256"   -e "RELEASE_SIZE=$SIZE"   -e "RELEASE_NOTES_B64=$RELEASE_NOTES_B64"   "$CONTAINER" python - <<'PY'
import base64
import hashlib
import json
import os

version = os.environ["RELEASE_VERSION"]
sha256 = os.environ["RELEASE_SHA256"]
size = int(os.environ["RELEASE_SIZE"])
notes = base64.b64decode(os.environ.get("RELEASE_NOTES_B64") or "").decode("utf-8").strip()
if not version:
    raise SystemExit("RELEASE_VERSION 为空，拒绝发布（防止把配置写成空串）")

from app.http.app import app

with app.app_context():
    from internal.service import CosService
    from internal.service.desktop_client_config_service import (
        DesktopClientConfigService,
    )

    raw = open(f"/tmp/yujianwo-app-{version}.apk", "rb").read()
    assert hashlib.sha256(raw).hexdigest() == sha256, "本地与容器内 APK 不一致"
    assert len(raw) == size, "大小不一致"

    versioned_name = f"yujianwo-{version}.apk"
    versioned_key = f"app/releases/android/{versioned_name}"
    # 兼容旧固定链接/官网固定入口：latest 副本继续覆盖式保留；
    # 新下载地址（App 更新 + admin 下载入口）指向带版本号的文件。
    latest_key = "app/releases/android/yujianwo-latest.apk"
    manifest_key = "app/releases/android/latest.json"

    apk_url = CosService.publish_release_asset(key=versioned_key, content=raw)
    CosService.publish_release_asset(key=latest_key, content=raw)
    manifest = {
        "version": version,
        "path": versioned_name,  # 相对 feed 目录；带版本号，浏览器下载文件名可读
        "size": size,
        "sha256": sha256,
        "notes": notes,
        "mandatory": False,
        "min_supported_version": "0.1.0",
    }
    CosService.publish_release_asset(
        key=manifest_key,
        content=json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
    )

    cfg = DesktopClientConfigService().update_config(
        {
            "download_enabled": True,
            "android_download_url": apk_url,
            "android_version": version,
            "app_update_enabled": True,
            "app_update_feed_url": apk_url.rsplit("/", 1)[0],
        }
    )
    print(json.dumps(
        {
            "apk_url": apk_url,
            "android_version": cfg["android_version"],
            "app_update_enabled": cfg["app_update_enabled"],
            "feed_url": cfg["app_update_feed_url"],
        },
        ensure_ascii=False,
        indent=2,
    ))
PY

echo "==> 完成：v$VERSION 已发布（下载地址带版本号，latest 副本兼容旧链接）"
