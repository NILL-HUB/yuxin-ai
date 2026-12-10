"""参考视频逆向拆解工具（rea-video CLI，设备端执行，默认后台任务）。

用途
----
对标账号 / 参考视频的**逐镜头制作方式反解**：镜头切分、实拍/AI/3D/代码判定、
相机与调光、字幕时间轴、音效与卡拍、以及按目标模型排的复刻方案。与
`video_analyze`（多帧描述）互补：后者看「画面里有什么」，本工具看「这条片子
是怎么做出来的、怎么复刻」。

为什么在设备端跑
----------------
rea-video 依赖 ffmpeg + onnxruntime + 首次下载约 216MB 音轨分离模型；放服务端
容器会显著增重并抢 CPU。用户电脑本就承担渲染类重任务（与 `video_finish` 同
一策略）。设备未安装时返回可读安装指引，不静默失败。

执行模式：请求时长 ≠ 任务时长
-----------------------------
开 VLM 逐镜判定 + 包装层 OCR 后，一条几十秒的视频也要十几分钟，远超单次
HTTP 请求的 300 秒上限。因此**默认走设备后台任务**（`/exec_background`）：

1. 先做秒级预检（rea-video / ffmpeg 是否可用），环境不满足直接给安装指引；
2. 启动后台任务，立即返回 `task_id`；进度/终态由 Agent 侧 watcher 回投
   （工具卡显示增量输出，超过软预算提示「可停止」，用户停止本轮会 kill 任务）；
3. 本轮结束后完成的任务结果仍保留 30 分钟，可用 `os_terminal(task_id=...)` 查询。

前台模式（`background=false`）保留给短素材/快速试跑，内层超时被钳到请求上限内。

输出
----
- `VIDEO.md` 前 4000 字符（Agent 分层读格式，卡片+概览，约 2k token）；
- 设备侧输出目录（含 report.html/report.md、breakdown.json、storyboard.jpg、
  packaging/ 字幕包、stems/ 分离音轨）。
"""

from __future__ import annotations

import json
import logging
import shlex
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ..host_background_job import (
    clamp_foreground_timeout,
    clamp_job_timeout,
    resolve_device_timeouts,
    start_background_job,
)
from ..worker_client import call_host_worker

logger = logging.getLogger(__name__)

_INSTALL_HINT = (
    "设备上未安装 rea-video。请先在桌面端终端执行一次：\n"
    "  pip install \"rea-video[ocr]\"\n"
    "（需要 Python ≥3.10 与 ffmpeg；首次运行会自动下载约 216MB 音轨分离模型）\n"
    "然后重试。"
)

_FFMPEG_HINT = (
    "设备上找不到 ffmpeg/ffprobe（rea-video 的硬依赖）。\n"
    "桌面端自带 render-runtime 的 ffmpeg：请把 desktop/vendor/render-runtime 下的 "
    "ffmpeg.exe 与 ffprobe.exe 复制到一个在 PATH 里的目录（或加入 PATH）后重试。"
)

# 设备 worker 的 PATH 通常不含用户级 Python Scripts（pip --user 安装位置）：
# 幂等注入常见目录，避免「明明装了却报未安装」。
_PATH_PROBE = "\n".join(
    [
        'for d in "$HOME/AppData/Roaming/Python/Python313/Scripts" '
        '"$HOME/AppData/Roaming/Python/Python312/Scripts" '
        '"/c/Python313/Scripts" "$HOME/.local/bin" "$HOME/bin"; do',
        '  if [ -d "$d" ]; then case ":$PATH:" in *":$d:"*) ;; *) PATH="$d:$PATH";; esac; fi',
        "done",
        "export PATH",
    ]
)

# 秒级预检：环境不满足时不要在后台浪费十几分钟才报错
_PRECHECK_SCRIPT = "\n".join(
    [
        "set -e",
        _PATH_PROBE,
        "command -v rea-video >/dev/null 2>&1 || { echo __REA_VIDEO_MISSING__; exit 3; }",
        "command -v ffmpeg >/dev/null 2>&1 || { echo __FFMPEG_MISSING__; exit 3; }",
        "echo __REA_READY__",
    ]
)


