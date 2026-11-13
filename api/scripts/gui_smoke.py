"""GUI 控制底座端到端冒烟（需要一台在线 Android 设备或模拟器）。

覆盖：设备发现 → 截图 → 元素树 + 元素标注 → 元素寻址点击 → 页面变化断言。

用法（宿主机，需 adb 在 PATH 或设置 ADB_PATH）：
  python api/scripts/gui_smoke.py
  python api/scripts/gui_smoke.py --serial emulator-5554 --keep

退出码：0 通过；1 断言失败（打印失败步骤）。
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gui_drivers import AdbDriver  # noqa: E402

SETTINGS_PACKAGE = "com.android.settings"
SETTINGS_ACTIVITY_ENTRY_TEXTS = ("Network & internet", "网络和互联网")
NETWORK_PAGE_TEXTS = ("Internet", "Networks available", "SIMs", "WLAN", "网络")


def _assert(condition: bool, step: str, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"[{step}] {detail or '断言失败'}")


def run(serial: str = "") -> dict:
    target = f"android:{serial}" if serial else "android"
    driver = AdbDriver()
    steps: dict = {"target": target}

    devices = driver.list_devices()
    steps["devices"] = devices
    _assert(bool(devices), "list_devices", "没有在线设备；请启动模拟器或连接手机并开启 USB 调试")

    # 1) 截图
    shot = driver.execute([{"action": "screenshot"}], target=target)
    _assert(bool(shot.get("ok")), "screenshot", str(shot.get("error") or ""))
    png_b64 = shot.get("screenshot_base64") or ""
    _assert(len(png_b64) > 1000, "screenshot_bytes", f"截图过小：{len(png_b64)}")
    steps["screenshot"] = {"serial": shot.get("serial"), "bytes": len(png_b64) * 3 // 4}

    # 2) 打开设置，抓元素树 + 标注截图
    launch = driver.execute(
        [{"action": "launch_app", "package": SETTINGS_PACKAGE}], target=target
    )
    _assert(bool(launch.get("ok")), "launch_app", str(launch.get("error") or ""))
    time.sleep(1.5)

    capture = driver.execute([{"action": "capture", "annotate": True}], target=target)
    _assert(bool(capture.get("ok")), "capture", str(capture.get("error") or ""))
    result = (capture.get("results") or [{}])[0]
    elements = result.get("elements") or []
    _assert(len(elements) >= 5, "capture_elements", f"元素过少：{len(elements)}")
    _assert(bool(result.get("annotated")), "capture_annotate", "截图未标注")
    steps["capture"] = {
        "elements": len(elements),
        "clickable": sum(1 for item in elements if item.get("clickable")),
        "current_package": result.get("app_name"),
    }
    annotated_png = base64.b64decode(capture.get("screenshot_base64") or "")
    out_path = os.path.join(tempfile.gettempdir(), "gui_smoke_annotated.png")
    with open(out_path, "wb") as handle:
        handle.write(annotated_png)
    steps["annotated_screenshot"] = out_path

    # 3) 元素寻址点击：优先点 "Network & internet"（含祖先命中）
    entry_index = None
    for item in elements:
        haystack = f"{item.get('text') or ''} {item.get('content_desc') or ''}"
        if any(text in haystack for text in SETTINGS_ACTIVITY_ENTRY_TEXTS):
            entry_index = item.get("element_index")
            break
    _assert(entry_index is not None, "find_entry", "设置页未找到网络入口元素")

    tap = driver.execute([{"action": "tap", "element_index": entry_index}], target=target)
    _assert(bool(tap.get("ok")), "tap", str(tap.get("error") or ""))
    steps["tap"] = (tap.get("results") or [{}])[0]
    time.sleep(1.5)

    # 4) 断言页面变化
    after = driver.execute([{"action": "capture"}], target=target)
    _assert(bool(after.get("ok")), "capture_after", str(after.get("error") or ""))
    after_elements = (after.get("results") or [{}])[0].get("elements") or []
    texts = [str(item.get("text") or "") for item in after_elements if item.get("text")]
    joined = " ".join(texts)
    _assert(
        any(token in joined for token in NETWORK_PAGE_TEXTS),
        "page_changed",
        f"点击后页面未出现网络页特征文本；visible={texts[:8]}",
    )
    steps["after"] = {"elements": len(after_elements), "texts": texts[:8]}

    # 5) 回到桌面（不污染下一次运行）
    try:
        driver.execute([{"action": "press", "key": "home"}], target=target)
    except Exception:
        pass

    steps["result"] = "PASS"
    return steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GUI 控制底座端到端冒烟")
    parser.add_argument("--serial", default="", help="指定设备序列号（默认第一个在线设备）")
    args = parser.parse_args(argv)
    try:
        steps = run(serial=args.serial)
    except AssertionError as exc:
        print(f"FAIL {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR {type(exc).__name__}: {exc}")
        return 1
    print("STEPS", steps)
    print("GUI SMOKE PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
