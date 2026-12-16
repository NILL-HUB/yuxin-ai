"""计算机控制工具。

⚠️ 能力归属（重要）：本工具真正的执行端是**桌面客户端**（本机 bridge + cua-driver
定向控制）。Web 端**不能操作用户本机**；服务端的 `llmops-computer-worker` 只提供
**容器内 xvfb 虚拟桌面**，且默认不启动（compose profile: local-workers）。

因此未安装桌面端时，本工具返回**诚实的「不可用」**并引导安装桌面端，不做静默降级。
该工具按高风险审批门处理，默认不会自动放行。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..worker_client import annotate_desktop_unavailable, call_host_worker


logger = logging.getLogger(__name__)


class ComputerActionInput(BaseModel):
    """计算机操作输入。"""

    target: str = Field(
        default="desktop",
        description=(
            "控制目标：desktop（默认，用户电脑）| android（连接的安卓手机/模拟器）"
            "| android:<serial>（多设备时指定序列号）。"
        ),
    )
    annotate: bool = Field(
        default=False,
        description=(
            "capture/screenshot 时是否在截图上叠加元素编号（Set-of-Mark）。"
            "开启后可直接看图选号再 click(element_index=N)。"
        ),
    )
    actions: list[dict[str, Any]] = Field(
        ...,
        description=(
            "动作序列，每项为 {action, ...}。"
            "【前台坐标动作】move/click 需 x/y 坐标；scroll 需 amount（正负控制方向）；"
            "type 需 text（可选 clear=true 先清空输入框、press_enter=true 输入后回车提交）；"
            "press 需 key；hotkey 需 keys 列表；screenshot 无必需参数。"
            "【cua 观察】capture：返回目标窗口可访问性元素树"
            "（tree_markdown / elements，每项含 element_index 供后续寻址）；"
            "参数 include_accessibility_tree / include_screenshot（默认均 true），"
            "可附 pid 或 window_id 绑定窗口；capture 只返回元素树，不回传截图。"
            "【cua 元素寻址】click/double_click/right_click/set_value/type/press/scroll "
            "可带 element_index 或 element_token（来自 capture 结果）按元素定位，"
            "带元素参数时 click 类动作不需要 x/y；set_value 需 value。"
            "【cua 应用管理】list_apps / list_windows / launch_app"
            "（launch_app 需 name/path/aumid/bundle_id 之一）。"
            "【cua 条件等待】wait_for：condition=text_exists/element_exists/window_exists 配 text"
            "（目标文本/元素名/窗口标题片段），可选 timeout(1-60 秒，默认 20) 与 interval(0.2-2 秒)，"
            "元素类条件需先有 pid 或 window_id；命中回执 matched=true 与 matched_state。"
            "【cua 批量操作】multi_select：targets=[{element_index|element_token|{x,y}}]（≤20 项）"
            "逐项点击，返回逐项回执 items/selected_count/partial（单项失败不中断）；"
            "press_ctrl 仅 pyautogui 后端支持（cua 的 press_key 无按住语义）。"
            "multi_edit：targets=[{…定位字段…, text}]（≤20 项）逐项填写，可选 clear=true。"
            "【cua 窗口控制】focus_window 需 pid（可附 window_id）把窗口置前；"
            "resize_window 需 pid+window_id 与至少一个 x/y/width/height（缺省字段自动取当前值）。"
            "【cua 拖拽】drag：需 from_x/from_y/to_x/to_y 坐标（可附 pid/window_id 定位窗口；"
            "元素拖拽暂不支持）。"
            "【行为语义】cua 动作由桌面端 cua-driver 后台执行，不抢焦点、不移动真实鼠标；"
            "回执含 verified/effect/escalation/delivery（delivery.mode=background|foreground），"
            "据此判断执行效果，仅当动作被结构化拒绝（escalation）时才升级为前台坐标方式；"
            "回执 backend 字段标明实际执行后端，auto 模式下 cua 不可用时共享动作可能自动回退前台执行。"
            "【截图回传】screenshot 动作仅当 return_base64=true 时回传截图"
            "（默认不回传，节省流量与配额）。"
            "【ui_* 快速路径（本机 UIA，仅 Windows）】需要比 cua 逐动作调用更快时优先用："
            "ui_observe 采集目标窗口的可访问性文本流（返回 stream_text，每行 `[id] Role \"name\" @x,y,wxh interactive`；"
            "可用 hwnd/pid/window_id/title 指定窗口，缺省当前前台窗口；include_stream/refresh 可选）；"
            "ui_click / ui_set_value 按控件 name（可附 role 区分重名）绑定目标，"
            "ui_set_value 需 text；均支持 dry_run=true 只校验不执行；"
            "ui_execute_plan 用 steps=[{action:\"ui_click|ui_set_value\",name,role?,text?}] 或"
            " plan=行级 NDJSON 字符串（每行一个动作 JSON）顺序执行，支持 dry_run/stop_on_error/refresh_after，"
            "执行后默认回传 post_observe 最新文本流；"
            "ui_screenshot_change 对比该窗口上一帧，仅返回 changed/bbox/roi_fraction（threshold 0-255，默认 12）。"
            "ui_* 动作走本机 UIA 后台快速路径（不抢焦点、不移动真实鼠标；执行前校验控件身份与位置，"
            "缓存过期会自动重观测重试一次；连续重复相同动作会触发循环熔断 code=loop_detected）。"
            "ui_* 动作必须单独成批，不能与其它动作混排。"
        ),
    )


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _call_worker(payload: dict[str, Any]) -> dict[str, Any]:
    return call_host_worker(
        payload,
        purpose="/control",
        error_prefix="调用计算机控制失败",
        static_url_env="COMPUTER_CONTROL_URL",
        static_token_env="COMPUTER_CONTROL_TOKEN",
        unavailable_error=(
            "无法操作你的电脑：当前账号没有可用的在线桌面设备。"
            "「操作本机」只能由桌面客户端完成——请安装并登录桌面端、保持其在线；"
            "Web 端不操作用户本机（服务端仅提供容器内虚拟桌面通道，且默认不启用）。"
        ),
    )


def _persist_screenshot(base64_str: str, requester: str) -> str:
    """截图落存储并返回稳定 URL（FileCenterService 权威入口）。失败抛错交调用方兜底。"""
    import base64 as b64lib
    import uuid

    content = b64lib.b64decode(base64_str, validate=True)
    filename = f"computer_control_{uuid.uuid4().hex}.png"
    if requester:
        from app.http.module import injector
        from internal.service.file_center_service import FileCenterService

        return injector.get(FileCenterService).save_generated_asset(
            requester,
            filename=filename,
            content=content,
            folder="generated-images",
        )["url"]
    from app.http.module import injector
    from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

    return injector.get(RuntimeStorageProxy).upload_bytes_without_record(
        filename=filename,
        content=content,
        folder="generated-images",
    )


def _replace_screenshot(result: dict[str, Any], requester: str) -> dict[str, Any]:
    """把 worker 回传的 base64 截图替换为存储 URL。

    base64 绝不进工具结果（会撑爆 token）；存储失败时标注 screenshot_saved=false，
    元素树/动作回执等主干字段不受影响。
    """
    if not isinstance(result, dict):
        return result
    base64_str = str(result.pop("screenshot_base64", "") or "")
    if not base64_str:
        return result
    try:
        url = _persist_screenshot(base64_str, requester)
    except Exception:
        logger.warning("截图落存储失败", exc_info=True)
        result["screenshot_saved"] = False
        return result
    result["screenshot_saved"] = True
    result["screenshot_url"] = url
    result["screenshot"] = f"![screenshot]({url})"
    return result


class ComputerActionTool(BaseTool):
    """在用户授权的本机执行屏幕/鼠标/键盘操作。"""

    name: str = "computer_action"
    description: str = (
        "在用户授权的主机执行 GUI 控制，遵循「观察-行动」循环。"
        "**target** 指定控制目标：desktop（默认，用户电脑）| android（连接的安卓手机/模拟器）| android:<serial>（多设备时指定序列号）。"
        "桌面端先用 capture 获取目标窗口可访问性元素树（tree_markdown，含 element_index），"
        "再按 element_index 元素寻址执行 click/set_value/type 等动作"
        "（cua 后台执行，不抢焦点、不移动真实鼠标）；"
        "回执 verified/effect/escalation 用于判断执行效果，"
        "仅当被结构化拒绝时才升级前台坐标方式。"
        "也支持前台坐标动作（move/click/scroll/type/press/hotkey/screenshot）"
        "与应用管理（list_apps/list_windows/launch_app）。"
        "**前台输入需要用户授权**：会抢焦点/移动真实鼠标的动作（pyautogui 后端）"
        "要求用户已在桌面客户端「设置 → 桌面客户端 → 电脑接管」开启接管，"
        "否则返回 code=needs_takeover——此时应**告诉用户去开启**（并说明会显示操作状态条），"
        "不要改用别的工具绕过。接管开启期间桌面顶部会显示操作状态条与光标轨迹。"
        "**安卓（target=android）**：capture 返回 uiautomator 元素树与截图，"
        "动作支持 tap/click/swipe/scroll/type/set_value/press(back/home/recents/enter...)/"
        "launch_app(package)/list_apps/current_app/wait_for；元素寻址用 element_index。"
        "**视觉模式**：capture/screenshot 传 annotate=true 时，截图会叠加元素编号"
        "（Set-of-Mark），可直接看图选号再 click(element_index=N)，不必自己算坐标。"
        "注意：安卓文本输入经 adb 仅支持 ASCII，中文需 P1 原生 agent 或 ADBKeyboard。"
        "复杂交互已支持：wait_for 等待界面条件（等窗口/元素出现再操作，替代盲目等待）；"
        "多选/批量填写（multi_select/multi_edit，逐项回执，单项失败不中断）；"
        "focus_window/resize_window 窗口置前与缩放（先 list_windows 取 pid/window_id）；"
        "type 的 clear/press_enter 便捷参数。"
        "**ui_* 快速路径（Windows 本机 UIA）**：ui_observe 取结构化文本流，"
        "ui_click/ui_set_value 按 role+name 直接执行，ui_execute_plan 批量顺序执行（steps 或 NDJSON 行级计划），"
        "ui_screenshot_change 变化门控截屏；不抢焦点、不移动真实鼠标，支持 dry_run 与循环熔断，"
        "ui_* 必须单独成批不能与其它动作混排。"
        "⚠️ 文件治理禁令：不得用本工具删除、修改文件或执行命令（包括打开资源管理器删除、"
        "往终端窗口输入命令等）——文件操作一律走 os_file_task / os_recycle_bin / os_terminal"
        "（有写前快照与回收站治理、可回滚），本工具仅用于没有命令行等价物的 GUI 操作；"
        "GUI 操作没有快照兜底，破坏不可恢复。"
        "⚠️ 桌面目标需要账号有在线桌面设备；安卓目标需要执行端可访问 adb 且设备已开启调试"
        "（产品形态由手机原生 agent 承接，两者皆无时返回不可用）。"
    )
    args_schema: type[BaseModel] = ComputerActionInput
    requester: str = ""
    device_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        payload = {
            "actions": list(kwargs.get("actions") or []),
            "requester": _normalize_text(self.requester or kwargs.get("requester")),
            "device_id": _normalize_text(kwargs.get("device_id") or self.device_id),
            # 控制目标：desktop（默认）| android | android:<serial>
            # 透传到 worker，由 gui_drivers 的 driver 注册表按平台分发
            "target": _normalize_text(kwargs.get("target")) or "desktop",
            "annotate": bool(kwargs.get("annotate")),
        }
        result = _replace_screenshot(_call_worker(payload), str(payload["requester"]))
        result = annotate_desktop_unavailable(result)
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def computer_action(**kwargs: Any) -> BaseTool:
    """工厂函数：返回计算机控制工具。"""
    return ComputerActionTool(
        requester=_normalize_text(kwargs.get("requester")),
        device_id=_normalize_text(kwargs.get("device_id")),
    )