class VideoDeconstructInput(BaseModel):
    video: str = Field(
        ...,
        description=(
            "参考视频：http(s) URL，或设备本机可访问的文件路径。"
            "知识库素材请先通过 file_center/os_file_task 落到设备后再传路径。"
        ),
    )
    lang: str = Field(default="zh", description="报告语言：zh / en")
    use_vlm: bool = Field(
        default=True,
        description=(
            "是否用平台视觉模型逐镜判定画面来源。默认开（精度优先）：模型取公共 AI 配置的 "
            "vision_analyze（qwen 系列），未配置时自动降级为像素统计，不中断拆解"
        ),
    )
    max_vlm_shots: int = Field(
        default=12,
        description="最多让 VLM 看多少个镜头（默认 12；镜头多于该值时先看最不确定的，其余用确定性统计）",
    )
    moments: bool = Field(
        default=False,
        description="是否额外找特殊时刻（魔术揭秘/反转/高潮；多花 3-5 次 VLM 调用，默认关）",
    )
    whole: bool = Field(
        default=False,
        description=(
            "是否额外做「整片」视觉判定（镜头间衔接/整体节奏）。默认关：该判定把整段视频发给"
            "视觉模型，当前 qwen 兼容模式对视频片段返回 400，失败后要等重试；逐镜判定已覆盖"
            "制作方式，需要整片结论时再开"
        ),
    )
    packaging: bool = Field(
        default=True,
        description=(
            "是否解析包装层（逐句字幕时间轴/花字/贴纸）。默认开（精度优先）：OCR 较慢，"
            "但字幕时间是拆解结论的一部分；只要节奏与画面时设 false 可省一次 OCR"
        ),
    )
    background: bool = Field(
        default=True,
        description=(
            "是否作为设备后台任务执行。默认 true：拆解含 VLM/OCR 常超过单次请求的 300 秒上限，"
            "后台任务立即返回 task_id，进度与最终结果由系统回投；只有短素材快速试跑才设 false"
        ),
    )
    timeout_seconds: int = Field(
        default=3600,
        description=(
            "任务时长上限（秒）。后台默认 1 小时，最长到设备任务硬天花板（4 小时）；"
            "前台模式会被钳到请求上限（290 秒）"
        ),
    )


def _build_command(
    *,
    video: str,
    run_dir: str,
    lang: str,
    vlm_env: dict[str, str] | None = None,
    max_vlm_shots: int = 12,
    moments: bool = False,
    packaging: bool = True,
    whole: bool = False,
    job_timeout: int = 3600,
) -> tuple[str, str]:
    """构造设备端执行脚本，返回 (script, 输入说明)。纯函数便于单测。"""
    lang_value = "en" if str(lang or "").strip().lower() == "en" else "zh"
    # $HOME 必须留在引号外（shlex.quote 会把 $HOME 当字面量，导致建出名为 "$HOME" 的目录）
    quoted_dir = '"$HOME"' + shlex.quote(run_dir)
    is_url = video.lower().startswith(("http://", "https://"))
    if is_url:
        quoted_url = shlex.quote(video)
        # 统一先 cd 到 $DIR 再全用相对路径：MSYS 下 "/绝对路径" 会被映射到 Git 安装目录
        # （rea-video 报 C:\Program Files\Git\...\input.mp4 不存在），相对路径无此问题。
        input_arg = "input.mp4"
        prep = f'curl -L --fail --silent --show-error --retry 2 -o input.mp4 {quoted_url}'
        note = "url"
    else:
        input_arg = shlex.quote(video)
        prep = ":"
        note = "path"
    vlm_lines: list[str] = []
    vlm_flag = ""
    if vlm_env:
        import base64 as _b64

        payload = "\n".join(f"{k}={v}" for k, v in vlm_env.items()) + "\n"
        encoded = _b64.b64encode(payload.encode("utf-8")).decode("ascii")
        # key 不进命令行明文：base64 后写入临时 env 文件，进程退出即删（trap）
        vlm_lines = [
            f"REA_ENV_B64={shlex.quote(encoded)}",
            'printf %s "$REA_ENV_B64" | base64 -d > .rea_env',
            "chmod 600 .rea_env",
            "trap 'rm -f .rea_env' EXIT",
        ]
        vlm_flag = " --env-file .rea_env"
        vlm_arg = f" --vlm --max-vlm-shots {max(1, min(int(max_vlm_shots or 12), 60))}"
        if not moments:
            vlm_arg += " --no-moments"
    else:
        vlm_arg = ""
    # 内层 timeout 是「任务预算」：后台模式由 host_background_job 钳到硬天花板内，
    # 前台模式调用方已钳到请求上限（290s）。超时给可读标记而不是让 worker 静默杀进程。
    packaging_arg = "" if packaging else " --no-packaging"
    # 整片判定（whole）把整段视频发给视觉模型：qwen 兼容模式对视频片段返回 400，
    # 默认关掉避免无谓的编码 + 重试等待（逐镜判定已覆盖制作方式）。
    whole_arg = "" if whole else " --no-whole"
    job_timeout = max(60, int(job_timeout or 3600))
    decompose_line = (
        f"timeout {job_timeout} rea-video{vlm_flag} decompose {input_arg} -o . --lang {lang_value}{vlm_arg}{packaging_arg}{whole_arg}"
        ' > decompose.log 2>&1'
        ' || { rc=$?; echo __REA_FAILED__; tail -n 20 decompose.log;'
        ' if [ "$rc" = "124" ]; then echo __REA_TIMEOUT__; fi; exit 4; }'
    )
    script = "\n".join(
        [
            "set -e",
            _PATH_PROBE,
            f"DIR={quoted_dir}",
            'mkdir -p "$DIR"',
            'cd "$DIR"',
            "command -v rea-video >/dev/null 2>&1 || { echo __REA_VIDEO_MISSING__; exit 3; }",
            *vlm_lines,
            prep,
            decompose_line,
            "head -c 4000 VIDEO.md",
        ]
    )
    return script, note


