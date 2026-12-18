"""用户长期记忆召回（对话前注入 Agent 的 ``user_memory``）。

从 ``AssistantAgentService`` 中抽出为共享函数（现由该服务的 ``_start_user_memory_recall``
早启动、在注入点 ``result()`` 取回），
使首页助手与「我的应用/应用调试」等所有对话入口都能用同一套召回策略：
`用户记忆 + 应用工具插件与上下文` 里的「用户记忆」即由此提供。

设计约束（与原实现一致）：
- 记忆召回是"增强项"，绝不允许拖慢或阻断对话：守护线程 + 超时，
  超时/引擎关闭/依赖不可用一律返回空结果（fail-open）。
- System 1 走 Redis 缓存的 Memory Digest（快）；System 2 走
  MemoryRetriever（Neo4j BM25 + pgvector + Community 主题 + 图扩展）。
- 返回文本限制在 max_tokens 量级，避免挤占上下文窗口。
    历史（2026-10-05，真机）：摘要快路径 ~0ms；深检中位 0.48s、偶发尖峰 6s
    （嵌入/图查询抖动）。随查询理解改绑 DeepSeek（2026-12-19），等待预算由
    ``MemoryRecallPolicy.recall_budget_for_plan`` 按提问类型分档（外部 14s /
    普通 18s / 开放式回忆 20s / 深回忆 30s），超时仍返回已就绪的画像摘要。

选路与视图限定（意图分类 → 视图子集 → 摘要/深检顺序）统一收敛在
``MemoryRetriever.retrieve_for_chat``（D1 PolicyRouter 接线，2026-10-04），
机密放行与确认创建统一收敛在 ``confidential_gate``；用户侧与 admin 侧
（``admin_memory_recall``）共用这两个决策入口，本模块不重复实现。

机密记忆闸门（2026-10-05）
--------------------------
返回 ``MemoryRecallOutcome``（文本 + 结构化 withheld 条目 + 确认 id）：
- 普通记忆：直接注入，不做任何确认；
- 机密记忆（身份证/手机号/银行卡/密码/验证码/密钥）：默认不注入，命中则创建一条
  「读取确认」并随结果带出，由 SSE 出口发结构化确认卡片；用户在对话中明确确认
  或此前在卡片上授权过（Redis 白名单，TTL 内）则直接读取。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field

from internal.entity.memory_recall_entity import MemoryRecallOutcome

logger = logging.getLogger(__name__)


@dataclass
class MemoryRecallHandle:
    """已启动的召回（守护线程）句柄：``result()`` 在真正需要注入时取回结果。

    为什么要句柄：深检实测中位 0.48s、偶发数秒抖动。若在"需要注入"的那一刻才发起召回，
    抖动会直接变成用户等待（超预算还只能空手而归）；放在对话早期启动、在下游不可省的
    等待（指挥官 LLM 决策、工具装配）之后再 join，抖动被这段等待吸收。

    预算语义：``budget_seconds`` 是**从启动时刻算起的总预算**，不是"再等 N 秒"。
    下游决策耗时会被自动抵扣，慢召回不会在原本已经等过的时长上再叠加一整份超时；
    同时 ``_box`` 里预置了快速路径（画像摘要）结果，超时也会返回已就绪内容，
    不会因为深检变慢就把记忆整轮降级为空。
    """

    _thread: threading.Thread
    _box: dict = field(default_factory=dict)
    budget_seconds: float = 18.0
    intent: str = "unknown"

    def result(self, timeout: float | None = None) -> MemoryRecallOutcome:
        """等待至多剩余预算并返回召回结果；超时返回已就绪的兜底内容（fail-open）。"""
        import time as _time

        budget = float(self.budget_seconds if timeout is None else timeout)
        elapsed = _time.monotonic() - self._started_at if hasattr(self, "_started_at") else 0.0
        remaining = max(0.0, budget - elapsed)
        if self._thread.is_alive():
            self._thread.join(timeout=remaining)
        timed_out = self._thread.is_alive()
        if timed_out:
            logger.warning(
                "记忆召回超出预算 %.1fs（已等待 %.1fs），返回已就绪的画像摘要（如有）",
                budget,
                _time.monotonic() - self._started_at,
            )
            try:
                from internal.service.memory.metrics import memory_recall_timeout_total

                memory_recall_timeout_total.inc()
            except Exception:
                pass
        outcome = self._box.get("outcome")
        if outcome is None and self._box.get("deep_raw"):
            # 超时/竞态下 gate 未写 outcome：用已就绪的深检结果，别丢真实召回。
            outcome = MemoryRecallOutcome(text=str(self._box.get("deep_raw") or ""))
        outcome = outcome or MemoryRecallOutcome()
        if not getattr(self, "_recorded", False):
            self._recorded = True
            try:
                from internal.service.memory.recall_stats import record_recall

                record_recall(
                    intent=self.intent,
                    duration_ms=(_time.monotonic() - self._started_at) * 1000.0,
                    timed_out=timed_out,
                    has_text=bool(str(outcome.text or "").strip()),
                )
            except Exception:
                pass
        return outcome

    def __post_init__(self) -> None:
        import time as _time

        # dataclass 字段默认值在实例化时求值；用 __post_init__ 记录真实启动时刻。
        self._started_at = _time.monotonic()


def _started_noop_handle() -> MemoryRecallHandle:
    """已完成的空句柄（引擎关闭 / 空提问 / 线程启动异常时用），调用方无需判空。"""

    def _noop() -> None:
        return None

    thread = threading.Thread(target=_noop, daemon=True)
    thread.start()
    return MemoryRecallHandle(thread, {"outcome": MemoryRecallOutcome()})


def start_user_memory_recall(
    *,
    account_id,
    query: str,
    conversation_id: str = "",
    max_tokens: int = 1500,
) -> MemoryRecallHandle:
    """启动用户长期记忆召回（守护线程，立即返回，不阻塞）。

    与 ``recall_user_memory_for_chat`` 是同一实现的两个入口：本函数负责"启动"，
    句柄的 ``result()`` 负责"取回"。任何前置条件不满足都返回已完成的空句柄。
    """
    from internal.config.memory_settings import settings as memory_settings

    if not memory_settings.memory_engine_enabled:
        return _started_noop_handle()
    if not query or not str(query).strip():
        return _started_noop_handle()
    # 规则快路径：纯确认/寒暄/时间天气直接不检索（毫秒级，不花 embed/LLM）。
    # 语义判定（自我披露/连续性/个性化）在 recall_gate 里统一维护。
    try:
        from internal.service.memory.recall_gate import rule_need

        ruled = rule_need(str(query))
        if ruled is not None and ruled.skip:
            logger.info(
                "召回规则判定 none，跳过检索 query=%r reason=%s",
                str(query)[:30],
                ruled.reason,
            )
            return _started_noop_handle()
    except Exception:
        logger.debug("召回规则判定失败，继续正常召回", exc_info=True)

    from internal.entity.memory_owner_entity import MemoryOwnerKey
    from internal.service.memory.recall_policy import (
        GENERAL_RECALL_BUDGET_SECONDS,
        MemoryRecallPolicy,
    )

    owner_key = MemoryOwnerKey.for_user(account_id).to_key()
    char_budget = max(int(max_tokens) * 4, 500)
    # 预算按查询对记忆的依赖程度分档（外部资讯 14s / 普通 18s / 开放式回忆 20s /
    # 深回忆 30s），并把「画像摘要」先同步放进 box：深检超时也能返回已就绪内容，
    # 而不是整轮空。
    plan = None
    try:
        plan = MemoryRecallPolicy.build(query)
    except Exception:
        logger.warning("召回计划构建失败，使用默认预算", exc_info=True)
    budget_seconds = (
        MemoryRecallPolicy.recall_budget_for_plan(plan)
        if plan is not None
        else GENERAL_RECALL_BUDGET_SECONDS
    )
    box: dict = {
        "outcome": digest_partial_outcome(
            owner_key=owner_key, query=query, max_chars=char_budget, plan=plan
        )
    }

    def _do_retrieve() -> None:
        try:
            # 召回需求判定与检索**并行**（2026-11-15，用户要求）：
            # 此前每条消息都检索并注入，导致「问你好/问几点」也召回画像流水，
            # 模型复述成「我记得你之前提到过…」，牛头不对马嘴。
            # 现在先判 need（none / profile / full）：none 直接丢弃检索结果。
            # 并行保证总延迟 ≈ max(判定, 检索)，而不是两者相加。
            from concurrent.futures import ThreadPoolExecutor

            from internal.service.memory.recall_gate import NEED_PROFILE, MemoryRecallGate
            from internal.service.model_failover_context import propagate_context

            gate = MemoryRecallGate()
            with ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="mem-recall"
            ) as pool:
                f_gate = pool.submit(
                    propagate_context(gate.judge), query, cache_scope=str(owner_key)
                )
                f_recall = pool.submit(
                    propagate_context(_retrieve_memory),
                    owner_key=owner_key,
                    query=query,
                    max_chars=char_budget,
                    conversation_id=conversation_id,
                )

                # gate 判定（实测约 5.6s）可能比检索慢：先把已就绪的深检结果
                # 登记到 box，`result()` 超时路径据此返回**真实召回**而不是
                # 预置画像摘要（2026-11-28 审计：此前 gate 慢会丢掉已算好的结果，
                # 用户侧表现为「记忆召回时好时坏」）。
                def _stash_deep(fut) -> None:
                    try:
                        raw = fut.result()
                    except Exception:
                        return
                    if raw:
                        box["deep_raw"] = raw

                f_recall.add_done_callback(_stash_deep)
                need = f_gate.result()
                if need.skip:
                    logger.info(
                        "召回需求判定 none，跳过注入 query=%r reason=%s",
                        str(query or "")[:30],
                        need.reason,
                    )
                    box["outcome"] = MemoryRecallOutcome(text="")
                    f_recall.cancel()
                    return
                if need.need == NEED_PROFILE:
                    # profile = **只注入画像**（用户 2026-11-15 明确要求）：
                    # 读编译层摘要即可，不做多通道检索。此前 profile 与 full
                    # 走同一条检索，三档实际只实现了两档——通用任务
                    # （「帮我写个快速排序」）会召回一堆历史片段，正文却用不上。
                    logger.info(
                        "召回需求判定 profile，只注入画像 query=%r reason=%s",
                        str(query or "")[:30],
                        need.reason,
                    )
                    profile_outcome = _with_source_trace(
                        _profile_only_outcome(
                            owner_key=owner_key, max_chars=char_budget
                        ),
                        plan=plan,
                        owner_key=owner_key,
                        max_chars=char_budget,
                    )
                    # 画像档为空时**不回退深检**——那会破坏 profile 档的语义
                    # （「只注入画像、不跑多通道检索」，用户 2026-11-15 明确要求；
                    # 「帮我写个快速排序」会因此召回一堆无关历史片段）。
                    #
                    # 缓存真空（写入后 invalidate 已清、Celery 重建未完成）由写入侧
                    # 解决：`DigestManager.invalidate()` 派发 `refresh_memory_digest`
                    # 异步重建（秒级），见 `test_digest_refresh_dispatch.py`。
                    # 这里只记日志，便于区分「新用户无画像」与「缓存真空」。
                    if not str(profile_outcome.text or "").strip():
                        logger.info(
                            "画像档为空（新用户或缓存重建中）query=%r",
                            str(query or "")[:30],
                        )
                    box["outcome"] = profile_outcome
                    f_recall.cancel()
                    return
                box["outcome"] = _with_source_trace(
                    f_recall.result(),
                    plan=plan,
                    owner_key=owner_key,
                    max_chars=char_budget,
                )
                # full 档也要带上**硬约束**（2026-12-01 生产实测缺陷）。
                #
                # 为什么：full 档走深检（向量/词面/图扩展），而 `constraint`
                # 与 `health` 这两类**语义上「无论问什么都要遵守」**的事实，恰恰
                # 最容易被字面不同挡在门外。实测：
                #   记忆：「报价一律按平米算，不按天算」
                #   问「我报价怎么算的？」→ 深检不命中 → Agent 答「没存过」
                #   问「我报价按什么算」  → 命中 → 正确回答
                # 同一件事，换个词就答不上——这不是检索问题，是**约束类记忆本不该
                # 依赖相关性召回**（人脑也不会因为「正在想别的事」就忘记「我不能吃辣」）。
                #
                # 实现约束：
                # - 只取 `constraint` / `health` 两类的**前若干条**（硬上限，
                #   避免约束多时挤占上下文）；
                # - 从已构建好的 Digest 里按段截取，不额外查 Neo4j（零成本）；
                # - 失败静默（召回是增强项）。
                hard_rules = _hard_rule_segment(owner_key, max_chars=420)
                if hard_rules:
                    box["outcome"] = MemoryRecallOutcome(
                        text=(str(box["outcome"].text or "").rstrip()
                              + "\n\n" + hard_rules).strip()
                    )
        except Exception:
            logger.warning("对话记忆召回失败，静默降级（不影响主流程）", exc_info=True)

    try:
        from internal.service.model_failover_context import propagate_context

        worker = threading.Thread(target=propagate_context(_do_retrieve), daemon=True)
        worker.start()
    except Exception:
        logger.warning("记忆召回线程启动失败，降级为空结果", exc_info=True)
        return _started_noop_handle()
    return MemoryRecallHandle(
        worker,
        box,
        budget_seconds=budget_seconds,
        intent=str(getattr(plan, "intent", "unknown") or "unknown"),
    )


def _with_source_trace(
    outcome: MemoryRecallOutcome,
    *,
    plan,
    owner_key: str,
    max_chars: int,
) -> MemoryRecallOutcome:
    """自我指涉查询：追加「可核对的真实记录」段（失败不影响主链路）。

    为什么只在自我指涉时追加（2026-11-24 I-001）：用户问「你从哪看到的」时，
    画像 Digest 不含刚提到的日程/任务，模型会把真实数据当幻觉否认。这里补上
    未完成的定时任务与近 3 天日记，并标注「系统数据，非模型推断」。
    普通任务/外部资讯查询不追加，避免无关日程挤占上下文。
    """
    try:
        if plan is None or not bool(getattr(plan, "self_reference", False)):
            return outcome
        from internal.lib.runtime_context import app_session_scope
        from internal.service.memory.recall_source_trace import build_source_trace

        with app_session_scope():
            trace = build_source_trace(
                owner_key, topic_terms=getattr(plan, "topic_terms", ())
            )
        if not trace:
            return outcome
        base = str(outcome.text or "").strip()
        # 来源段是「自证」材料，不能被截断：先给正文留位，再追加完整来源段。
        room = max(int(max_chars) - len(trace) - 2, 0)
        if base and room:
            base = base[:room].rstrip()
        outcome.text = f"{base}\n\n{trace}".strip() if base else trace
        return outcome
    except Exception:
        logger.warning("自我指涉召回来源追溯失败（不影响主链路）", exc_info=True)
        return outcome


def digest_partial_outcome(
    *, owner_key: str, query: str, max_chars: int, plan=None
) -> MemoryRecallOutcome:
    """快速路径兜底：读取 Digest 并按召回计划判断是否可用于本次查询。

    只做一次 Redis 读取（毫秒级），不触碰 Neo4j/向量库；深检超出预算时由
    ``MemoryRecallHandle.result`` 返回这份结果，保证「记忆变多、深检变慢」不会
    让整轮记忆注入直接降级为空。不满足摘要闸门（无关主题/外部资讯）时返回空。

    自我指涉查询即使 Digest 为空/不可用，也追加来源追溯段（否则超时兜底时
    模型仍然拿不到任何可核对来源）。
    """
    try:
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import digest_has_substance

        if plan is None:
            plan = MemoryRecallPolicy.build(query)
        text = ""
        if plan.allow_digest_fallback:
            # 2026-12-19 修复：这里必须 allow_rebuild=False。此前调用默认 True，
            # Redis 缓存 miss（冷启动/刚清理后）会在召回启动线程之前同步重建
            # Digest（实测 38.1s，占满整轮预算），与本函数文档「只做一次 Redis
            # 读取、毫秒级」和召回 fail-open 约束直接冲突；缓存 miss 时返回空串，
            # 由深检线程正常检索，重建继续由写入侧 invalidate 的 Celery 任务负责。
            digest = (
                a._get_service(DigestManager).get_digest(
                    owner_key, allow_rebuild=False
                )
                or ""
            )
            if digest and digest_has_substance(digest) and plan.digest_allowed(digest):
                text = str(digest)[:max_chars]
        return _with_source_trace(
            MemoryRecallOutcome(text=text),
            plan=plan,
            owner_key=owner_key,
            max_chars=max_chars,
        )
    except Exception:
        return MemoryRecallOutcome()


def recall_user_memory_for_chat(
    *,
    account_id,
    query: str,
    conversation_id: str = "",
    max_wait_seconds: float | None = None,
    max_tokens: int = 1500,
) -> MemoryRecallOutcome:
    """召回用户长期记忆（同步入口：启动后立即等待）。

    与 ``start_user_memory_recall`` 共用同一实现；需要把召回延迟藏在下游等待后面时，
    改用"早启动 + 晚 ``result()``"的句柄形式（见 ``MemoryRecallHandle``）。

    Args:
        account_id: 账号 id；其主体键形态（见 ``MemoryOwnerKey.to_key()``）作为记忆系统归属键。
        query: 本轮用户提问，用于 System 2 语义检索。
        conversation_id: 会话 id（当前实现仅用于日志/未来扩展）。
        max_wait_seconds: 显式覆盖总预算；默认 None 使用
            ``MemoryRecallPolicy.recall_budget_seconds`` 的分档预算。
        max_tokens: 返回文本的 token 量级上限（按 4 字符/token 估算）。

    Returns:
        ``MemoryRecallOutcome``；任何异常或超时均返回已就绪的兜底内容（fail-open）。
    """
    return start_user_memory_recall(
        account_id=account_id,
        query=query,
        conversation_id=conversation_id,
        max_tokens=max_tokens,
    ).result(max_wait_seconds)


def _hard_rule_segment(owner_key: str, max_chars: int = 420) -> str:
    """从 Digest 里截出「硬约束」段（`约束` + `健康`），供 full 档常驻注入。

    ## 为什么（2026-12-01 生产实测）

    `constraint`（只接城西、只用立邦漆、报价按平米）与 `health`（胃炎忌辣、
    海鲜过敏）这两类事实的语义是「**无论问什么都要遵守**」，但 full 档走深检
    （向量/词面/图扩展），最容易被字面差异挡在门外。实测同一件事：

    | 问法 | 结果 |
    |---|---|
    | 「我报价**怎么算**的？」 | 深检不命中 → 「没存过」 |
    | 「我报价**按什么算**」 | 命中 → 正确 |

    换个词就答不上，这不是检索调参能解决的——**约束类记忆本不该依赖相关性召回**
    （人脑也不会因为正在想别的事就忘记「我不能吃辣」）。

    ## 实现约束

    - 只取 `- **约束**：` / `- **健康**：` 两行，各截前若干条（硬上限 `max_chars`）；
    - 从**已渲染的 Digest** 里截取，不额外查 Neo4j（零成本，缓存命中即读）；
    - 任何异常返回空串（召回是增强项，绝不阻断对话）。
    """
    try:
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager

        digest = a._get_service(DigestManager).get_digest(
            owner_key, allow_rebuild=False
        ) or ""
        if not digest:
            return ""
        # 格式容忍（2026-12-01 实测）：Digest 可能有两种形态——
        # 1. 模板拼接：`- **约束**：xxx`（带加粗）
        # 2. LLM 精炼：`## 业务约束` 段 + `- xxx` 列表，或无加粗的 `- 约束：xxx`
        # 只匹配第一种会**永远取不到**（实测：线上走的是 LLM 精炼版）。
        import re

        picked: list[str] = []
        # 形态 A：单行带分组名（`- **约束**：xxx` / `- 约束：xxx`）
        inline = re.compile(r"^[-*]\s*(?:\*\*)?(约束|健康)(?:\*\*)?[:：]\s*(.+)$")
        # 形态 B：分组标题 + 后续列表（`## 业务约束` 后紧跟 `- xxx`）
        heading = re.compile(r"^#{1,4}\s*(.*(?:约束|健康|限制).*)$")
        section = ""
        for raw in str(digest).split("\n"):
            line = raw.strip()
            if not line:
                continue
            m = inline.match(line)
            if m:
                label, body = m.group(1), m.group(2).strip()
                picked.append(f"- **{label}**：{body}")
                continue
            h = heading.match(line)
            if h:
                section = h.group(1)
                continue
            if line.startswith("## ") or line.startswith("# "):
                section = ""
                continue
            if section and line.startswith(("-", "*")):
                body = re.sub(r"^[-*]\s*", "", line).strip()
                if body:
                    picked.append(f"- **{section}**：{body}")
        if not picked:
            return ""
        text = "## 必须遵守的约束与健康限制\n\n" + "\n".join(picked)
        return text[:max_chars]
    except Exception:
        logger.debug("_hard_rule_segment: 读取失败（忽略）", exc_info=True)
        return ""


def _profile_only_outcome(*, owner_key: str, max_chars: int) -> MemoryRecallOutcome:
    """画像档：只读编译层摘要（用户画像/偏好），不做多通道检索。

    判定门 ``profile`` 的语义就是「只在上下文中注入用户画像」（用户 2026-11-15
    原话）。这里**刻意不走** ``digest_allowed`` 的主题闸门：画像注入本就不要求
    与当前问题同主题（写代码时同样需要知道用户偏好），而 Digest 是编译层产物、
    只含画像/摘要而非对话流水，注入不会带进无关事实。

    空摘要 → 空结果（新用户还没画像时，不编造）。
    """
    try:
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager

        digest = a._get_service(DigestManager).get_digest(
            owner_key, allow_rebuild=False
        ) or ""
        # 占位摘要（「用户画像：暂无 …」）不是实质内容：注入后会诱导模型回答
        # 「我没有你的记录」（2026-11-28 审计；与 digest_partial_outcome 同源闸门）。
        from internal.service.memory.retriever import digest_has_substance

        if not digest or not digest_has_substance(str(digest)):
            return MemoryRecallOutcome()
        return MemoryRecallOutcome(text=str(digest)[:max_chars])
    except Exception:
        logger.warning("画像档读取编译层摘要失败，降级为空", exc_info=True)
        return MemoryRecallOutcome()


def _recent_dialogue(conversation_id: str, rounds: int = 3) -> list[str]:
    """取该会话最近 ``rounds`` 轮对话（用户提问 **+ 助手回复**），用于指代消解。

    为什么必须带助手回复（2026-11-10 实测）：实体通常落在**助手上一句回答**里，
    而用户追问会省略它。只喂用户提问时，「A→B→C」链条在 B 处就断了——
    例如「我想去大理住5天，洱海边能做饭的民宿」→（助手回答民宿名）→
    「走路到湖边要多久？」；只给用户提问，消解只能得到原句，召回必然空手。

    失败一律返回空列表（fail-open）：没有历史就按单轮处理，绝不影响召回。
    """
    if not conversation_id:
        return []
    try:
        from internal.extension.database_extension import db
        from internal.model.conversation import Message
        from sqlalchemy import desc

        rows = (
            db.session.query(Message.query, Message.answer)
            .filter(
                Message.conversation_id == conversation_id,
                Message.is_deleted.is_(False),
            )
            .order_by(desc(Message.created_at))
            .limit(rounds + 1)
            .all()
        )
        pairs: list[list[str]] = []
        for query, answer in rows:
            turn = []
            if query and str(query).strip():
                turn.append("用户：" + str(query).strip()[:100])
            if answer and str(answer).strip():
                # 助手回复只留开头：实体/结论通常在最前面，长尾是解释
                turn.append("助手：" + str(answer).strip()[:160])
            if turn:
                pairs.append(turn)
        # 最近一条通常就是本轮（消息先落库再召回），去掉
        pairs = pairs[1:]
        ordered: list[str] = []
        for turn in reversed(pairs):
            ordered.extend(turn)
        return ordered
    except Exception:
        logger.warning("读取会话历史失败（按单轮处理）", exc_info=True)
        return []


def _retrieve_memory(
    *, owner_key: str, query: str, max_chars: int, conversation_id: str = ""
) -> MemoryRecallOutcome:
    """对话召回：策略路由与机密闸门都由共享入口决定，本函数只做依赖装配。

    ``DigestManager`` / ``MemoryReadConfirmationService`` 依赖注入，必须经 DI 取得
    （``DigestManager()`` 无参会缺 redis_client）——与 ``admin_memory_recall`` 同法。
    守护线程内必须用 ``app_session_scope``：退出时归还 session，否则检索开启的
    事务会以 ``idle in transaction`` 悬空占用连接。
    """
    from app.http import asgi_app as a
    from internal.lib.runtime_context import app_session_scope
    from internal.service.memory.confidential_gate import (
        gated_recall,
        resolve_confirmation_service,
    )
    from internal.service.memory.digest_manager import DigestManager
    from internal.service.memory.retriever import MemoryRetriever
    from internal.service.memory.sensitivity import is_read_confirmation

    with app_session_scope():
        digest_manager = a._get_service(DigestManager)
        # fail-open：确认服务取不到时只退化为"无卡片"，召回本身照常进行
        confirmations = resolve_confirmation_service(a._get_service)
        retriever = MemoryRetriever(digest_manager=digest_manager)
        return gated_recall(
            retriever=retriever,
            confirmations=confirmations,
            owner_key=owner_key,
            query=query,
            max_chars=max_chars,
            is_read_confirmation=is_read_confirmation,
            history=_recent_dialogue(conversation_id),
        )
