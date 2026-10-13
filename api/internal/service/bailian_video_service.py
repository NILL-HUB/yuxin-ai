"""百炼（通义万相）AI 视频生成服务：经 `bl video` CLI 出片并存入成品库。

**异步两段式（2026-10-13 改造）**——第三方调用的长等待不再绑住任何线程：

1. `submit_task`（秒级）：`bl video generate --async` 只提交、拿 task_id，**不等待出片**；
2. `query_task`（秒级）：`bl video task get --task-id` 查状态；
3. `download_task`（分钟级，但只在已确认成功后才调用）：`bl video download --task-id` 取件。

等待由 Celery beat 周期任务承担（见 `internal/task/bailian_video_tasks.poll_ai_video_jobs`）：
每次轮询只做一次秒级查询，worker 不会被 25~55 分钟的排队/生成时间绑死
（旧实现 `bl video generate --download` 同步轮询，实测峰值排队约 25 分钟）。

设计要点：
- **复用百炼 CLI 而非直连 HTTP**：CLI 已封装鉴权、异步任务查询与文件下载；
  系统侧只需注入 `DASHSCOPE_API_KEY`（统一凭证入口，DB 加密凭证优先、env 兜底）。
- **产物入库走既有的 `store_render_output`**：与渲染/剪辑链路同一条成品库路径，
  对话内成片预览（artifact 回填）因此天然可用。
- 失败不重试（重试会重复提交、重复计费），错误消息面向用户可直接展示。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from injector import inject

logger = logging.getLogger(__name__)

# 各阶段硬超时（秒）——异步化后每个阶段都很短，超时只需覆盖网络往返：
# - 提交/查询：百炼是异步任务接口，提交与查状态都是秒级；
# - 下载：产物几十 MB，给 15 分钟足够（超时即判失败，不再无限等待）。
_SUBMIT_TIMEOUT_SEC = 180
_QUERY_TIMEOUT_SEC = 120
_DOWNLOAD_TIMEOUT_SEC = 900
# 产物体积下限：小于 1KB 基本可判定为「空壳产物」（与剪辑链路同一判定口径）
_MIN_OUTPUT_BYTES = 1024
# 裸状态码 → 可读说明（用户可见文案，避免只看到 UNKNOWN 这类字样）
_STATUS_READABLE = {
    "UNKNOWN": "任务在百炼侧不存在或状态未知（可能已过期）",
    "FAILED": "百炼侧任务失败",
    "CANCELED": "任务已取消",
    "CANCELLED": "任务已取消",
}
# CLI stdout 可能混着日志行与多行/嵌套 JSON：按**括号深度扫描**提取第一个完整对象
# （历史缺陷：用 r"\{.*?\}" 且漏了 DOTALL，跨行 JSON 匹配不上 → 状态永远判成 unknown → 永不下载）

# 默认模型：万相 2.7 文生视频（720P 约 0.6 元/秒，性价比档）
_DEFAULT_MODEL = "wan2.7-t2v"


class BailianVideoError(RuntimeError):
    """百炼视频生成失败。消息面向用户可直接展示，不进重试。"""


@inject
@dataclass
class BailianVideoService:
    """百炼视频生成服务（对话内工具/Celery 任务共用）。"""

    def _resolve_api_key(self) -> str:
        """解析百炼 API key（统一凭证入口：DB 加密凭证优先，env 兜底）。"""
        from internal.service.tool_credential_resolver import get_tool_credential

        return get_tool_credential("DASHSCOPE_API_KEY", "BAILIAN_API_KEY")

    @staticmethod
    def _extract_task_id(stdout: str) -> str:
        """从 `bl` 的输出中提取 task_id（用于错误提示与日志定位）；缺失返回空串。"""
        for match in re.finditer(r"\{.*?\}", stdout or "", flags=re.DOTALL):
            try:
                payload = json.loads(match.group(0))
            except (ValueError, TypeError):
                continue
            task_id = str(payload.get("task_id") or "").strip()
            if task_id:
                return task_id
        return ""

    # ── 异步两段式：提交 / 查询 / 下载 ──────────────────────────────────────

    def _build_submit_command(
        self, *, prompt, model, duration, resolution, ratio, image_url
    ) -> list[str]:
        """构造**只提交不等待**的 CLI 命令（`--async` + JSON 输出）。"""
        cmd = [
            "bl", "video", "generate",
            "--prompt", str(prompt),
            "--async",
            "--output", "json",
            "--timeout", str(_SUBMIT_TIMEOUT_SEC),
        ]
        if str(model or "").strip():
            cmd += ["--model", str(model).strip()]
        if int(duration or 0) > 0:
            cmd += ["--duration", str(int(duration))]
        if str(resolution or "").strip():
            cmd += ["--resolution", str(resolution).strip().upper()]
        if str(ratio or "").strip():
            cmd += ["--ratio", str(ratio).strip()]
        if str(image_url or "").strip():
            cmd += ["--image", str(image_url).strip()]
        return cmd

    def submit_task(
        self,
        *,
        prompt: str,
        model: str = "",
        duration: int = 0,
        resolution: str = "",
        ratio: str = "",
        image_url: str = "",
    ) -> dict:
        """提交生成任务并**立即返回** task_id（秒级，不等待出片）。

        参数校验失败或提交失败抛 `BailianVideoError`（业务失败，调用方不应重试——
        重试会重复提交、重复计费）。
        """
        prompt = str(prompt or "").strip()
        if not prompt:
            raise BailianVideoError("视频描述（prompt）不能为空")

        api_key = self._resolve_api_key()
        if not api_key:
            raise BailianVideoError(
                "未配置百炼凭证（DASHSCOPE_API_KEY），请在管理后台「内置工具-凭证」中配置"
            )

        cmd = self._build_submit_command(
            prompt=prompt, model=model, duration=duration,
            resolution=resolution, ratio=ratio, image_url=image_url,
        )
        env = {**os.environ, "DASHSCOPE_API_KEY": api_key, "NO_COLOR": "1"}
        logger.info(
            "百炼视频提交 model=%s duration=%s resolution=%s",
            model or _DEFAULT_MODEL, duration or "默认", resolution or "默认",
        )
        proc = self._run_cli(cmd, env=env, timeout=_SUBMIT_TIMEOUT_SEC, action="提交")
        task_id = self._extract_task_id(proc.stdout or "")
        if not task_id:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            tail = " ".join(detail[-3:])[:300] if detail else ""
            raise BailianVideoError(f"视频任务提交失败：{tail or 'CLI 未返回任务 id'}")
        return {"task_id": task_id, "model": str(model or _DEFAULT_MODEL)}

    def query_task(self, task_id: str) -> dict:
        """查询任务状态：``{status, raw, video_url, message}``（秒级）。

        status 归一到 ``pending`` / ``running`` / ``succeeded`` / ``failed`` / ``unknown``。
        """
        task_id = str(task_id or "").strip()
        if not task_id:
            raise BailianVideoError("缺少任务 id，无法查询状态")
        api_key = self._resolve_api_key()
        if not api_key:
            raise BailianVideoError("未配置百炼凭证（DASHSCOPE_API_KEY）")

        cmd = [
            "bl", "video", "task", "get",
            "--task-id", task_id,
            "--output", "json",
            "--timeout", str(_QUERY_TIMEOUT_SEC),
        ]
        env = {**os.environ, "DASHSCOPE_API_KEY": api_key, "NO_COLOR": "1"}
        proc = self._run_cli(cmd, env=env, timeout=_QUERY_TIMEOUT_SEC, action="查询")
        payload = self._extract_json(proc.stdout or "")
        return {
            "status": self._normalize_status(payload),
            "video_url": self._extract_video_url(payload),
            "message": self._extract_message(payload),
            "raw": payload,
        }

    def download_task(self, task_id: str, dest: str | Path) -> Path:
        """按 task_id 下载已完成产物（仅在 `query_task` 报 succeeded 后调用）。"""
        task_id = str(task_id or "").strip()
        api_key = self._resolve_api_key()
        if not api_key:
            raise BailianVideoError("未配置百炼凭证（DASHSCOPE_API_KEY）")
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "bl", "video", "download",
            "--task-id", task_id,
            # 实测：下载用 `--out`（`--output` 是全局的格式开关，传它会报
            # "Missing required flag: --out"——接口臆造只能靠真机调用发现）
            "--out", str(target),
            "--timeout", str(_DOWNLOAD_TIMEOUT_SEC),
        ]
        env = {**os.environ, "DASHSCOPE_API_KEY": api_key, "NO_COLOR": "1"}
        self._run_cli(cmd, env=env, timeout=_DOWNLOAD_TIMEOUT_SEC, action="下载")
        if not target.is_file() or target.stat().st_size < _MIN_OUTPUT_BYTES:
            raise BailianVideoError("视频下载失败：产物缺失或为空文件")
        return target

    def store_video(self, *, account, video_path: str | Path, name: str = "") -> dict:
        """把已下载的产物写入成品库，返回 {document_id, knowledge_base_id, name, artifact}。"""
        from app.http.module import injector
        from internal.service.knowledge_base_service import KnowledgeBaseService

        kb_service = injector.get(KnowledgeBaseService)
        document = kb_service.store_render_output(
            account=account,
            video_path=str(video_path),
            name=str(name or "").strip() or "百炼生成视频",
        )
        result = {
            "document_id": str(document.id),
            "knowledge_base_id": str(document.knowledge_base_id),
            "name": document.name,
        }
        artifact = kb_service.build_output_artifact(document)
        if artifact:
            result["artifact"] = artifact
        return result

    # ── CLI 调用与解析助手（单一权威，勿在别处另写一份） ─────────────────────

    @staticmethod
    def _run_cli(cmd: list[str], *, env: dict, timeout: int, action: str):
        """执行 `bl` 子进程；失败转成可读的 `BailianVideoError`。

        每次调用都是**短任务**（提交/查询秒级；下载分钟级且已确认成功）——异步化后
        不再存在「一个 worker 被排队等待绑住 25~55 分钟」的情况。
        """
        try:
            proc = subprocess.run(
                cmd, capture_output=True, timeout=timeout, env=env,
                text=True, encoding="utf-8", errors="replace",
            )
        except FileNotFoundError as exc:
            raise BailianVideoError(
                "百炼 CLI（bl）不可用：当前环境未安装 bailian-cli，请检查镜像构建"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise BailianVideoError(
                f"百炼{action}超时（>{timeout // 60} 分钟），请稍后重试"
            ) from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            tail = " ".join(detail[-3:])[:300] if detail else ""
            raise BailianVideoError(f"百炼{action}失败：{tail or 'CLI 返回非零退出码'}")
        return proc

    @staticmethod
    def _extract_json(stdout: str) -> dict:
        """从 CLI 的 stdout 里取第一个**完整** JSON 对象；取不到返回空 dict。

        实现要点（2026-10-13 实测踩坑）：必须用**括号深度扫描**而不是正则——
        真实返回是多行 JSON（`{
  "task_id": ...
}`），用花括号正则（且漏 DOTALL）
        就跨不了行；且百炼成功结果含嵌套对象，非贪婪匹配会在内层 `}` 提前截断。
        两者都会让状态永远判成 unknown（→ 永不下载），是最隐蔽的一类失效。
        """
        text = stdout or ""
        quote = chr(34)
        backslash = chr(92)
        for start, char in enumerate(text):
            if char != "{":
                continue
            depth = 0
            in_string = False
            escaped = False
            for index in range(start, len(text)):
                current = text[index]
                if in_string:
                    if escaped:
                        escaped = False
                    elif current == backslash:
                        escaped = True
                    elif current == quote:
                        in_string = False
                    continue
                if current == quote:
                    in_string = True
                elif current == "{":
                    depth += 1
                elif current == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            payload = json.loads(text[start : index + 1])
                        except (ValueError, TypeError):
                            break
                        if isinstance(payload, dict):
                            return payload
                        break
        return {}

    @classmethod
    def _normalize_status(cls, payload: dict) -> str:
        """把百炼的任务状态归一到 5 个值；未知一律 unknown（调用方按未完成处理）。"""
        raw = str(
            (payload or {}).get("task_status") or (payload or {}).get("status") or ""
        ).strip().upper()
        if raw in {"PENDING", "QUEUED", "SUBMITTED"}:
            return "pending"
        if raw in {"RUNNING", "PROCESSING"}:
            return "running"
        if raw in {"SUCCEEDED", "SUCCESS", "COMPLETED", "DONE"}:
            return "succeeded"
        if raw in {"FAILED", "CANCELED", "CANCELLED", "ERROR", "UNKNOWN"}:
            return "failed"
        return "unknown"

    @staticmethod
    def _extract_video_url(payload: dict) -> str:
        """取产物地址（百炼结果结构随模型略有差异，按已知键逐个找）。"""
        for key in ("video_url", "videoUrl", "url", "output_url", "result_url"):
            value = str((payload or {}).get(key) or "").strip()
            if value.startswith("http"):
                return value
        output = (payload or {}).get("output") or {}
        if isinstance(output, dict):
            for key in ("video_url", "videoUrl", "url"):
                value = str(output.get(key) or "").strip()
                if value.startswith("http"):
                    return value
        return ""

    @staticmethod
    def _extract_message(payload: dict) -> str:
        """取可读的失败原因（message / error / code 优先，裸状态码转成中文说明）。

        裸状态码直出对用户没有意义（实测：不存在的任务返回 `task_status: UNKNOWN`，
        原样透传用户只会看到 "UNKNOWN"），故映射成可读句子。
        """
        for key in ("message", "error", "code"):
            value = str((payload or {}).get(key) or "").strip()
            if value:
                return value[:300]
        raw = str((payload or {}).get("task_status") or "").strip()
        if not raw:
            return ""
        return _STATUS_READABLE.get(raw.upper(), raw)[:300]
