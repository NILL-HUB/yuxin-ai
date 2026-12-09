"""video_style_learn 工具（风格学习：分享链接 / 参考素材 → 剪辑风格画像）。

需求（用户原话）：「当用户有需求，要小钰去学习自己账号视频的剪辑风格，或者对标账号的
剪辑风格的时候，用户给出分享链接，小钰可以自己去学习目标账号的剪辑风格和内容风格，
然后根据用户提供的主题主动完成内容的创作」。

两层分工（与整条视频链路同一哲学：**能测的机器测，要理解的交模型**）：
1. **可测量（本工具，本机执行）**：节奏（切点密度/平均镜头长度）、画幅/帧率、时长、
   响度、抽帧——这些是确定性信号，也最决定「像不像那个账号」；
2. **要理解（入库后走既有 L2 解析）**：参考视频进「风格画像」库后自动做 ASR 转写 +
   视觉时间线，小钰据此归纳文案风格与结构（钩子/价值点/CTA）；字幕视觉样式可对抽帧
   用 vision_analyze 观察。

输入两种：`link`（分享链接或视频直链，best-effort 解析）或 `document_ids`（已在库素材）。
产物：`style_profile`（JSON + Markdown 文档）与参考素材一并存入「风格画像」库。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# 分享页里视频直链的常见特征（抖音/小红书/视频号/通用 og:video）。
# 捕获值可能是被 JSON/JS 转义过的 URL（`\u002F` 等），故按「引号内任意非引号串」捕获，
# 再交给 `_normalize_candidate_url` 归一——只有归一后确为 http(s) 的才采用。
_VIDEO_URL_PATTERNS = (
    re.compile(r'"(?:playAddr|play_addr|masterUrl|master_url|downloadAddr)"\s*:\s*"([^"]+)"'),
    re.compile(r'"(?:url_list|urlList|backupUrls)"\s*:\s*\[\s*"([^"]+)"'),
    re.compile(r'<meta[^>]+property="og:video(?::url)?"[^>]+content="([^"]+)"'),
    re.compile(r'<video[^>]+src="([^"]+)"'),
    re.compile(r'(https?://[^\s"\'<>\\]+\.mp4[^\s"\'<>\\]*)'),
)
_MAX_DOWNLOAD_BYTES = 120 * 1024 * 1024  # 单条参考视频上限（防误抓超大文件）
_SHARE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def _load_account(account_id: Any):
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService

    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        return injector.get(AccountService).get_account(UUID(normalized))
    except Exception:
        logger.warning("加载账号失败 account_id=%s", normalized, exc_info=True)
        return None


def _fetch_text(url: str, *, timeout: int = 20) -> str:
    """抓分享页 HTML（移动端 UA，跟随重定向）。"""
    from internal.lib.http_client import fetch_text

    text, _headers, _status = fetch_text(
        url,
        headers={"User-Agent": _SHARE_UA},
        timeout_total=timeout,
        max_bytes=5 * 1024 * 1024,
    )
    return text


def _normalize_candidate_url(raw: str, *, scheme: str = "https") -> str:
    """把分享页里捕获到的 URL 片段归一为可下载的直链。

    分享页的 URL 常被 JSON/JS 转义后再嵌进 HTML，实测（小红书 2026-10-14）为
    `"masterUrl":"http:\\u002F\\u002Fsns-video-qc.xhscdn.com\\u002F...mp4?sign=..."`——
    斜杠是 `\\u002F`、与号是 `\\u0026`，直接拿正则找 `https?://` 会**一条都匹配不到**
    （旧写法只做 `\\u0026`/`\\/` 替换，前提是正则先匹配上，顺序反了）。
    这里统一：任意 `\\uXXXX` → 对应字符；`\\/` → `/`；HTML 实体 `&amp;` → `&`；
    `//host/...` 补协议。
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    text = text.replace("\\/", "/").replace("&amp;", "&")
    if text.startswith("//"):
        text = f"{scheme}:{text}"
    if not text.lower().startswith(("http://", "https://")):
        return ""
    return text