def _resolve_vlm_env() -> dict[str, str]:
    """从公共 AI 配置的 ``vision_analyze`` 取视觉模型 + 模型池真实 key。

    ``get_feature_model`` 返回的实例只带掩码/空 key，真实 key 必须按
    provider+model 从 ``model_key_config`` 解密（与
    ``LanguageModelService._try_load_key_overrides_for_config`` 同一权威链）。

    返回 ``{REA_VLM_BASE_URL, REA_VLM_API_KEY, REA_VLM_MODEL, REA_VLM_MEDIA,
    REA_VLM_TIMEOUT}``；任一项关键项缺失返回空 dict（拆解继续跑，结果里会标注
    「未开 VLM」）。
    """
    try:
        from app.http.module import injector
        from pkg.sqlalchemy import SQLAlchemy

        from internal.model.resource_pool_entity import ResourcePoolConfig
        from internal.service.admin_model_pool_service import decrypt_key_value
        from internal.service.language_model_service import LanguageModelService
        from internal.service.runtime_model_pool_service import RuntimeModelPoolService

        llm = LanguageModelService.get_feature_model("vision_analyze")
        base = str(getattr(llm, "openai_api_base", "") or "").strip()
        model = str(getattr(llm, "model_name", "") or "").strip()
        if not (base and model):
            return {}
        db = injector.get(SQLAlchemy)
        record = (
            db.session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.model_name == model,
                ResourcePoolConfig.status == "active",
            )
            .first()
        )
        if record is None:
            return {}
        key_row = RuntimeModelPoolService(db=db).select_key(record.id)
        if key_row is None:
            return {}
        api_key = str(decrypt_key_value(key_row.key_value_encrypted) or "").strip()
        if not api_key:
            return {}
        return {
            "REA_VLM_BASE_URL": base,
            "REA_VLM_API_KEY": api_key,
            "REA_VLM_MODEL": model,
            # 只发关键帧（每个镜头取首帧/中间拼图/尾帧三张 jpeg）：
            # - rea-video 默认把视频片段按 `image_url` 发，qwen 直接 400
            #   「The image format is illegal」；
            # - 改成 video_url 后 qwen 单镜 10 分钟仍未返回（实测 600s 超时被杀）。
            # 关键帧单次判定实测 33–37s 稳定返回，且判定依据（构图/光线/质感/文字）
            # 已足够区分实拍与 AI；运动信息由确定性统计（光流/节奏）补齐。
            "REA_VLM_MEDIA": "frames",
            "REA_VLM_TIMEOUT": "180",
        }
    except Exception:  # noqa: BLE001 - 未配置 VLM 不应阻断拆解
        logger.warning("读取 vision_analyze 模型/密钥失败，本次拆解不使用 VLM", exc_info=True)
    return {}


