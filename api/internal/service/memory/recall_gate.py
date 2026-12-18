"""召回需求判定门（Recall Gate）：先判「这条消息需不需要记忆」，再决定检索。

## 为什么需要（2026-11-15 NILL 实测）

此前**每条**用户消息都走记忆检索并注入 system prompt，导致：

- 用户问「现在几点了」→ 检索到「NILL 写周报偏好要点式」→ 模型答
  「我记得你之前提到过：…这次我会按你的偏好来考虑」，牛头不对马嘴；
- 用户说「这里有只兔子」→ 检索到无关流水 → 复述成「我记得你提过…」；
- 寒暄「你好」也触发一次完整检索（浪费一次 2.5s + 一次 embed 2.4s）。

用户明确要求：**情愿多一次 LLM 调用**，也要判准「要不要召回 / 只需画像 / 完整召回」。

## 三档语义（单一权威）

| need | 含义 | 注入内容 |
|---|---|---|
| `none` | 寒暄 / 时间天气 / 纯代码·文案任务 / 与用户无关 | **什么都不注入** |
| `profile` | 问用户偏好·身份·画像（"我喜欢什么回答风格"） | 只注入画像（Digest / 编译层） |
| `full` | 涉及用户历史·项目·关系·目标·承诺 | 完整召回（多通道 + rerank） |

## 两级判定（保护体验）

1. **规则快路径（毫秒）**：只判**确定无个人指涉**的寒暄/时间 → `none`，省掉一次 LLM；
2. **LLM 判定（cheap model）**：其余一律交 LLM（用户明确接受这次额外调用）。
   超时/失败 → **`full`**（保守：宁可多召回，也不因分类失败而失忆）。

## 并行不增延迟

接入方（`user_memory_recall`）**同时**启动本判定与检索，`none` 时丢弃检索结果：
总延迟 ≈ max(gate, recall)，而不是两者相加。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

NEED_NONE = "none"
NEED_PROFILE = "profile"
NEED_FULL = "full"
NEEDS = frozenset({NEED_NONE, NEED_PROFILE, NEED_FULL})

#: 规则快路径：明确不需要任何记忆的输入（毫秒级判定，省一次 LLM）
#: 只放**确定无个人指涉**的模式；任何可能涉及用户偏好的都不放（交给 LLM）。
_TRIVIAL_PATTERNS = (
    # 纯问候/社交
    r"^(你好|您好|hi|hello|在吗|在不在|早上好|下午好|晚上好|晚安|谢谢|多谢|好的|ok|收到)[\s!！。.~～]*$",
    # 纯时间/日期/天气（系统时钟就能答，不需要记忆）
    r"^(现在|当前)?(几点|几号|几号了|星期几|周几|什么时间|什么日子)[了？?]*$",
    r"^今天(是)?(几号|星期几|周几)[了？?]*$",
    r"^(今天|明天|现在)?的?(天气|气温|下雨|下雪)",
)

#: 判定失败时的保守档位：宁可全量召回，也不因分类失败而失忆
FAIL_OPEN_NEED = NEED_FULL


@dataclass(frozen=True)
class RecallNeed:
    """召回需求判定结果（不可变，便于审计）。"""

    need: str
    reason: str = ""
    source: str = "llm"  # rule / llm / fallback

    @property
    def skip(self) -> bool:
        return self.need == NEED_NONE


# 社交外壳：问候与确认常常包在真正内容前面（「你好，我不开心」）。
# 判定必须**剥壳看内容**，否则问候会把情绪自述误判成 none（2026-11-24 用户指出）。
_GREETING_SHELL_RE = re.compile(
    r"^\s*(你好|您好|嗨|哈喽|hello|hi|hey|早上好|中午好|下午好|晚上好|早安|晚安|在吗|在么)"
    r"[\s,，.。!！?？~～、]*",
    re.IGNORECASE,
)
_ACK_SHELL_RE = re.compile(
    r"^\s*(收到|好的|好嘞|好滴|好|嗯嗯|嗯|哦哦|哦|okay|ok|明白|了解|知道了|行的|行|可以|谢谢|多谢|辛苦了|thanks|thank\s+you)"
    r"[\s,，.。!！?？~～、]*",
    re.IGNORECASE,
)
# 自我披露：第一人称/近期 + 情绪·状态·经历。命中即 full（情绪需要历史语境，
# 且这类信息本身值得写入记忆），不能被「只是闲聊」误判成 none。
_SELF_DISCLOSURE_RE = re.compile(
    r"(我|俺|自己|最近|这几天|这周|今天)[^。！？!?]{0,12}"
    r"(不开心|难过|郁闷|焦虑|压力|很累|太累|疲惫|失眠|睡不着|生气|委屈|孤单|寂寞|崩溃|"
    r"开心|高兴|兴奋|生病|发烧|感冒|辞职|换工作|面试|考试|搬家|生日|结婚|怀孕|分手|吵架|"
    r"失恋|升职|加薪|出差|加班|被裁|失業|失业)"
)
# 连续性/个性化/显式回忆：必须翻具体记忆
_CONTINUITY_RE = re.compile(
    r"(上次|之前|继续|接着说|还是那个|那个方案|那个项目|你记得|还记得|记不记得|刚才说|前面说|"
    r"按你说的|我们的约定|老样子|接着上次)"
)
_PERSONALIZATION_RE = re.compile(
    r"(适合我|推荐给我|根据我|了解我|我这种|我的情况|我的偏好|对我有用|为我定制)"
)
# 第一人称个人事实（身份/物品/经历/偏好/关系）：答案通常只在具体记忆里，不在
# 通用画像摘要中，必须 full 深检；不能依赖小模型主观判档。示例：
# 「我的车牌号是多少」「我在哪家诊所查出过敏」「我名下那辆车的号牌」。
# 刻意排除裸主语「我想/我帮我」这类无需个人记忆的任务句。
# 风格/称呼类元偏好：只需稳定画像（Digest）就能回答，交 LLM 判 profile，
# 不强制走具体记忆深检（既有约定：「我喜欢什么回答风格」是 profile 示例）。
_STYLE_PREFERENCE_RE = re.compile(
    r"(回答|回复|交流|沟通|说话).{0,4}(风格|方式|语气|格式)|称呼方式|叫我什么"
)
_PERSONAL_FACT_RE = re.compile(
    r"(我的|我在|我名下|我叫|我住|我家|我有|我对|我去|我读|我养|我开|我用|我带|"
    r"我负责|我平时|我每天|我最|我喜欢|我讨厌|我曾经|我以前|我计划|我打算|"
    r"我今年|我最近|我们团队|我们的|我给自己|我有个|我有个|"
    r"\bmy\b|\bi['’]m\b|\bi am\b|\bi have\b|\bi've\b|\bmine\b|"
    r"\bam i\b|\bis my\b|\bare my\b|\bdo i\b|\bdid i\b|\bwas my\b|\bwhere am i\b)",
    re.IGNORECASE,
)
# 纯外部事实（时间/天气/新闻）：系统或工具能答，不需要个人记忆；
# 除非句中还有个人指涉/情绪（前面已优先判 full）。
_EXTERNAL_ONLY_RE = re.compile(
    r"^(今天|明天|现在|当前)?[^。！？!?]{0,8}"
    r"(几点|几号|星期几|周几|天气|气温|下雨|下雪|股价|汇率|比分|限行)"
    r"[^。！？!?]{0,8}[\s。.!！?？]*$"
)
_NEWS_ONLY_RE = re.compile(r"^(看看|查一下|搜一下|搜索)?[^。！？!?]{0,6}(新闻|资讯|头条|热搜|快讯)")


def strip_social_shells(query: str) -> tuple[str, bool, bool]:
    """剥掉开头的问候/确认外壳，返回 (剩余内容, 是否问候, 是否确认)。

    循环剥离最多 3 层（「好的，收到，谢谢」）；只剥**开头连续**的外壳，
    句中出现的「好」「行」不会被误删（如「我不太好」）。
    """
    text = str(query or "").strip()
    greeting = ack = False
    for _ in range(3):
        stripped = _GREETING_SHELL_RE.sub("", text, count=1)
        if stripped != text:
            greeting = True
            text = stripped
            continue
        stripped = _ACK_SHELL_RE.sub("", text, count=1)
        if stripped != text:
            ack = True
            text = stripped
            continue
        break
    return text.strip(), greeting, ack


def rule_need(query: str) -> RecallNeed | None:
    """规则快路径：只判**确定**的档位；不确定返回 None 交 LLM（毫秒级）。

    判定顺序（先内容、后类型）：
    1. 剥掉问候/确认外壳后为空 → none（纯社交，无新信息）；
    2. 含自我披露（情绪/状态/经历）→ full（即使开头是「你好」）；
    3. 含连续指代/个性化/显式回忆 → full；
    4. 纯外部事实（时间/天气/新闻）且无个人指涉 → none；
    5. 其余返回 None（通用任务/知识问答，由 LLM 判 profile/full）。
    """
    text = str(query or "").strip().lower()
    if not text:
        return RecallNeed(NEED_NONE, "空消息", source="rule")

    content, greeting, ack = strip_social_shells(text)
    if not content:
        reason = "寒暄，无新信息" if greeting else ("确认/礼貌收尾，无新信息" if ack else "纯符号")
        return RecallNeed(NEED_NONE, reason, source="rule")

    # 原句也参与情绪/连续性判定：剥壳后的「我不开心」同样命中；仅问候时不会误判
    haystack = content
    if _SELF_DISCLOSURE_RE.search(haystack):
        return RecallNeed(NEED_FULL, "用户自述情绪/状态，需要历史语境", source="rule")
    if _CONTINUITY_RE.search(haystack):
        return RecallNeed(NEED_FULL, "指代/延续历史", source="rule")
    if _PERSONALIZATION_RE.search(haystack):
        return RecallNeed(NEED_FULL, "要求个性化", source="rule")
    if _PERSONAL_FACT_RE.search(haystack) and not _STYLE_PREFERENCE_RE.search(haystack):
        return RecallNeed(NEED_FULL, "第一人称个人事实，需要检索具体记忆", source="rule")
    if _EXTERNAL_ONLY_RE.search(content) or _NEWS_ONLY_RE.search(content):
        return RecallNeed(NEED_NONE, "纯外部事实，无需个人记忆", source="rule")
    return None


def is_trivial(query: str) -> bool:
    """规则快路径：明确不需要记忆的输入（毫秒级）。"""
    need = rule_need(query)
    return bool(need and need.skip)


def is_pure_social(query: str) -> bool:
    """是否**纯社交**（寒暄/确认/礼貌收尾），因此不可能用到任何工具。

    与 `is_trivial` 的关键区别（2026-12-05 加）：
    - `is_trivial` 判「不需要**个人记忆**」，**包含纯外部事实**（新闻/天气）
    - `is_pure_social` 判「不需要**任何工具**」，**只有**剥掉社交外壳后
      什么都不剩的情况

    ## 为什么必须分开（实测事故）

    工具选择曾直接复用 `rule_need().skip` 来跳过选择（省一次 LLM 调用），
    实测「搜一下最新 AI 新闻」被 `rule_need` 判为
    `need=none, reason='纯外部事实，无需个人记忆'` → skip=True →
    **整个工具选择被跳过** → TOP3 全是 current_time/ledger/read_document，
    `web_search` 完全没进候选。

    而「纯外部事实」恰恰最需要 web_search。所以工具侧只能用本函数。
    """
    text = str(query or "").strip()
    if not text:
        return True
    content, _greeting, _ack = strip_social_shells(text)
    # 剥掉问候/确认外壳后为空 = 纯社交；还剩内容就可能有信息需求
    return not content.strip()


def parse_need(raw: str) -> tuple[str, str]:
    """解析 LLM 输出 → (need, reason)。非法输出返回空 need（由调用方 fail-open）。"""
    text = str(raw or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return "", ""
    try:
        data = json.loads(text[start : end + 1])
    except Exception:
        return "", ""
    need = str(data.get("need") or "").strip().lower()
    if need not in NEEDS:
        return "", ""
    return need, str(data.get("reason") or "").strip()[:30]


class MemoryRecallGate:
    """判断一条用户消息需要哪一档记忆（none / profile / full）。"""

    #: LLM 判定超时（秒）。实测 deepseek-v4.1-flash 判定一次约 **5.6s**
    #: （reasoning 阶段占大头，`max_tokens=24` 会把额度全耗在 reasoning 上、
    #: content 返回空——这是实测踩过的坑，所以**不要**限制输出长度）。
    #: 8s 留余量；超时则 fail-open 到 full（宁可多召回，不失忆）。
    TIMEOUT_SECONDS = 8.0
    #: 同 query 判定结果缓存 TTL（秒）—— 重复提问不重复判定
    CACHE_TTL_SECONDS = 300

    def __init__(self, db=None, llm=None, redis_client=None) -> None:
        self._db = db
        self._llm = llm
        self._redis = redis_client

    # ------------------------------------------------------------------
    def judge(
        self, query: str, *, history: list[str] | None = None, cache_scope: str = ""
    ) -> RecallNeed:
        """判定召回需求；任何异常都 fail-open 到 `full`（绝不因判定失败而失忆）。"""
        text = str(query or "").strip()
        ruled = rule_need(text)
        if ruled is not None:
            return ruled

        cached = self._cache_get(text, cache_scope)
        if cached is not None:
            return cached

        need, reason = "", ""
        try:
            need, reason = self._ask_llm(text, history or [])
        except Exception:
            logger.warning("召回需求判定失败（fail-open 到 full）", exc_info=True)

        if not need:
            result = RecallNeed(FAIL_OPEN_NEED, "判定失败，保守全量召回", source="fallback")
        else:
            result = RecallNeed(need, reason, source="llm")
        self._cache_set(text, result, cache_scope)
        return result

    # ------------------------------------------------------------------
    def _ask_llm(self, query: str, history: list[str]) -> tuple[str, str]:
        from internal.service.language_model_service import LanguageModelService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        prompt = SystemPromptLibraryService().get_prompt_or_default(
            "memory_recall_gate_prompt"
        ).format(
            query=query[:200],
            history=" / ".join(h for h in history[-3:] if h)[:200] or "（无）",
        )
        # 用记忆链路既有的 feature model，而不是 `get_cheap_chat_model()`
        # （后者走模型池 tier 1；未绑定时抛异常 → 判定永远 fail-open 到 full，
        # 2026-11-15 实测四条 query 全部 fallback）。
        # 判定门属于记忆链路，模型归属也放在记忆链路，不新增 tier 依赖。
        llm = self._llm or LanguageModelService.get_feature_model(
            "memory_entity_extraction"
        )
        raw = self._invoke_with_timeout(llm, prompt)
        return parse_need(raw)

    def _invoke_with_timeout(self, llm, prompt: str) -> str:
        """带超时的调用（超时返回空串 → 上层 fail-open 到 full）。"""
        from concurrent.futures import ThreadPoolExecutor
        from concurrent.futures import TimeoutError as FuturesTimeout

        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="recall-gate")
        try:
            from internal.service.model_failover_context import propagate_context

            # 不要限制 max_tokens：实测 `max_tokens=24` 时 reasoning 阶段把额度
            # 吃光、content 返回空串（3.3s 白等）。不限制时 5.6s 正常返回 JSON。
            fut = pool.submit(propagate_context(lambda: llm.invoke(prompt)))
            msg = fut.result(timeout=self.TIMEOUT_SECONDS)
            return str(getattr(msg, "content", msg) or "")
        except FuturesTimeout:
            logger.info("召回需求判定超时（%.1fs），fail-open 到 full", self.TIMEOUT_SECONDS)
            fut.cancel()
            return ""
        finally:
            pool.shutdown(wait=False)

    # ------------------------------------------------------------------
    def _cache_key(self, query: str, cache_scope: str = "") -> str:
        import hashlib

        # scope 必须进 key：同一 query 在不同主体/上下文下判定可能不同
        # （2026-11-28 审计：此前跨用户共享判定结果）。
        material = f"{cache_scope}|{query}"
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
        return f"mem:recall_gate:{digest}"

    def _cache_get(self, query: str, cache_scope: str = "") -> RecallNeed | None:
        client = self._redis
        if client is None:
            try:
                from flask import current_app

                client = current_app.extensions.get("redis")
            except Exception:
                return None
        if client is None:
            return None
        try:
            raw = client.get(self._cache_key(query, cache_scope))
            if not raw:
                return None
            data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
            need = str(data.get("need") or "")
            if need in NEEDS:
                return RecallNeed(need, str(data.get("reason") or ""), source="cache")
        except Exception:
            logger.debug("召回需求缓存读取失败（忽略）", exc_info=True)
        return None

    def _cache_set(self, query: str, result: RecallNeed, cache_scope: str = "") -> None:
        client = self._redis
        if client is None:
            try:
                from flask import current_app

                client = current_app.extensions.get("redis")
            except Exception:
                return
        if client is None:
            return
        try:
            client.setex(
                self._cache_key(query, cache_scope),
                self.CACHE_TTL_SECONDS,
                json.dumps({"need": result.need, "reason": result.reason}, ensure_ascii=False),
            )
        except Exception:
            logger.debug("召回需求缓存写入失败（忽略）", exc_info=True)
