"""批量视频素材分析工具（一次调用分析多段知识库素材）。

背景
----
视频创作任务里，模型此前逐段调用 ``video_analyze``：每段一次工具往返 + 一条长
结果进入上下文。2026-11-22 实测一次 30 秒成片任务里 9 段素材 = 9 轮 LLM + 9 条
长观察，整任务 105 万 token。本工具把「批量分析」收成一次调用：

- 对每个素材并行抽帧 + 多帧视觉分析（复用 ``VideoAnalyzeTool``，不重复实现）；
- 只回**结构化短摘要**（时长/时间轴/画面分析截断），供模型一次性生成剪辑方案；
- 单项失败不拖垮整批（``failed`` 单独列出，模型可跳过或单独重试）。

参数上限（防一次分析过多把上下文重新撑爆）：素材 ≤ 12 段、每段帧数 2–8。
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from internal.core.tools.builtin_tools.providers.vision_tools.video_analyze import (
    VideoAnalyzeTool,
)

logger = logging.getLogger(__name__)

_MAX_ITEMS = 12
_MAX_ANALYSIS_CHARS = 1000


class VideoBatchAnalyzeInput(BaseModel):
    document_ids: list[str] = Field(
        ...,
        description=(
            "知识库视频素材的 document_id 列表（最多 12 个）。"
            "可先用 list_knowledge_base_documents 取准确 id。"
        ),
    )
    frame_count: int = Field(
        default=4,
        description="每个视频抽取的帧数（2–8，默认 4；成片审阅可调高）",
    )
    concurrency: int = Field(default=3, description="并行分析的素材数（1–5，默认 3）")
    prompt: str = Field(
        default="",
        description="统一附加要求（例如「重点描述是否竖屏、画面主体、可用的字幕文字」）",
    )


def _parse_analysis(raw: str) -> dict[str, Any]:
    """把 video_analyze 的 JSON 字符串解析为 dict；解析失败时原样保留文本。"""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {"ok": False, "error": str(raw or "")[:300]}


class VideoBatchAnalyzeTool(BaseTool):
    name: str = "video_batch_analyze"
    description: str = (
        "批量分析多段视频素材（一次调用，最多 12 段）：并行抽帧并让多模态模型逐段理解，"
        "返回每段的时长、时间轴与**画面要点/字幕文字摘要**。"
        "用于「先看清所有素材再决定怎么剪」：比逐段调用 video_analyze 少很多往返。"
        "document_ids 传知识库素材的 document_id（先用 list_knowledge_base_documents 取）。"
        "单项失败会在 failed 里列出，不影响其他素材。"
    )
    args_schema: type[BaseModel] = VideoBatchAnalyzeInput

    def _run(
        self,
        document_ids: list[str],
        frame_count: int = 4,
        concurrency: int = 3,
        prompt: str = "",
        **kwargs: Any,
    ) -> str:
        ids: list[str] = []
        for item in document_ids or []:
            value = str(item or "").strip()
            if value and value not in ids:
                ids.append(value)
        if not ids:
            return json.dumps({"ok": False, "error": "document_ids 不能为空"}, ensure_ascii=False)
        if len(ids) > _MAX_ITEMS:
            return json.dumps(
                {
                    "ok": False,
                    "error": (
                        f"一次最多分析 {_MAX_ITEMS} 段素材（收到 {len(ids)} 段）。"
                        "请先按主题筛选，或分批调用。"
                    ),
                },
                ensure_ascii=False,
            )

        frames = max(2, min(int(frame_count or 4), 8))
        workers = max(1, min(int(concurrency or 3), 5))
        user_prompt = str(prompt or "").strip()
        base_prompt = (
            "请按以下结构简要回答（不要长篇）：\n"
            "1) 画面：主体/场景/动作，是否竖屏；\n"
            "2) 文字：画面中出现的字幕/招牌/书法，逐字抄录，看不清就写「模糊」；\n"
            "3) 可用性：是否适合作为短视频素材（光线/清晰度/有无杂物）。\n"
        )
        if user_prompt:
            base_prompt += f"附加要求：{user_prompt}\n"

        analyze_tool = VideoAnalyzeTool()
        items: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        def _analyze(doc_id: str) -> dict[str, Any]:
            raw = analyze_tool._run(  # noqa: SLF001 - 复用同一工具的下载/抽帧/视觉链路
                video_url=doc_id,
                prompt=base_prompt,
                frame_count=frames,
            )
            parsed = _parse_analysis(raw)
            if not parsed.get("ok"):
                return {
                    "document_id": doc_id,
                    "ok": False,
                    "error": str(parsed.get("error") or "分析失败")[:300],
                }
            analysis = str(parsed.get("analysis") or "").strip()
            if len(analysis) > _MAX_ANALYSIS_CHARS:
                analysis = analysis[:_MAX_ANALYSIS_CHARS] + "…（已截断）"
            return {
                "document_id": doc_id,
                "ok": True,
                "frame_count": parsed.get("frame_count"),
                "duration_sec": parsed.get("duration_sec"),
                "timeline": parsed.get("timeline"),
                "analysis": analysis,
            }

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_analyze, doc_id): doc_id for doc_id in ids}
            for future in as_completed(futures):
                doc_id = futures[future]
                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("批量视频分析单项失败 doc=%s", doc_id, exc_info=True)
                    result = {"document_id": doc_id, "ok": False, "error": str(exc)[:300]}
                if result.get("ok"):
                    items.append(result)
                else:
                    failed.append(result)

        # 稳定顺序：按传入顺序输出（并行完成顺序不稳定，模型按顺序理解更稳）
        order = {doc_id: idx for idx, doc_id in enumerate(ids)}
        items.sort(key=lambda item: order.get(str(item.get("document_id")), 999))
        failed.sort(key=lambda item: order.get(str(item.get("document_id")), 999))

        return json.dumps(
            {
                "ok": True,
                "count": len(items),
                "failed_count": len(failed),
                "items": items,
                "failed": failed,
            },
            ensure_ascii=False,
        )

    async def _arun(
        self,
        document_ids: list[str],
        frame_count: int = 4,
        concurrency: int = 3,
        prompt: str = "",
        **kwargs: Any,
    ) -> str:
        return self._run(
            document_ids=document_ids,
            frame_count=frame_count,
            concurrency=concurrency,
            prompt=prompt,
            **kwargs,
        )


def video_batch_analyze(**kwargs: Any) -> BaseTool:
    return VideoBatchAnalyzeTool()
