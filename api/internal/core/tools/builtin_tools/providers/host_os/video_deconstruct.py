"""参考视频逆向拆解工具（rea-video CLI，设备端执行）。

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

from ..worker_client import call_host_worker

logger = logging.getLogger(__name__)

_INSTALL_HINT = (
    "设备上未安装 rea-video。请先在桌面端终端执行一次：\n"
    "  pip install \"rea-video[ocr]\"\n"
    "（需要 Python ≥3.10 与 ffmpeg；首次运行会自动下载约 216MB 音轨分离模型）\n"
    "然后重试。"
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
        default=False,
        description=(
            "是否启用平台视觉模型做画面判定。默认关：从公共 AI 配置的 vision_analyze "
            "取模型时，若当前视觉模型较慢（单次画面判定 >1 分钟），多镜头会超过设备端 "
            "300 秒执行上限而超时；确认 vision_analyze 已绑定快速视觉模型后再开启，"
            "可显著提升实拍/AI 判定准确率"
        ),
    )
    max_vlm_shots: int = Field(
        default=4,
        description="最多让 VLM 看多少个镜头（默认 4；镜头多时先看最不确定的，其余用确定性统计，控制耗时）",
    )
    moments: bool = Field(
        default=False,
        description="是否额外找特殊时刻（魔术揭秘/反转/高潮；多花 3-5 次 VLM 调用，默认关）",
    )
    packaging: bool = Field(
        default=False,
        description="是否解析包装层（逐句字幕时间轴/花字/贴纸；OCR 较慢，默认关；需要字幕样式时再开）",
    )
    timeout_seconds: int = Field(
        default=280,
        description=(
            "拆解超时秒数。设备端单次执行硬上限 300 秒，工具内层用 280 秒兜底；"
            "超过该时长会返回可读超时错误（提示关 VLM / 降镜头数 / 切片），"
            "长视频请先切片再逐段拆"
        ),
    )


def _build_command(
    *, video: str, run_dir: str, lang: str, vlm_env: dict[str, str] | None = None,
    max_vlm_shots: int = 12, moments: bool = False, packaging: bool = False,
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
        vlm_arg = f" --vlm --max-vlm-shots {max(1, min(int(max_vlm_shots or 4), 60))}"
        if not moments:
            vlm_arg += " --no-moments"
    else:
        vlm_arg = ""
    # 设备 worker 的 /exec 硬上限 300s：外层再包 240s，超时给可读错误而不是被 worker 杀掉
    packaging_arg = "" if packaging else " --no-packaging"
    decompose_line = (
        f"timeout 280 rea-video{vlm_flag} decompose {input_arg} -o . --lang {lang_value}{vlm_arg}{packaging_arg}"
        ' > decompose.log 2>&1'
        ' || { rc=$?; echo __REA_FAILED__; tail -n 20 decompose.log;'
        ' if [ "$rc" = "124" ]; then echo __REA_TIMEOUT__; fi; exit 4; }'
    )
    # 设备 worker 的 PATH 通常不含用户级 Python Scripts（pip --user 安装位置）：
    # 幂等注入常见目录，避免「明明装了却报未安装」。
    path_probe = "\n".join(
        [
            'for d in "$HOME/AppData/Roaming/Python/Python313/Scripts" '
            '"$HOME/AppData/Roaming/Python/Python312/Scripts" '
            '"/c/Python313/Scripts" "$HOME/.local/bin" "$HOME/bin"; do',
            '  if [ -d "$d" ]; then case ":$PATH:" in *":$d:"*) ;; *) PATH="$d:$PATH";; esac; fi',
            "done",
            "export PATH",
        ]
    )
    script = "\n".join(
        [
            "set -e",
            path_probe,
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

    返回 ``{REA_VLM_BASE_URL, REA_VLM_API_KEY, REA_VLM_MODEL}``；任一项缺失返回空
    dict（拆解继续跑，结果里会标注「未开 VLM」）。
    """
    try:
        from app.http.module import injector
        from pkg.sqlalchemy import SQLAlchemy

        from internal.model.model_pool_entity import ModelPoolConfig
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
            db.session.query(ModelPoolConfig)
            .filter(
                ModelPoolConfig.model_name == model,
                ModelPoolConfig.status == "active",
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
        "在用户桌面端执行（需已安装 rea-video CLI）；返回拆片包 VIDEO.md 摘要与报告目录。"
        "只做拆解、不出片；复刻仍用 video_finish 等创作工具。"
    )
    args_schema: type[BaseModel] = VideoDeconstructInput
    requester: str = ""
    device_id: str = ""

    def _run(self, **kwargs: Any) -> str:
        video = str(kwargs.get("video") or "").strip()
        if not video:
            return json.dumps({"ok": False, "error": "video 不能为空"}, ensure_ascii=False)
        try:
            timeout_seconds = int(kwargs.get("timeout_seconds") or 280)
        except (TypeError, ValueError):
            timeout_seconds = 280
        # 设备 worker /exec 硬上限 300s：这里超过 290 没有意义，只会让外层白等
        timeout_seconds = max(60, min(timeout_seconds, 290))

        run_id = uuid4().hex[:12]
        run_dir = f"/yujianwo-rea/{run_id}"
        display_dir = f"$HOME/yujianwo-rea/{run_id}"
        use_vlm = kwargs.get("use_vlm")
        # 默认关：当前 vision_analyze 模型较慢，多镜头 VLM 判定会超过设备端 300s 上限
        use_vlm = False if use_vlm is None else bool(use_vlm)
        vlm_env = _resolve_vlm_env() if use_vlm else {}
        script, note = _build_command(
            video=video,
            run_dir=run_dir,
            lang=str(kwargs.get("lang") or "zh"),
            vlm_env=vlm_env or None,
            max_vlm_shots=int(kwargs.get("max_vlm_shots") or 12),
            moments=bool(kwargs.get("moments")),
            packaging=bool(kwargs.get("packaging")),
        )

        payload = {
            "command": script,
            "shell": "gitbash",
            "timeout_seconds": timeout_seconds,
            "requester": self.requester or str(kwargs.get("requester") or ""),
            "device_id": self.device_id or str(kwargs.get("device_id") or ""),
        }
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
            result: dict[str, Any] = {
                "ok": False,
                "error": (
                    "拆解超时（设备端单次执行上限约 280 秒）" if timed_out
                    else "rea-video 拆解失败，请查看日志"
                ),
                "detail": detail.replace("__REA_TIMEOUT__", "").strip()[:1500],
                "out_dir": display_dir,
            }
            if timed_out:
                result["hint"] = (
                    "可缩短耗时的做法：① use_vlm=false 只用像素统计（52 秒视频约 2 分钟，"
                    "但实拍/AI 判定准确率下降）；② 换更快的视觉模型（公共 AI 配置的 "
                    "vision_analyze，当前模型单次调用可能超过 1 分钟）；③ 降低 "
                    "max_vlm_shots；④ 长视频先切片再逐段拆。"
                )
            return json.dumps(result, ensure_ascii=False)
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