class VideoDeconstructTool(BaseTool):
    name: str = "video_deconstruct"
    description: str = (
        "逆向拆解一条参考视频是怎么做出来的（逐镜头）：镜头切分、实拍/AI/3D/代码判定、"
        "相机与打光、字幕时间轴与样式、音效与卡拍、以及可执行的复刻方案。"
        "用户给出对标视频/参考视频，问「这条怎么做的 / 是不是 AI / 怎么复刻 / 做一条同款」时用它。"
        "在用户桌面端执行（需已安装 rea-video CLI），默认后台任务：立即返回 task_id，"
        "拆解完成后结果自动回投（带 VIDEO.md 摘要与报告目录）。"
        "只做拆解、不出片；复刻仍用 video_finish 等创作工具。"
    )
    args_schema: type[BaseModel] = VideoDeconstructInput
    requester: str = ""
    device_id: str = ""

    def _payload_identity(self, kwargs: dict[str, Any]) -> dict[str, str]:
        return {
            "requester": self.requester or str(kwargs.get("requester") or ""),
            "device_id": self.device_id or str(kwargs.get("device_id") or ""),
        }

    def _run(self, **kwargs: Any) -> str:
        video = str(kwargs.get("video") or "").strip()
        if not video:
            return json.dumps({"ok": False, "error": "video 不能为空"}, ensure_ascii=False)

        background = kwargs.get("background")
        background = True if background is None else bool(background)
        device_timeouts = resolve_device_timeouts()
        if background:
            # 任务预算上限以 admin runtime_limits 为权威（env 只是 worker 侧最后防线）
            timeout_seconds = clamp_job_timeout(
                kwargs.get("timeout_seconds"),
                default=3600,
                ceiling=device_timeouts["device_background_max_timeout_seconds"],
            )
        else:
            # 前台：请求上限 300s，留 10s 收尾余量给可读超时输出
            timeout_seconds = clamp_foreground_timeout(
                kwargs.get("timeout_seconds"), default=280, cap=290
            )

        use_vlm = kwargs.get("use_vlm")
        use_vlm = True if use_vlm is None else bool(use_vlm)
        vlm_env = _resolve_vlm_env() if use_vlm else {}

        run_id = uuid4().hex[:12]
        run_dir = f"/yujianwo-rea/{run_id}"
        display_dir = f"$HOME/yujianwo-rea/{run_id}"
        script, note = _build_command(
            video=video,
            run_dir=run_dir,
            lang=str(kwargs.get("lang") or "zh"),
            vlm_env=vlm_env or None,
            max_vlm_shots=int(kwargs.get("max_vlm_shots") or 12),
            moments=bool(kwargs.get("moments")),
            packaging=True if kwargs.get("packaging") is None else bool(kwargs.get("packaging")),
            whole=bool(kwargs.get("whole")),
            # 内层比外层任务预算少 60s：让 rea-video 先超时并输出可读标记 + 日志尾巴，
            # 而不是被 worker 的外层超时直接杀进程（那样拿不到任何失败细节）
            job_timeout=max(60, timeout_seconds - 60),
        )
        identity = self._payload_identity(kwargs)
        payload = {
            "command": script,
            "shell": "gitbash",
            "timeout_seconds": timeout_seconds,
            # 后台任务预算（worker 用它，而不是自己 env 的默认 4h）
            "job_timeout_seconds": timeout_seconds,
            **identity,
        }

        # 后台模式：先秒级预检环境，再启动长任务（请求与任务时长解耦）
        if background:
            precheck = call_host_worker(
                {**identity, "command": _PRECHECK_SCRIPT, "shell": "gitbash", "timeout_seconds": 30},
                purpose="/exec",
                error_prefix="预检拆解环境失败",
                timeout=60,
            )
            pre_stdout = str(precheck.get("stdout") or "")
            if "__REA_VIDEO_MISSING__" in pre_stdout:
                return json.dumps(
                    {"ok": False, "error": _INSTALL_HINT, "needs_install": True},
                    ensure_ascii=False,
                )
            if "__FFMPEG_MISSING__" in pre_stdout:
                return json.dumps(
                    {"ok": False, "error": _FFMPEG_HINT, "needs_ffmpeg": True},
                    ensure_ascii=False,
                )
            started = start_background_job(payload, error_prefix="启动视频拆解任务失败")
            if not (isinstance(started, dict) and started.get("ok")):
                return json.dumps(
                    {
                        "ok": False,
                        "error": str((started or {}).get("error") or "启动后台拆解失败")[:300],
                        "detail": str((started or {}).get("detail") or "")[:600],
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "ok": True,
                    "background": True,
                    "task_id": str(started.get("task_id") or ""),
                    "status": str(started.get("status") or "running"),
                    "out_dir": display_dir,
                    "vlm": bool(vlm_env),
                    "packaging": True,
                    "hint": (
                        "拆解已作为设备后台任务启动（VLM 逐镜判定 + 字幕包装层，"
                        "通常需要数分钟到十几分钟）。进度与最终 VIDEO.md 摘要会自动回投；"
                        "本轮结束后完成的任务可用 os_terminal(task_id=...) 查询结果。"
                        "用户要停止时直接停止本轮，设备任务会被一并终止。"
                    ),
                },
                ensure_ascii=False,
            )

        # 前台模式：短素材/快速试跑（超时已被钳到请求上限内）
        try:
            result = call_host_worker(
                payload,
                purpose="/exec",
                error_prefix="拆解参考视频失败",
                timeout=max(90, timeout_seconds + 60),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("video_deconstruct 调用设备失败", exc_info=True)
            return json.dumps(
                {"ok": False, "error": f"调用桌面端失败：{exc}"}, ensure_ascii=False
            )

        stdout = str(result.get("stdout") or "")
        exit_code = result.get("exit_code")
        if "__REA_VIDEO_MISSING__" in stdout:
            return json.dumps(
                {"ok": False, "error": _INSTALL_HINT, "needs_install": True},
                ensure_ascii=False,
            )
        if "__REA_FAILED__" in stdout:
            detail = stdout.split("__REA_FAILED__", 1)[-1].strip()
            timed_out = "__REA_TIMEOUT__" in detail
            failure: dict[str, Any] = {
                "ok": False,
                "error": (
                    "拆解超时（当前走前台请求，上限约 290 秒）" if timed_out
                    else "rea-video 拆解失败，请查看日志"
                ),
                "detail": detail.replace("__REA_TIMEOUT__", "").strip()[:1500],
                "out_dir": display_dir,
            }
            if timed_out:
                failure["hint"] = (
                    "前台请求有 290 秒上限；长任务请改用默认的 background=true（设备后台任务，"
                    "上限 4 小时），或缩短素材/减少 max_vlm_shots。"
                )
            return json.dumps(failure, ensure_ascii=False)
        if not result.get("ok") or (exit_code not in (None, 0)):
            return json.dumps(
                {
                    "ok": False,
                    "error": str(result.get("error") or "拆解未完成")[:300],
                    "detail": stdout[-800:],
                    "out_dir": display_dir,
                },
                ensure_ascii=False,
            )

        text = stdout.strip()
        return json.dumps(
            {
                "ok": True,
                "background": False,
                "input_kind": note,
                "out_dir": display_dir,
                "video_md": text[:4000],
                "truncated": len(text) >= 4000,
            },
            ensure_ascii=False,
        )

    async def _arun(self, **kwargs: Any) -> str:
        return self._run(**kwargs)


def video_deconstruct(**kwargs: Any) -> BaseTool:
    # 工作流 ToolNode 以 account_id 注入调用方身份（见 _bind_account_for_builtin_tool），
    # 而本工具的设备通道用 requester 解析设备：这里把 account_id 作为 requester 兜底，
    # 保证「工作流节点调用」与「Agent 直接调用」都能找到设备。
    requester = str(kwargs.get("requester") or kwargs.get("account_id") or "")
    return VideoDeconstructTool(
        requester=requester,
        device_id=str(kwargs.get("device_id") or ""),
    )
