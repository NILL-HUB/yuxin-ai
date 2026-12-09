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
from urllib.parse import quote, unquote, urlparse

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
# 桌面 UA：主页/笔记页要带登录态 cookie 抓取（cookie 由桌面端上报），UA 与会话保持一致
# 才不会被平台当成「换了设备」而回登录墙/风控页（2026-12-10 实测）。
_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)
# 主页链接形态：`/user/profile/<24 位 id>`；短链走 xhslink 域名（需先解析 redirectPath）
_PROFILE_URL_RE = re.compile(r"/user/profile/([0-9a-fA-F]{24})")
_PROFILE_SHORT_HOSTS = ("xhslink.com", "xhslink.cn")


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


def _fetch_text(url: str, *, timeout: int = 20, cookie_header: str = "") -> str:
    """抓分享页 HTML（跟随重定向）。

    `cookie_header` 非空时改用**桌面 UA**：带桌面端上报的登录态抓主页/笔记页，
    UA 必须与生成 cookie 的会话一致，否则平台按「换设备」处理（登录墙/风控页）。
    """
    from internal.lib.http_client import fetch_text

    headers = {"User-Agent": _DESKTOP_UA if cookie_header else _SHARE_UA}
    if cookie_header:
        headers["Cookie"] = cookie_header
    text, _headers, _status = fetch_text(
        url,
        headers=headers,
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


def _load_platform_cookie_header(account_id: str, platform: str = "xhs") -> str:
    """取账号已上报的平台登录态 cookie（**唯一权威：platform_session**）。

    主页/笔记页对未登录访问只给登录墙或公开片段，拿不到「已发布作品列表」；
    带登录态是「去某账号学习」这条链路的硬前提（2026-12-10 @钰安 实测）。
    没有登录态时返回空串——调用方按匿名 best-effort 继续，最终由解析结果为空
    提示用户「先扫码登录」。

    **必须经 injector 取 service**（2026-12-10 实测缺陷）：`PlatformSessionService()`
    直接构造时 `self.db is None`，`get_storage_state` 读 `self.db.session` 抛
    AttributeError → 被吞掉 → cookie 恒为空 → 工具在 agent 里永远报「拿不到登录态」，
    而同一份密文手工解密却完全可用。工具层的服务依赖统一走 `app.http.module.injector`
    （与本文件取 `KnowledgeBaseService` 的方式一致）。
    """
    normalized = str(account_id or "").strip()
    if not normalized:
        return ""
    try:
        from app.http.module import injector
        from internal.service.platform_session_service import PlatformSessionService

        service = injector.get(PlatformSessionService)
        state = service.get_storage_state(account_id=normalized, platform=platform)
    except Exception:  # noqa: BLE001 - 登录态不可用不阻断工具（降级为匿名抓取）
        logger.warning(
            "读取平台登录态失败 account=%s platform=%s", normalized, platform, exc_info=True
        )
        return ""
    return _build_cookie_header_from_state(state)


def _build_cookie_header_from_state(state: Any) -> str:
    """storage_state（cookies + origins）→ 仅小红书域的 `name=value; ...` 头。

    只带 `.xiaohongshu.com` / `www` / `creator` 域（按后缀匹配）；空值/损坏项跳过。
    """
    cookies = (state or {}).get("cookies") if isinstance(state, dict) else None
    parts = []
    for cookie in cookies or []:
        if not isinstance(cookie, dict):
            continue
        if "xiaohongshu" not in str(cookie.get("domain") or ""):
            continue
        name = str(cookie.get("name") or "").strip()
        if not name:
            continue
        parts.append(f"{name}={cookie.get('value') or ''}")
    return "; ".join(parts)


def _cookie_header_for_link(link: str, account_id: str) -> str:
    """按链接域名决定带哪家登录态（当前仅小红书接入平台登录）。"""
    host = (urlparse(str(link or "")).hostname or "").lower()
    is_xhs = "xiaohongshu.com" in host or any(
        host == h or host.endswith("." + h) for h in _PROFILE_SHORT_HOSTS
    )
    if not is_xhs:
        return ""
    return _load_platform_cookie_header(account_id, "xhs")


def resolve_profile_owner_name(link: str, *, cookie_header: str = "") -> str:
    """解析账号主页/短链对应的**账号昵称**（用于风格技能归属）。

    只抓一次链接：短链会先解 `redirectPath` 拿到主页，再读 SSR 昵称；
    任何失败都返回空串（调用方回退到链接派生，不阻断学习）。
    """
    normalized = str(link or "").strip()
    if not normalized:
        return ""
    try:
        html = _fetch_text(normalized, cookie_header=cookie_header)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.info("解析账号昵称时抓取失败 link=%s: %s", normalized, exc)
        return ""
    nickname = parse_profile_nickname(html)
    if nickname:
        return nickname
    user_id, token = extract_profile_target(html)
    if not user_id:
        return ""
    profile_url = f"https://www.xiaohongshu.com/user/profile/{user_id}"
    if token:
        profile_url += f"?xsec_token={quote(token, safe='')}&xsec_source=app_share"
    try:
        profile_html = _fetch_text(profile_url, cookie_header=cookie_header)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.info("解析账号昵称时抓取主页失败 user_id=%s: %s", user_id, exc)
        return ""
    return parse_profile_nickname(profile_html)


def resolve_video_urls(link: str, *, limit: int = 5, cookie_header: str = "") -> list[str]:
    """从分享链接解析出视频直链（best-effort，纯函数便于单测）。

    - 直链（.mp4）直接返回；
    - **账号主页链接/短链**（用户原话「去某账号学习风格」）：先解析出主页 user_id，
      再枚举已发布笔记并逐篇抓直链（见 `_resolve_profile_video_urls`）；
    - 其它分享页：抓 HTML 后按常见特征提取（`playAddr` / `masterUrl` / `url_list` /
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
        html = _fetch_text(normalized, cookie_header=cookie_header)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.info("抓取分享页失败 link=%s: %s", normalized, exc)
        return []
    # 主页判定（两条路径，都是用户原话「去某账号学习」的入口形态）：
    # ① 链接本身就是 /user/profile/<id>；
    # ② 短链落地页（登录页 redirectPath / OG 链接）指向某个账号主页。
    # 短链也可能指向单篇笔记——此时解析不到 profile，按原单页逻辑提取。
    user_id = ""
    token = ""
    direct = _PROFILE_URL_RE.search(normalized)
    if direct:
        user_id = direct.group(1)
        token_match = re.search(r"xsec_token=([^&\s]+)", normalized)
        token = unquote(token_match.group(1)) if token_match else ""
    else:
        user_id, token = extract_profile_target(html)
    if user_id:
        return _resolve_profile_video_urls(
            user_id=user_id,
            token=token,
            landing_html=html,
            limit=limit,
            cookie_header=cookie_header,
        )
    return _extract_video_urls(html, limit=limit, scheme=parsed.scheme)


def _extract_video_urls(html: str, *, limit: int, scheme: str = "https") -> list[str]:
    """从一段页面 HTML 里按特征提取视频直链（去重、限量）。"""
    found: list[str] = []
    for pattern in _VIDEO_URL_PATTERNS:
        for match in pattern.finditer(str(html or "")):
            candidate = _normalize_candidate_url(match.group(1), scheme=scheme)
            if not candidate or candidate in found:
                continue
            found.append(candidate)
            if len(found) >= limit:
                return found
    return found


def extract_profile_target(html: str) -> tuple[str, str]:
    """从短链跳转页/登录页 HTML 解析目标主页 `(user_id, xsec_token)`。

    实测（2026-12-10）：未登录访问 xhslink 短链会 302 到
    `/login?redirectPath=<urlencoded profile URL>&xsec_token=...`；登录态抓取时
    页面里也可能直接出现 profile 链接（OG/canonical）。解析不到返回 `("", "")`。
    """
    text = str(html or "")
    for match in re.finditer(r"redirectPath=([^&\"'\s>]+)", text):
        decoded = unquote(match.group(1))
        hit = _PROFILE_URL_RE.search(decoded)
        if hit:
            token_match = re.search(r"xsec_token=([^&\s]+)", decoded)
            return hit.group(1), unquote(token_match.group(1)) if token_match else ""
    hit = _PROFILE_URL_RE.search(text)
    if hit:
        token_match = re.search(r"xsec_token=([^&\"'\s]+)", text)
        return hit.group(1), unquote(token_match.group(1)) if token_match else ""
    return "", ""


def _load_initial_state(html: str) -> dict[str, Any] | None:
    """解析页面 SSR 的 `window.__INITIAL_STATE__`（解析失败返回 None）。

    用 `JSONDecoder.raw_decode` 而不是正则 `\\{.*?\\}`：后者会在第一个
    `}</script>` 处截断长 JSON（实测 121KB 笔记页解析失败）。SSR 里存在 JS 的
    `undefined`，先替换为 `null` 再解析。
    """
    text = str(html or "")
    marker = re.search(r"window\.__INITIAL_STATE__\s*=\s*", text)
    if not marker:
        return None
    payload = text[marker.end():].replace("undefined", "null")
    try:
        data, _end = json.JSONDecoder().raw_decode(payload)
    except (json.JSONDecodeError, ValueError) as exc:
        logger.info("SSR 解析失败（按空处理）: %s", exc)
        return None
    return data if isinstance(data, dict) else None


def parse_profile_nickname(html: str) -> str:
    """从主页 SSR 解析账号昵称（`user.userPageData.basicInfo.nickname`）。

    用于把风格技能归属到**真实账号名**（如「钰安」）而不是一段 URL：
    此前 owner_name 回退到链接，`derive_style_source_key` 会把 key 拼成
    `style__https_xhslink_com_...`，同一账号每换一次分享链接就多出一行技能。
    """
    data = _load_initial_state(html)
    user = data.get("user") if isinstance(data, dict) else None
    page = user.get("userPageData") if isinstance(user, dict) else None
    basic = page.get("basicInfo") if isinstance(page, dict) else None
    if not isinstance(basic, dict):
        return ""
    for key in ("nickname", "nickName", "redId"):
        value = str(basic.get(key) or "").strip()
        if value:
            return value[:40]
    return ""


def parse_profile_notes(html: str, *, limit: int = 5) -> list[dict[str, str]]:
    """从主页 HTML 的 SSR 状态解析**已发布视频笔记** `[{id, xsec_token}]`。

    实测结构（2026-12-10，@钰安 主页 30 条）：`__INITIAL_STATE__.user.notes` 是
    **list of list**（按 tab 分组，[0] 为「已发布」），每项
    `{ id, noteCard: { type: "video"|"normal", displayTitle, cover }, xsecToken }`。
    旧实现把 notes 当 dict 取 `.flat` → 永远空 → 「笔记列表为空」。
    """
    data = _load_initial_state(html)
    user = data.get("user") if isinstance(data, dict) else None
    groups = user.get("notes") if isinstance(user, dict) else None
    if not isinstance(groups, list):
        return []
    flat: list[dict[str, Any]] = []
    for group in groups:
        if isinstance(group, list):
            flat.extend(item for item in group if isinstance(item, dict))
        elif isinstance(group, dict):
            flat.append(group)
    notes: list[dict[str, str]] = []
    for item in flat:
        card = item.get("noteCard") if isinstance(item.get("noteCard"), dict) else {}
        if str(card.get("type") or "").lower() != "video":
            continue
        note_id = str(item.get("id") or "").strip()
        if not note_id:
            continue
        notes.append(
            {
                "id": note_id,
                "xsec_token": str(item.get("xsecToken") or item.get("xsec_token") or ""),
            }
        )
        if len(notes) >= limit:
            break
    return notes


def _resolve_profile_video_urls(
    *, user_id: str, token: str, landing_html: str, limit: int, cookie_header: str = ""
) -> list[str]:
    """主页 → 已发布笔记列表 → 逐篇解析视频直链。

    `landing_html` 是调用方已经抓到的落地页（链接本身或短链结果）：若它已含
    主页笔记列表就直接用，避免为了解析再抓一次主页（少一次请求 = 少一分风控）。
    返回按主页顺序的前 `limit` 条直链；任何一环失败只记日志并返回已拿到的部分，
    由调用方给出可读提示（不静默伪造链接）。
    """
    profile_html = landing_html if parse_profile_notes(landing_html, limit=1) else ""
    if not user_id:
        logger.info("主页/短链未解析出账号 id")
        return []
    if not profile_html:
        profile_url = f"https://www.xiaohongshu.com/user/profile/{user_id}"
        if token:
            profile_url += f"?xsec_token={quote(token, safe='')}&xsec_source=app_share"
        try:
            profile_html = _fetch_text(profile_url, cookie_header=cookie_header)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.info("主页抓取失败 user_id=%s: %s", user_id, exc)
            return []
    notes = parse_profile_notes(profile_html, limit=limit)
    urls: list[str] = []
    for note in notes:
        note_url = f"https://www.xiaohongshu.com/explore/{note['id']}"
        if note.get("xsec_token"):
            note_url += f"?xsec_token={quote(note['xsec_token'], safe='')}&xsec_source=pc_user"
        try:
            page = _fetch_text(note_url, cookie_header=cookie_header)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.info("笔记页抓取失败 note=%s: %s", note["id"], exc)
            continue
        for url in _extract_video_urls(page, limit=1):
            if url not in urls:
                urls.append(url)
        if len(urls) >= limit:
            break
    return urls[:limit]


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
                found = resolve_video_urls(
                    one,
                    limit=per_link_limit,
                    cookie_header=_cookie_header_for_link(one, account_id),
                )
                if not found:
                    link_error = (
                        f"没能从链接解析出视频直链：{one}"
                        "（账号主页/分享页需要登录态，或页面结构变化）。"
                        "可在「设置 → 桌面客户端 → 平台账号」扫码登录后重试；"
                        "也可改用视频直链，或先把参考视频下载进知识库再用 document_ids 传入。"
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
            # 账号主页学习时优先用**主页昵称**归属技能（如「钰安」）：品牌可读、且
            # 同一账号换分享链接仍命同一 skill（derive_style_source_key 用它派生 key）。
            # 其次才是用户显式给的 name / 画像来源，最后才回退链接。
            primary_link = str(link or "").strip() or (raw_links[0] if raw_links else "")
            if primary_link:
                try:
                    owner_name = resolve_profile_owner_name(
                        primary_link,
                        cookie_header=_cookie_header_for_link(primary_link, account_id),
                    )
                except Exception:  # noqa: BLE001 - 昵称解析失败不影响沉淀
                    logger.info("解析账号昵称失败，回退链接派生", exc_info=True)
            for candidate in (owner_name, name, profile.get("source"), primary_link):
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
