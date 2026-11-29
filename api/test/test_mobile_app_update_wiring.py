"""App 内更新链路的断链守卫。

背景（2026-11-29 实机反馈「App 里不是应该直接提示更新吗」却没提示）：
App 的更新检查用 `@capacitor/app` 的 `getInfo().version`（= Android 的
`versionName`）与服务端发布清单的 `version` 比较：

    hasUpdate = compareVersion(manifest.version, currentVersion) > 0

当时 `android/app/build.gradle` 把 `versionName` **硬编码为 `"1.0"`**，而清单写
`0.1.2` → `compareVersion("0.1.2", "1.0") = -1` → 恒判「无更新」。更新能力代码
本身完全正确、单测也全绿，但**接线断了**：版本值从未同步。

本守卫检查三条不变量（跨文件、纯静态，无需 Gradle/Android 环境）：

1. `build.gradle` 的 versionName 必须**引用 package.json**，不得硬编码字面量；
2. `release.sh` 写版本号必须发生在 `gradlew assembleRelease` **之前**；
3. 三处版本消费方（gradle / 清单写入 / 前端比较）都在同一套语义化版本上。
"""

from __future__ import annotations

import json
import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MOBILE_DIR = REPO_ROOT / "mobile"
BUILD_GRADLE = MOBILE_DIR / "android" / "app" / "build.gradle"
RELEASE_SH = MOBILE_DIR / "scripts" / "release.sh"


def test_version_name_derived_from_package_json():
    """versionName 必须取自 package.json，不能是字面量。"""
    text = BUILD_GRADLE.read_text(encoding="utf-8")

    assert "package.json" in text, "build.gradle 必须从 mobile/package.json 读取版本号"
    assert re.search(r"versionName\s+appVersionName", text), (
        "versionName 必须绑定到从 package.json 读出的 appVersionName；"
        "硬编码字面量会让 App 内更新永不触发"
    )
    # 不允许出现 versionName "1.0" 这类字面量（先剥掉注释，避免注释里的说明文字误报）
    code_only = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("//")
    )
    literal = re.search(r'^\s*versionName\s+"([^"]+)"', code_only, re.M)
    assert literal is None, f"发现硬编码 versionName: {literal.group(1) if literal else ''}"

    assert re.search(r"versionCode\s+appVersionCode", text), (
        "versionCode 必须由语义化版本推导（Android 要求单调递增，否则拒绝覆盖安装）"
    )


def test_release_script_writes_version_before_build():
    """release.sh：写版本号必须在 assembleRelease 之前。"""
    text = RELEASE_SH.read_text(encoding="utf-8")

    write_idx = text.find('"$MOBILE_DIR/package.json"')
    build_idx = text.find("assembleRelease")
    assert write_idx > 0, "release.sh 必须先写入 mobile/package.json 版本"
    assert build_idx > 0, "release.sh 应包含 assembleRelease"
    assert write_idx < build_idx, (
        "release.sh 把版本写入放在构建之后了：Android versionName 会在构建时读取，"
        "顺序反了会导致打出来的包版本号永远是上一版（App 内更新永不触发）"
    )


def test_mobile_package_version_is_semver():
    """版本号必须是 x.y.z，否则 gradle 推导 versionCode 会异常。"""
    data = json.loads((MOBILE_DIR / "package.json").read_text(encoding="utf-8"))
    version = str(data.get("version") or "")
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"版本号不合语义化规范: {version!r}"