def resolve_video_urls(link: str, *, limit: int = 5) -> list[str]:
    """从分享链接解析出视频直链（best-effort，纯函数便于单测）。

    - 直链（.mp4）直接返回；
    - 分享页：抓 HTML 后按常见特征提取（`playAddr` / `masterUrl` / `url_list` /
      `og:video` / `<video src>` / 裸 .mp4），捕获值经 `_normalize_candidate_url` 归一
      （处理 `\\u002F` 等转义；小红书等 SSR 页面即靠这一步命中）；
    - 抓不到时返回空列表——调用方给出可读提示（不要瞎猜链接）。
    """
    normalized = str(link or "").strip()
    if not normalized:
        return []
    if normalized.lower().split("?")[0].endswith(".mp4"):
        return [normalized]
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"}:
        return []
    try:
        html = _fetch_text(normalized)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.info("抓取分享页失败 link=%s: %s", normalized, exc)
        return []

    found: list[str] = []
    for pattern in _VIDEO_URL_PATTERNS:
        for match in pattern.finditer(html):
            candidate = _normalize_candidate_url(match.group(1), scheme=parsed.scheme)
            if not candidate or candidate in found:
                continue
            found.append(candidate)
            if len(found) >= limit:
                return found
    return found


def _download_bytes(url: str, *, timeout: int = 60) -> bytes:
    from internal.lib.http_client import fetch_bytes

    data, _headers, _status = fetch_bytes(
        url,
        headers={"User-Agent": _SHARE_UA},
        timeout_total=timeout,
        max_bytes=_MAX_DOWNLOAD_BYTES + 1,
    )
    if len(data) > _MAX_DOWNLOAD_BYTES:
        raise ValueError("参考视频超过 120MB 上限")
    return data


class VideoStyleLearnInput(BaseModel):
    """风格学习的输入模型。"""

    link: str = Field(
        "", description="分享链接（作品页/主页）或视频直链；与 links / document_ids 至少给一个"
    )
    links: str = Field(
        "",
        description=(
            "多个分享链接（逗号或换行分隔）；与 link 等价但可一次给多条"
            "（如 platform_my_works 返回的作品链接列表）"
        ),
    )
    document_ids: str = Field(
        "",
        description="已在库的参考素材（文件名或 UUID，多个用逗号分隔）；与 link 至少给一个",
    )
    knowledge_base_id: str = Field(
        "", description="document_ids 所在知识库（名称或 UUID）；用 link 时可留空"
    )
    target_knowledge_base_id: str = Field(
        "", description="参考素材与画像落哪个库（默认系统预置「风格画像」库）"
    )
    sample_count: int = Field(3, description="从链接抓取的参考视频条数（1~5，默认 3）")
    name: str = Field("", description="画像名称，可选")


