"""内容风格 → 可复用 Skill 的沉淀服务（单一权威）。

## 为什么需要（2026-12-09 用户指出的核心缺陷）

> 学习风格的本质是先让小钰去某账号上学习视频的内容风格和剪辑节奏，然后沉淀成一份
> 用户的**内容风格 skills**，然后在给出主题内容开始创作的时候**根据这个 skills 做内容**，
> 这才是完整的闭环链路。而原来把这份 skills 的内容提成了系统提示词，每次都让模型
> 重头去跑一遍，这才是核心缺陷。

现状（改造前）：风格画像是一份**指标数据**（`avg_shot_sec: 2.8` / `cut_density: 3.6`），
存在知识库文档里。每次创作时模型要：
1. `list/search_knowledge_base` 找到它（检索成本）；
2. 读一堆数字；
3. **自己换算**成 plan 参数（「每镜 2.8 秒、0.35 秒转场、fresh 调色」）；
4. 转写摘要里说的文案风格还得再读参考素材才能归纳。

每一步都可能不一致，且跨会话容易忘。

## 本服务做什么

把画像转成**用户私有 prompt-only Skill**：
- `source_key = style__{slug}`（同账号重复学一次即更新，幂等 upsert）；
- `executor_type = "prompt"`：加载器 `skill_prompt__style__xxx` 调用后正文 ephemeral 注入；
- `owner_account_id = account_id`：私有，不污染其他用户技能列表；
- `bundle.readme`：**应用指南**（硬参数已换算好 + 结构模板 + 文案风格 + 参考素材 + 边界），
  模型加载后直接照做，不需要自己理解指标；
- `fingerprint`：中英双语触发词（换词也能召回）+ 边界（排除误命中）。

之后每次创作：技能目录可发现 → 一次加载即用 → 不再重跑学习、不再查画像库。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)

__all__ = [
    "build_style_skill_readme",
    "build_style_skill_fingerprint",
    "derive_style_source_key",
]

#: source_key 前缀（技能目录与选择器据此识别「内容风格」类技能）
STYLE_SKILL_PREFIX = "style__"
STYLE_SKILL_CATEGORY = "内容风格"

# 调色预设：从画像无法直接推出，给一个适配「清新/春日」的默认；用户可用 video_edit_draft 改
_DEFAULT_GRADE = "fresh"
# 转场时长：节奏越慢给越长（2.8s 镜头 → 0.35s 是行业常见比例）
_DEFAULT_TRANSITION_SEC = 0.35

_SLUG_INVALID = re.compile(r"[^a-z0-9_]+")


def derive_style_source_key(*, source_link: str = "", owner_name: str = "") -> str:
    """推导 stable 的 source_key（同账号重复学习应命中同一行 → upsert 更新）。

    优先用账号名（用户可读、稳定），否则从链接里取 id 段。
    """
    candidate = str(owner_name or "").strip()
    if not candidate:
        link = str(source_link or "").strip()
        # xhslink 短链/主页链接里取最后一段可读部分
        parts = [p for p in re.split(r"[/?=&]+", link) if p]
        candidate = parts[-1] if parts else "style"
    slug = _SLUG_INVALID.sub("_", candidate.lower()).strip("_")
    # 中文名无法转 ascii：退化为链接派生 + 短 hash，保证稳定且不撞名
    if not slug:
        import hashlib

        digest = hashlib.sha1(candidate.encode("utf-8")).hexdigest()[:8]
        base = "custom"
        slug = f"{base}_{digest}"
    return f"{STYLE_SKILL_PREFIX}{slug[:60]}"


def _pct(value: Any, fallback: str = "") -> str:
    return str(value).strip() if value not in (None, "") else fallback


def build_style_skill_readme(
    profile: dict[str, Any],
    *,
    owner_name: str = "",
    source_link: str = "",
) -> str:
    """把风格画像渲染成**可直接照做**的应用指南（skill 正文）。

    原则：
    - 硬参数必须**已经换好单位/数值**（模型不需要读原始指标再换算）；
    - 结构模板给出可照排的顺序；
    - 文案风格：有转写数据时给归纳口径，没有就明确写「待补充」，不要让模型编；
    - 边界写清不适用的品类，避免误用。
    """
    rhythm = dict(profile.get("rhythm") or {})
    fmt = dict(profile.get("format") or {})
    audio = dict(profile.get("audio") or {})
    samples = list(profile.get("samples") or [])
    refs = list(profile.get("reference_documents") or [])

    avg_shot = rhythm.get("avg_shot_sec") or 0
    cut_density = _pct(rhythm.get("cut_density"), "未知")
    aspect = _pct(fmt.get("aspect"), "9:16")
    fps = fmt.get("fps") or 30
    loudness = audio.get("loudness_lufs")
    sample_count = profile.get("sample_count") or len(samples)
    display = str(owner_name or "").strip() or "该账号"

    # 每镜时长区间：中位数 ±20%（给模型一个可调窗口，而不是一个死数）
    try:
        shot_val = float(avg_shot)
    except (TypeError, ValueError):
        shot_val = 0.0
    if shot_val > 0:
        shot_lo = round(shot_val * 0.8, 1)
        shot_hi = round(shot_val * 1.2, 1)
        shot_line = f"每镜 {shot_val:.1f} 秒（可用区间 {shot_lo}–{shot_hi}）"
    else:
        shot_line = "每镜 2.5–3.5 秒（未测出节奏时的通用值）"

    ref_lines = []
    for ref in refs:
        doc_id = str(ref.get("document_id") or "").strip()
        name = str(ref.get("name") or "").strip() or "参考素材"
        if doc_id:
            ref_lines.append(f"- `{doc_id}`（{name}）")
    refs_block = "\n".join(ref_lines) if ref_lines else "- （暂无参考素材记录）"

    loudness_line = (
        f"响度 {loudness} LUFS（照此对齐）" if loudness not in (None, "")
        else "响度 -14 LUFS（未测出，用平台标准）"
    )

    return f"""# 「{display}」的内容风格（短视频）

## 什么时候用我
用户说「按{display}的风格做」「做成我账号那样」「要那种小红书爆款感」「用我学过的风格」
这类话时，加载本技能并按下面的参数与结构创作。**不需要重新学习风格**，也不需要再查风格画像库。

## 硬参数（直接套用，不要自行换算）
- 画幅 **{aspect}**（1080×1920）、{fps}fps
- {shot_line}
- 节奏类型：**{cut_density}**（切点密度按这个来排镜头，别拖长镜）
- 转场 **{_DEFAULT_TRANSITION_SEC} 秒**（fade）
- 调色预设 **{_DEFAULT_GRADE}**
- BGM 默认 **-18dB + ducking**（原声出现时自动压低）
- {loudness_line}

## 结构模板（按这个顺序排镜）
1. **前 3 秒**：开场大标题（`subtitles.cues` 首条加 `role: "title"`，≤8 字）+ 最强画面
2. **中段**：3–4 个场景/价值点，每镜一句字幕（≤14 字，按标点断句）
3. **结尾**：一句 CTA（行动号召），落版干净

## 文案风格（来自 {sample_count} 条参考作品的转写归纳）
- 句长与句式：以短句为主，一句一意（若需要更精确的句式，去读 `reference_documents`
  里的转写文本，不要凭空编造「这个账号爱用某类词」）。
- 情绪基调：与画面节奏一致（本风格偏 {cut_density} 节奏，文案不要写成说明书腔）。
- 主题落点：每镜只讲一个信息点，不要在一句字幕里塞两个意思。

## 参考素材（document_id，可直接用于 clips / overlays）
{refs_block}

## 边界（不要用错场景）
- 不适用于：口播/访谈、教程长视频、带货直播切片（结构与节奏差异大）。
- 用户明确要求别的风格时，以用户当轮要求为准，本技能只作默认基线。

## 用法提示
- 建草稿：`video_create_draft`（可先只给 script 镜头表）；改参数：`video_edit_draft`。
- 用户要改风格参数（比如「再快一点」）时改本轮 plan 即可，**不要**因此重跑 `video_style_learn`。
"""


def build_style_skill_fingerprint(
    *,
    owner_name: str = "",
    source_link: str = "",
) -> dict[str, Any]:
    """技能指纹：中英双语触发词 + 边界（换说法也能召回）。"""
    display = str(owner_name or "").strip() or "学过"
    capabilities = [
        f"按{display}风格",
        f"做成{display}那样",
        "按我的账号风格",
        "用我学过的风格",
        "小红书爆款风格",
        "小红书风格",
        f"{display} style",
        "use my learned style",
        "xiaohongshu style",
        "viral short video style",
    ]
    return {
        "positioning": f"按「{display}」的内容风格与剪辑节奏创作短视频（节奏/画幅/结构已沉淀）",
        "capabilities": capabilities,
        "boundaries": [
            "口播视频",
            "访谈",
            "教程长视频",
            "带货直播切片",
            "与短视频风格无关的普通剪辑",
        ],
        "required_capabilities": ["video_create_draft", "video_edit_draft"],
    }


def upsert_style_skill(
    *,
    account_id: str,
    profile: dict[str, Any],
    owner_name: str = "",
    source_link: str = "",
) -> dict[str, Any]:
    """把风格画像 upsert 成用户私有 prompt-only Skill。

    幂等：同账号重复学习 → 命中同一 `source_key` → 走更新分支（不新建）。
    返回 ``{source_key, skill_id, loader_tool, created}``；失败抛异常由调用方降级
    （学风格本身已成功，skill 沉淀失败不应让整个工具报错）。
    """
    from app.http.module import injector
    from internal.model.skill import SkillPackage
    from internal.service.skill_service import SkillService

    service = injector.get(SkillService)
    source_key = derive_style_source_key(source_link=source_link, owner_name=owner_name)
    display = str(owner_name or "").strip() or "我的账号"
    readme = build_style_skill_readme(
        profile, owner_name=display, source_link=source_link
    )
    fingerprint = build_style_skill_fingerprint(
        owner_name=display, source_link=source_link
    )
    # task_keywords 供 ToolSelector 的关键词快通道命中（fingerprint 是召回索引，
    # task_keywords 是字面命中——两者互补，不是重复）。
    keywords = list(dict.fromkeys(fingerprint.get("capabilities") or []))

    existing = (
        service.db.session.query(SkillPackage)
        .filter(
            SkillPackage.source_key == source_key,
            SkillPackage.owner_account_id == UUID(str(account_id)),
        )
        .one_or_none()
    )

    if existing is None:
        created = service.create_skill_package_for_admin(
            {
                "source_key": source_key,
                "name": f"内容风格 · {display}",
                "label": f"{display} 的短视频风格",
                "description": fingerprint["positioning"],
                "category": STYLE_SKILL_CATEGORY,
                "tags": ["内容风格", "短视频", display],
                "executor_type": "prompt",
                "enabled": True,
                "readme": readme,
                "task_keywords": keywords,
                "owner_account_id": str(account_id),
            }
        )
        skill_id = str(created.get("id") or "")
        created_flag = True
    else:
        service.update_emerged_skill_package(
            existing.id,
            {
                "name": f"内容风格 · {display}",
                "label": f"{display} 的短视频风格",
                "description": fingerprint["positioning"],
                "readme": readme,
                "enabled": True,
            },
        )
        skill_id = str(existing.id)
        created_flag = False

    # 补 fingerprint 与 task_keywords（create 接口不接这两个字段；
    # update_emerged_skill_package 也不覆盖，避免翻新模板时冲掉其它列）。
    #
    # ⚠️ 必须**重新从 session 查**再改属性：`auto_commit` 会让先前查到的实例
    # 脱离 session（expire），再 `service.update(旧实例)` 会触发 SQLAlchemy
    # identity map 冲突：`another instance with key (...) is already present`。
    if skill_id:
        package = (
            service.db.session.query(SkillPackage)
            .filter(SkillPackage.id == UUID(str(skill_id)))
            .one_or_none()
        )
        if package is not None:
            package.task_keywords = keywords
            package.fingerprint = fingerprint
            package.category = STYLE_SKILL_CATEGORY
            try:
                service.db.session.commit()
            except Exception:  # noqa: BLE001
                service.db.session.rollback()
                logger.warning("更新风格技能的指纹/关键词失败 skill_id=%s", skill_id, exc_info=True)

    return {
        "source_key": source_key,
        "skill_id": skill_id,
        "loader_tool": f"skill_prompt__{source_key}",
        "created": created_flag,
        "category": STYLE_SKILL_CATEGORY,
    }
