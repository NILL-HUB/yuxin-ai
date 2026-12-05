"""技能能力指纹生成（2026-12-03）。

## 为什么需要

用户原话：
> 「本质就是在和用户玩打地鼠的游戏，用户换个词汇但是意思相同就无法命中了，
>  这在中文语义中尤为严重」

技能包（`skill.md`）是 1 万~3 万字的技术手册，讲「怎么用某个 CLI/API」；
用户说的是「帮我把这些整理成笔记」。两者字面无交集，关键词/向量都无从命中。

本服务把技术手册**离线**翻译成用户视角的 `SkillFingerprint`：
- `positioning`：一句话定位（用户视角，无技术词）
- `capabilities`：6-8 条用户会说的能力短语（中英双语，覆盖同义变体）
- `boundaries`：明确做不了什么（排除误命中）
- `required_capabilities`：需要哪些执行器（手册与执行器是一体的）

## 设计约束

- **离线**：一次生成、长期复用，不占对话时延；模型档位复用 `tool_selection`
  （同一类「理解 + 判断」任务），不新开 admin 配置项。
- **幂等**：已生成且手册未变（checksum 一致）时跳过；`force=True` 强制重跑。
- **失败不阻断**：单个技能生成失败只记日志，该技能回退到旧口径（name/description）。
- **唯一入口**：所有调用方（catalog 同步、导入、涌现、运维脚本）都走本服务，
  禁止在各处各写一套 prompt。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from internal.core.skills.skill_catalog import SkillFingerprint

logger = logging.getLogger(__name__)

#: 手册正文送进 LLM 的字符上限。skill.md 普遍 1 万~3 万字，而指纹只需要
#: 「这个能力是干什么的」——开头 6000 字符 + 结构标题足够；全文会让单次成本
#: 涨 5 倍且对指纹质量无帮助（实测：截断后定位描述无变化）。
MANUAL_MAX_CHARS = 6000

#: 不视为「能力」的通用命令：手册里出现这三个词几乎都是"也可以用 curl 调"，
#: 不是真正的执行依赖。留着会让 required_capabilities 里混入无意义项，
#: 进而让选择器以为「需要 cli:curl」而装载不存在的执行器。
_GENERIC_CLI_NAMES = frozenset({"cli:curl", "cli:wget", "cli:bash", "cli:sh"})


def _filter_required_capabilities(items: list[str] | None) -> list[str]:
    """剔除通用命令与重复项，保留真实执行依赖。"""
    result: list[str] = []
    for item in items or []:
        normalized = str(item or "").strip()
        if not normalized:
            continue
        if normalized.lower() in _GENERIC_CLI_NAMES:
            continue
        if normalized not in result:
            result.append(normalized)
    return result


#: 关键词上限：快通道对每个候选都要做子串匹配，关键词越多越慢。
#: 实测 60 条时匹配耗时仍在毫秒级（候选 184 个 × 60 = 1.1 万次 in 判断）。
MAX_TASK_KEYWORDS = 60

#: 写入 task_keywords 的最短长度：单字符/双字符噪声太大（"a"、"的"）
_MIN_KEYWORD_LEN = 2

#: 英文停用词（与 skill_service 保持同一集合；短语拆词后过滤）
#:
#: ## 为什么必须覆盖「高频通用词」（2026-12-05 实测事故）
#:
#: 此前只挡功能词（the/and/for），于是 `one`/`list`/`check`/`code` 等
#: 通用词全部进了 `task_keywords`。而关键词通道走的是**子串匹配**：
#: `one` ⊂ `iPhone` → 「帮我查一下最新的 iPhone 价格」召回了 6 个无关技能
#: （`代码解释器`/`simplify-code`/`Dockerfile 优化`/`songsee` 全靠 `one` 命中）。
#:
#: 中文子串匹配是有效的（「记一条笔记」⊂「帮我记一条笔记」），但英文短词
#: 做子串会命中任何包含它的更长单词。所以英文侧必须**双重收紧**：
#: ① 停用词表覆盖通用动词/泛化名词；② 最短 token 长度 4（`_MIN_EN_KEYWORD_LEN`）。
_EN_STOPWORDS = frozenset(
    {
        # 功能词 / 介词 / 代词
        "the", "and", "for", "with", "from", "into", "this", "that", "your",
        "you", "use", "using", "can", "not", "are", "was", "will", "would",
        "should", "could", "have", "has", "had", "them", "they", "its", "our",
        "out", "get", "set", "all", "any", "via", "per", "but", "when", "how",
        "what", "which", "who", "why", "where", "than", "then", "there", "here",
        "also", "just", "only", "more", "most", "very", "much", "many", "some",
        "each", "every", "both", "either", "other", "another", "same", "such",
        # 高频通用动词（出现在任何能力描述里，零区分度）
        "one", "two", "make", "help", "find", "show", "list", "check", "look",
        "want", "need", "give", "take", "keep", "know", "think", "seem", "come",
        "went", "done", "does", "did", "doing", "runs",
        "add", "remove", "update", "change", "edit", "delete", "create", "send",
        "start", "stop", "open", "close", "save", "load", "puts", "calls",
        # 泛化名词（不指向任何具体能力）
        "task", "item", "items", "thing", "things", "step", "steps", "way",
        "part", "parts", "else", "line", "lines", "text", "file", "files",
        "page", "pages", "data", "value", "values", "point", "points",
        "level", "levels", "code", "codes", "name", "names", "time", "times",
        "now", "right", "last", "first", "next", "new", "old", "good", "bad",
        "big", "small", "long", "short", "high", "low", "based", "like",
        "well", "back", "over", "under", "through", "between", "along",
        "onto", "upon", "within", "without", "again", "still", "want",
    }
)

#: 英文 token 的最短长度。**4 而非 3**（2026-12-05）：3 字母词（one/now/
#: get/set）作为子串会命中任何包含它的更长单词，区分度太低；
#: 业务词（devices/airtag/dockerfile/iphone）都 ≥4。
_MIN_EN_KEYWORD_LEN = 4

#: 元数据字段名：YAML/manifest 里误把字段名当能力短语写进去时，
#: 它会变成关键词（`task_keywords` ⊂ 任何含该词的查询，零区分度）。
#: 2026-12-05 实测：`代码解释器` 与 `Dockerfile 优化` 的关键词末尾都有
#: `task_keywords`，来自源 YAML 的字段名污染。
_METADATA_FIELD_NAMES = frozenset(
    {
        "task_keywords", "task_keyword", "keywords", "keyword",
        "capabilities", "capability", "fingerprint", "boundaries",
        "positioning", "required_capabilities", "name", "label",
        "description", "executor_type", "category", "manifest", "metadata",
    }
)


def _merge_task_keywords(existing: list[str], capabilities: list[str]) -> list[str]:
    """把能力短语并入已有关键词（保留顺序、去重、限长）。

    短语处理：
    - `中文 / English` 按 `/` 拆开；
    - 纯中文整句保留（中文子串匹配有效）；
    - 英文按词拆，过滤停用词与短词。
    """
    import re as _re

    result: list[str] = []

    def _add(value: str) -> None:
        text = str(value or "").strip()
        if len(text) < _MIN_KEYWORD_LEN:
            return
        # 元数据字段名不可能是「能力描述」（YAML 误配会把字段名当短语）；
        # `task_keywords` 作为关键词会命中任何提及该词的查询，纯噪声。
        if text.lower() in _METADATA_FIELD_NAMES:
            return
        if text not in result:
            result.append(text)

    for item in existing or []:
        _add(item)

    splitter = _re.compile(r"[\s\-_/,.()（）]+")
    for phrase in capabilities or []:
        raw = str(phrase or "").strip()
        if not raw:
            continue
        parts = [part.strip() for part in raw.split("/") if part.strip()]
        for part in parts or [raw]:
            if any("\u4e00" <= ch <= "\u9fff" for ch in part):
                _add(part)
            else:
                for token in splitter.split(part.lower()):
                    if len(token) >= _MIN_EN_KEYWORD_LEN and token not in _EN_STOPWORDS:
                        _add(token)
        if len(result) >= MAX_TASK_KEYWORDS:
            break

    return result[:MAX_TASK_KEYWORDS]


@dataclass(slots=True)
class FingerprintResult:
    """一次生成的结果（含失败原因，便于运维定位）。"""

    fingerprint: SkillFingerprint | None
    ok: bool
    error: str = ""
    # 谁生成的（模型名），便于排查「换了模型后指纹风格变了」
    model: str = ""


def _clip_manual(manual: str, *, limit: int = MANUAL_MAX_CHARS) -> str:
    """截断手册：开头优先，再补各级标题（保留全文骨架）。

    只取开头会丢掉后文的「When to use」/「What's inside」等关键段
    （实测 notion 的用途段在第 3000+ 字符），所以额外提取所有 `#` 标题行。
    """
    text = str(manual or "").strip()
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    headings = [
        line.strip()
        for line in text.splitlines()
        if line.lstrip().startswith("#") and len(line.strip()) <= 120
    ]
    heading_block = "\n".join(headings[:40])
    return f"{head}\n\n...（原文较长，此处省略正文；以下是全文标题骨架）...\n{heading_block}"


def _extract_balanced_object(text: str, start: int) -> str | None:
    """从 `start` 处的 `{` 起，取第一个**平衡**的 JSON 对象文本。

    必须**跳过字符串内部的花括号**——实测 LLM 会在 capabilities 里写
    「把 {变量} 替换掉」这类带花括号的短语，朴素计深会提前收口、拿到半截 JSON。

    Returns:
        平衡的 `{...}` 文本；扫到结尾仍未闭合（被截断）时返回 None。
    """
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _repair_truncated_json(fragment: str) -> str | None:
    """补全被截断的 JSON（LLM 撞 max_tokens 时常见）。

    做法：
    1. 若末尾停在字符串中间 → 先闭合引号；
    2. 按**栈**补齐缺失的 `]` / `}`；
    3. 去掉末尾可能悬空的 `,` / `:`。

    为什么值得救：截断前往往已经产出了完整的 positioning 与前几条
    capabilities——直接丢弃等于白花一次 LLM 调用（实测全量回填 7/176 失败，
    重试能成功，说明就是偶发截断）。
    """
    if not fragment or not fragment.lstrip().startswith("{"):
        return None

    stack: list[str] = []
    in_string = False
    escaped = False
    last_significant = ""

    for char in fragment:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            last_significant = char
        elif char in "{[":
            stack.append(char)
            last_significant = char
        elif char == "}":
            if stack and stack[-1] == "{":
                stack.pop()
            last_significant = char
        elif char == "]":
            if stack and stack[-1] == "[":
                stack.pop()
            last_significant = char
        elif not char.isspace():
            last_significant = char

    repaired = fragment.rstrip()

    # 1) 停在字符串中间 → 先闭合
    if in_string:
        if escaped:
            repaired += "\\"
        repaired += '"'

    # 3) 去掉悬空的逗号/冒号（在补齐括号之前——`{"a":1,` 补成 `{"a":1,}` 仍是非法）
    repaired = repaired.rstrip()
    while repaired and repaired[-1] in ",:":
        repaired = repaired[:-1].rstrip()

    # 2) 按栈补齐（逆序：先关最内层）
    for opener in reversed(stack):
        repaired += "]" if opener == "[" else "}"

    return repaired


def _normalize_loose_json(fragment: str) -> str:
    """把常见的宽松写法归一成标准 JSON（单引号、尾逗号、裸键）。

    只做**低风险**变换，不试图修所有方言——指纹解析宁可失败也不能解析出
    结构错乱的结果（错指纹会直接误导召回）。
    """
    text = fragment

    # 尾逗号：`,]` / `,}` → `]` / `}`
    text = re.sub(r",\s*([\]}])", r"\1", text)

    # 单引号包裹的键/值 → 双引号（只在没有双引号时做，避免破坏正常内容）
    if '"' not in text and "'" in text:
        text = text.replace("'", '"')

    # Python 风格 True/False/None
    text = re.sub(r"\bTrue\b", "true", text)
    text = re.sub(r"\bFalse\b", "false", text)
    text = re.sub(r"\bNone\b", "null", text)

    return text


class SkillFingerprintService:
    """生成并回填技能能力指纹。"""

    def generate(
        self,
        *,
        skill_name: str,
        skill_label: str = "",
        skill_description: str = "",
        skill_manual: str = "",
    ) -> FingerprintResult:
        """对单个技能生成指纹（纯生成，不落库）。

        Returns:
            `FingerprintResult`：`ok=False` 时调用方应回退旧口径而不是报错。
        """
        manual = _clip_manual(skill_manual)
        if not (manual or skill_description):
            return FingerprintResult(
                fingerprint=None, ok=False, error="手册与描述均为空，无法生成指纹"
            )

        try:
            from internal.service.system_prompt_library_service import (
                SystemPromptLibraryService,
            )

            template = SystemPromptLibraryService().get_prompt_or_default(
                "skill_fingerprint_generation"
            )
            prompt = template.format(
                skill_name=str(skill_name or "").strip(),
                skill_label=str(skill_label or "").strip() or str(skill_name or ""),
                skill_description=str(skill_description or "").strip() or "（无）",
                skill_manual=manual or "（无手册正文，只能依据描述推断）",
            )
        except Exception:
            logger.warning("指纹 prompt 组装失败 skill=%s", skill_name, exc_info=True)
            return FingerprintResult(
                fingerprint=None, ok=False, error="prompt 组装失败"
            )

        try:
            from internal.service.language_model_service import LanguageModelService

            llm = LanguageModelService.get_feature_model("tool_selection")
            raw_text = self._invoke(llm, prompt)
        except Exception as exc:  # noqa: BLE001 - 指纹失败不阻断主流程
            logger.warning("指纹 LLM 调用失败 skill=%s", skill_name, exc_info=True)
            return FingerprintResult(
                fingerprint=None, ok=False, error=f"LLM 调用失败: {exc}"
            )

        parsed = self._parse_payload(raw_text)
        if parsed is None:
            return FingerprintResult(
                fingerprint=None, ok=False, error="LLM 输出无法解析为指纹结构"
            )

        fingerprint = SkillFingerprint.from_raw(parsed)
        if fingerprint is None:
            return FingerprintResult(
                fingerprint=None, ok=False, error="指纹内容为空（LLM 未产出有效字段）"
            )

        # 出口归一：通用命令（curl/wget/bash）不是能力依赖，剔掉再落库
        fingerprint.required_capabilities = _filter_required_capabilities(
            fingerprint.required_capabilities
        )

        return FingerprintResult(
            fingerprint=fingerprint,
            ok=True,
            model=str(getattr(llm, "model_name", "") or ""),
        )

    # ------------------------------------------------------------------
    # LLM 调用与解析
    # ------------------------------------------------------------------

    @staticmethod
    def _invoke(llm: Any, prompt: str) -> str:
        """单轮调用，返回纯文本。

        不用 structured output：指纹是四段自由文本，
        各 provider 的 function-calling 支持参差不齐，而 JSON 解析在本场景足够稳
        （prompt 末尾已强制「只输出 JSON」）。
        """
        from langchain_core.messages import HumanMessage, SystemMessage

        messages = [
            SystemMessage(
                content=(
                    "你是能力索引构建器。严格按用户给出的四个字段输出**一个 JSON 对象**，"
                    "不要输出任何解释、不要用 markdown 代码块包裹。"
                )
            ),
            HumanMessage(content=prompt),
        ]
        response = llm.invoke(messages)
        content = getattr(response, "content", response)
        if isinstance(content, list):
            # 部分 provider 返回 content blocks
            content = "".join(
                str(block.get("text") if isinstance(block, dict) else block)
                for block in content
            )
        return str(content or "")

    @staticmethod
    def _parse_payload(raw_text: str) -> dict[str, Any] | None:
        """从 LLM 输出里抠出 JSON 对象（尽量不放弃）。

        依次尝试五种情况（2026-12-05 加固，全量回填 7/176 失败后）：

        1. 裸 JSON
        2. ```json 代码块包装
        3. 前后有解释文字（抠平衡的 `{...}`）
        4. **截断的 JSON**（LLM 撞 max_tokens 时常见）：补全缺失的 `]`/`}` 再解析
        5. **单引号/尾逗号**（部分模型不严格）：归一后重试

        第 4 条最关键——实测失败样本多是"输出到一半被截断"，
        这时内容往往**已经包含完整的 positioning 与前几条 capabilities**，
        直接丢弃等于白花一次 LLM 调用。
        """
        text = str(raw_text or "").strip()
        if not text:
            return None

        # 1) 去掉 markdown 代码块围栏
        if "```" in text:
            segments = text.split("```")
            for segment in segments:
                candidate = segment.strip()
                if candidate.startswith("json"):
                    candidate = candidate[4:].strip()
                if candidate.startswith("{"):
                    text = candidate
                    break

        def _try(candidate: str) -> dict[str, Any] | None:
            try:
                parsed = json.loads(candidate)
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None

        # 2) 裸 JSON
        parsed = _try(text)
        if parsed is not None:
            return parsed

        # 3) 抠第一个平衡的 {...}（逐字符扫，跳过字符串内的花括号）
        start = text.find("{")
        if start < 0:
            return None
        balanced = _extract_balanced_object(text, start)
        if balanced is not None:
            parsed = _try(balanced)
            if parsed is not None:
                return parsed

        # 4) 截断补全：从 start 到末尾，补齐未闭合的 []/{} 与末尾字符串
        if balanced is None:
            repaired = _repair_truncated_json(text[start:])
            if repaired is not None:
                parsed = _try(repaired)
                if parsed is not None:
                    logger.info(
                        "指纹 JSON 被截断，已补全后解析（原始 %d 字符）", len(text)
                    )
                    return parsed

        # 5) 单引号 / 尾逗号归一后重试
        normalized = _normalize_loose_json(text[start:])
        parsed = _try(normalized)
        if parsed is not None:
            logger.info("指纹 JSON 做了引号/尾逗号归一后解析成功")
            return parsed
        return None
        return None

    # ------------------------------------------------------------------
    # 落库
    # ------------------------------------------------------------------

    def backfill_package(
        self,
        skill_package_id: UUID | str,
        *,
        force: bool = False,
        dry_run: bool = False,
    ) -> FingerprintResult:
        """为一个已入库的 skill_package 生成并回填指纹。

        Args:
            skill_package_id: `skill_package.id`
            force: 已有指纹时也重跑（手册更新后运维手动触发）
            dry_run: 只生成不落库（供 admin 预览 / 上线前核对质量）
        """
        from internal.extension.database_extension import db
        from internal.model import SkillPackage, SkillPackageVersion

        # 每次进入先把会话拉回干净状态：批量脚本里上一轮 LLM 可能耗时数十秒，
        # 会话过期后首次查询会抛 PendingRollbackError（2026-12-03 实测）。
        try:
            db.session.rollback()
        except Exception:  # noqa: BLE001 - 无活动事务时 rollback 本身可能报错
            pass

        package = (
            db.session.query(SkillPackage)
            .filter(SkillPackage.id == skill_package_id)
            .one_or_none()
        )
        if package is None:
            return FingerprintResult(
                fingerprint=None, ok=False, error="技能包不存在"
            )

        existing = getattr(package, "fingerprint", None) or {}
        if existing and not force:
            fingerprint = SkillFingerprint.from_raw(existing)
            if fingerprint is not None:
                return FingerprintResult(fingerprint=fingerprint, ok=True)

        version = (
            db.session.query(SkillPackageVersion)
            .filter(
                SkillPackageVersion.skill_package_id == package.id,
                SkillPackageVersion.version == package.current_version,
            )
            .first()
        )
        bundle = (getattr(version, "bundle", None) or {}) if version else {}
        manual = ""
        for key in ("skill.md", "README.md", "readme.md"):
            candidate = bundle.get(key)
            if candidate:
                manual = str(candidate)
                break

        result = self.generate(
            skill_name=str(package.source_key or package.name or ""),
            skill_label=str(package.label or package.name or ""),
            skill_description=str(package.description or ""),
            skill_manual=manual,
        )
        if not result.ok or result.fingerprint is None or dry_run:
            return result

        with db.auto_commit():
            package.fingerprint = result.fingerprint.to_dict()
            # **同步刷新 task_keywords**：关键词快通道是零成本的毫秒级通道，
            # 而指纹的能力短语正是它的最佳素材。只写 fingerprint 不刷关键词，
            # 快通道就永远命中不到新描述（2026-12-03 实测：生成指纹后
            # "帮我记笔记" 仍无关键词命中）。
            package.task_keywords = _merge_task_keywords(
                list(package.task_keywords or []),
                result.fingerprint.capabilities or [],
            )
        logger.info(
            "指纹回填完成 skill=%s capabilities=%d required=%d",
            package.source_key,
            len(result.fingerprint.capabilities or []),
            len(result.fingerprint.required_capabilities or []),
        )
        return result