class VideoStyleLearnTool(BaseTool):
    """学习目标账号/参考素材的剪辑风格：输出可复用的风格画像（节奏/画幅/响度/参考素材）。"""

    name: str = "video_style_learn"
    description: str = (
        "学习剪辑风格（**在你自己的电脑上做节奏分析**）：给一条分享链接或已在库的参考素材，"
        "产出「风格画像」——节奏（平均镜头长度/切点密度）、画幅/帧率、响度、参考素材清单，"
        "并把参考视频入库（自动转写与视觉解析）。"
        "**学习完成后会自动沉淀成一个「内容风格」技能**（返回 style_skill.loader_tool，"
        f"如 skill_prompt__style__xxx）——之后做这个风格时**加载那个技能即可**，"
        "不要重复调用本工具。"
        "给多条链接（links）可一次学多个作品（如自己账号的最近几条）。"
    )
    args_schema: type[BaseModel] = VideoStyleLearnInput
    account_id: str = ""
    message_id: str = ""
    conversation_id: str = ""

    def _run(
        self,
        link: str = "",
        links: str = "",
        document_ids: str = "",
        knowledge_base_id: str = "",
        target_knowledge_base_id: str = "",
        sample_count: int = 3,
        name: str = "",
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        account = _load_account(account_id)
        if account is None:
            return json.dumps(
                {"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False
            )

        from app.http.module import injector
        from internal.core.tools.builtin_tools.providers.video_render_tools.local_render_runner import (
            style_probe_on_local_device,
        )
        from internal.core.video.ffmpeg_style import (
            build_style_profile,
            render_style_profile_markdown,
        )
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.video_edit_service import VideoEditError, VideoEditService

        service = VideoEditService()
        kb_service = injector.get(KnowledgeBaseService)

        # 1) 目标库：默认「风格画像」库（mixed，可存画像文档与参考视频）
        try:
            if str(target_knowledge_base_id or "").strip():
                from uuid import UUID

                base = kb_service.get_user_content_base(
                    UUID(
                        str(
                            kb_service.resolve_knowledge_base_ref(
                                account, str(target_knowledge_base_id).strip()
                            )
                        )
                    ),
                    account,
                )
            else:
                base = kb_service.get_or_create_style_profile_base(account)
        except Exception as exc:  # noqa: BLE001
            logger.warning("解析风格画像库失败", exc_info=True)
            return json.dumps(
                {"ok": False, "error": f"风格画像库不可用：{exc}"}, ensure_ascii=False
            )

        # 2) 参考素材来源：链接（best-effort 抓取下载入库）或已在库素材
        reference_ids: list[str] = [
            item.strip() for item in str(document_ids or "").split(",") if item.strip()
        ]
        source_kb = str(knowledge_base_id or "").strip()
        imported: list[str] = []
        link_error = ""

        # 支持一次给多条链接：`links`（逗号/空白分隔）与 `link` 合并去重后逐条处理
        raw_links: list[str] = []
        if str(link or "").strip():
            raw_links.append(str(link).strip())
        for item in re.split(r"[,\s]+", str(links or "")):
            candidate = item.strip()
            if candidate and candidate not in raw_links:
                raw_links.append(candidate)
        per_link_limit = max(1, min(5, int(sample_count or 3)))
        if raw_links:
            resolved_urls: list[str] = []
            for one in raw_links:
                found = resolve_video_urls(one, limit=per_link_limit)
                if not found:
                    link_error = (
                        f"没能从链接解析出视频直链：{one}"
                        "（分享页需要登录态或结构变化）。可改用视频直链，"
                        "或先把参考视频下载进知识库再用 document_ids 传入。"
                    )
                    continue
                for url in found:
                    if url not in resolved_urls:
                        resolved_urls.append(url)
            for index, url in enumerate(resolved_urls, start=1):
                try:
                    content = _download_bytes(url)
                    stored = service.store_uploaded_bytes(
                        account=account,
                        base=base,
                        name=f"参考素材-{index}.mp4",
                        content=content,
                    )
                    imported.append(str(stored.get("document_id") or ""))
                except Exception as exc:  # noqa: BLE001 - 单条失败不阻断其它样本
                    logger.warning("参考视频下载/入库失败 url=%s: %s", url, exc)

        probe_documents = reference_ids or [i for i in imported if i]
        if not probe_documents:
            return json.dumps(
                {
                    "ok": False,
                    "error": link_error or "没有可用的参考素材（请给 link 或 document_ids）",
                },
                ensure_ascii=False,
            )

        # 3) 本机逐条探测（切点节奏/画幅/响度/抽帧）
        try:
            style_payload = service.build_style_payload(
                account=account,
                knowledge_base_id=base.id if imported else source_kb or base.id,
                document_ids=probe_documents,
                link=(raw_links[0] if raw_links else ""),
            )
        except VideoEditError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

        samples: list[dict[str, Any]] = []
        frames_preview: list[dict[str, Any]] = []
        for item in style_payload["samples"]:
            probed = style_probe_on_local_device(
                style_payload={
                    "source": item["source"],
                    "frames": int(style_payload["frames"]),
                    "scene_threshold": float(style_payload["scene_threshold"]),
                },
                account_id=account_id,
            )
            if not probed.get("ok"):
                if probed.get("unavailable"):
                    return json.dumps(
                        {
                            "ok": False,
                            "error": (
                                f"{probed.get('error')}。风格探测要完整解码参考视频，"
                                "属重任务，默认只在你自己的电脑上执行；请打开桌面客户端后重试。"
                            ),
                        },
                        ensure_ascii=False,
                    )
                logger.warning("风格探测失败 doc=%s: %s", item.get("document_id"), probed.get("error"))
                continue
            metrics = dict(probed.get("metrics") or {})
            metrics["document_id"] = item.get("document_id") or ""
            metrics["name"] = item.get("name") or ""
            samples.append(metrics)
            for frame in (probed.get("frames") or [])[:1]:
                frames_preview.append(
                    {
                        "document_id": metrics["document_id"],
                        "time": frame.get("time"),
                        "mime": frame.get("mime"),
                        "content_base64": frame.get("content_base64"),
                    }
                )

        if not samples:
            return json.dumps(
                {"ok": False, "error": "参考素材风格探测全部失败（素材可能不是视频）"},
                ensure_ascii=False,
            )

        # 4) 归纳画像 + 落库（Markdown 文档，含 JSON 代码块便于程序化复用）
        profile = build_style_profile(
            source_link=str(link or "").strip(),
            samples=samples,
            reference_documents=[
                {"document_id": s.get("document_id"), "name": s.get("name")} for s in samples
            ],
        )
        markdown = render_style_profile_markdown(profile)
        profile_name = str(name or "").strip() or (
            f"风格画像-{profile['rhythm']['cut_density']}节奏-{profile['format']['aspect'] or '未知画幅'}"
        )
        try:
            stored_profile = service.store_uploaded_bytes(
                account=account,
                base=base,
                name=f"{profile_name}.md",
                content=markdown.encode("utf-8"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("风格画像落库失败", exc_info=True)
            return json.dumps(
                {
                    "ok": False,
                    "error": f"画像已生成但落库失败：{exc}",
                    "profile": profile,
                },
                ensure_ascii=False,
            )

        # 5) 沉淀为用户私有的「内容风格」技能（2026-12-09 核心改造）：
        #    风格不应每次重跑、也不该只留在画像文档里等模型每次读+自己换算。
        #    这里把它转成 prompt-only skill（硬参数已换算、结构模板成文），
        #    之后创作时一次 `skill_prompt__style__xxx` 加载即可照做。
        #    沉淀失败不影响本次学习结果（画像已落库），只在返回体里标记原因。
        style_skill: dict[str, Any] | None = None
        style_skill_error = ""
        try:
            from internal.service.video_style_skill_service import upsert_style_skill

            owner_name = ""
            for candidate in (name, profile.get("source"), (raw_links[0] if raw_links else "")):
                text = str(candidate or "").strip()
                if text:
                    owner_name = text[:40]
                    break
            style_skill = upsert_style_skill(
                account_id=account_id,
                profile=profile,
                owner_name=owner_name,
                source_link=str(link or "").strip() or (raw_links[0] if raw_links else ""),
            )
        except Exception as exc:  # noqa: BLE001 - 沉淀失败不阻断学习结果
            logger.warning("风格技能沉淀失败（画像已落库）", exc_info=True)
            style_skill_error = str(exc)

        message = (
            "风格画像已生成并存入库（参考视频同时入库，稍后自动完成转写与视觉解析，"
            "可据此归纳文案风格与结构）"
        )
        if style_skill:
            message += (
                f"。已沉淀为可复用的内容风格技能：{style_skill.get('loader_tool')}"
                "——以后做这个风格时**加载它即可**，不要重新学一遍"
            )

        payload: dict[str, Any] = {
            "ok": True,
            "profile_document_id": stored_profile.get("document_id"),
            "knowledge_base_id": str(base.id),
            "profile": profile,
            "reference_document_ids": [s.get("document_id") for s in samples],
            "frame_preview": frames_preview[:2],
            "link_error": link_error,
            "message": message,
        }
        if style_skill:
            payload["style_skill"] = style_skill
        if style_skill_error:
            payload["style_skill_error"] = style_skill_error

        return json.dumps(payload, ensure_ascii=False)


def video_style_learn(**kwargs: Any) -> BaseTool:
    """工厂函数：返回风格学习工具（account_id 必须显式透传）。"""
    return VideoStyleLearnTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )
