"""Memory Digest 管理器（DigestManager）。

维护用户记忆摘要视图，由 Neo4j 重建 + Redis 缓存。
Digest 包含用户画像（含显式陈述分组）、已习得技能、近期事件、待办任务，作为
System 1 快速路径与对话 system prompt 注入的数据源。

显式陈述分组渲染（记忆写入优化）:
    用户画像部分整合显式陈述记忆，按 category + polarity 分组为
    偏好/厌恶/习惯/身份/目标/能力 六组展示，无 token 预算硬限制（用户体验优先）。

缓存策略:
    - Redis 缓存键: ``memory:digest:v2:{owner_key}``（用户主体为裸 UUID，见
      ``MemoryOwnerKey.to_key()``；``v2`` 是**输出格式版本**，格式升级时递增即可
      让旧格式缓存自然失效、按需重建，无需清空用户记忆），TTL 默认 86400s（1 天兜底）
    - 缓存命中直接返回，miss 则从 Neo4j 重建
    - 变更驱动失效：记忆写入/编辑/删除/降权/巩固完成后调用 ``invalidate``
      主动删除缓存，未变更时长期复用，避免重复消耗 token 重建

输出格式:
    - 模板拼接与 LLM 精炼两条路径都必须产出 Markdown（``#`` / ``##`` 标题 + ``-`` 列表），
      前端 ``/memory`` 摘要页按 Markdown 渲染；LLM 结果若不满足 Markdown 契约则回退模板。

降级策略:
    - Redis 不可用时直接走 Neo4j 重建
    - Neo4j 不可用时返回空字符串
    - LLM 渲染异常时使用模板拼接（不调 LLM）

设计参考:
    docs/prd/memory-system/02-storage-and-retrieval.md §6.5
    docs/prd/memory-system/execution/03-track-b-storage-retrieval.md B6
    docs/prd/memory-write-optimization-design.md §5.8
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime

from dataclasses import dataclass
from injector import inject
from redis import Redis

from internal.config.memory_settings import settings
from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.lib.relative_time import business_date_text
from internal.service.language_model_service import LanguageModelService
from internal.service.memory.metrics import MetricsCollector

logger = logging.getLogger(__name__)


def _profile_weight(record, *, now=None) -> float:
    """画像条目权重：近期优先 + 显著性加成。

    weight = (0.5 + salience) / (1 + age_days / 180)
    - 90 天前的条目权重约为近期的一半；
    - 高显著事件在同等年龄下更靠前。

    ⚠️ **只用于截断候选，不用于决定变化叙事的新旧顺序**（2026-12-01 修复）。
    见 `_profile_sort_key`。
    """
    from datetime import UTC, datetime

    if now is None:
        now = datetime.now(UTC)
    created = record.get("created_at")
    age_days = 0.0
    try:
        if isinstance(created, str):
            created = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            age_days = max((now - created).total_seconds() / 86400.0, 0.0)
    except (TypeError, ValueError):
        age_days = 0.0
    try:
        salience = max(0.0, min(1.0, float(record.get("salience_score") or 0.0)))
    except (TypeError, ValueError):
        salience = 0.0
    return (0.5 + salience) / (1.0 + age_days / 180.0)


def _profile_sort_key(record, *, now=None) -> float:
    """画像条目排序键：**严格时间序**（变化叙事判定「现在/此前」的唯一依据）。

    ## 为什么不能只用 `_profile_weight`（2026-12-01 生产实测缺陷）

    `_profile_weight = (0.5 + salience) / (1 + age_days/180)` 把显著性与时间
    揉成一个浮点数。同一天写入的多条记忆 age_days 完全相同，权重差异只来自
    salience——于是「特别爱吃辣」（显式快路径 salience=1.0）会排在
    「现在基本不吃辣了」**之前**。

    变化叙事据此把前者当「现在」、后者当「此前」，输出：
    ```
    现在：特别爱吃辣、无辣不欢
    此前：原本特别爱吃辣，但因胃不好目前基本不吃辣了
    ```
    ——**时序完全颠倒**。用户原话要求的正是「不然模型分不清先爱吃辣还是先不爱吃辣」。

    ## 为什么 tiebreak 也不用 salience

    同一时刻的两条记忆，谁更新？**数据里没有答案**——用 salience 猜会让
    「情感强烈的旧事实」冒充「现在」。因此 tiebreak 交给 Python 稳定排序：
    保持 Cypher `ORDER BY created_at DESC` 的原始顺序，可复现、不臆测。
    """
    from datetime import UTC, datetime

    if now is None:
        now = datetime.now(UTC)
    created = record.get("created_at")
    try:
        if isinstance(created, str):
            created = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            return created.timestamp()
    except (TypeError, ValueError):
        pass
    return 0.0

# Digest 输出格式版本：参与 Redis 缓存键。
# 模板/精炼 prompt 的输出格式变更时递增，旧格式缓存自然 miss 重建；
# 不要为此清空用户记忆或全量 FLUSH。
DIGEST_FORMAT_VERSION = "v2"

# Markdown 契约：必须有 ATX 标题行（# / ## / ...）
_MARKDOWN_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+\S", re.MULTILINE)
# 旧格式标记：【分组】 与 == 分组 ==（只用于校验 LLM 结果，不用于改写）
_LEGACY_DIGEST_MARKER_RE = re.compile(r"【[^】\n]*】|^[ \t]*==.*==[ \t]*$", re.MULTILINE)


def build_digest_cache_key(owner_key: str) -> str:
    """构造 Digest 缓存键（唯一入口，写入与治理侧清理共用）。

    结构：``{cache_key_prefix}{DIGEST_FORMAT_VERSION}:{owner_key}``，
    例如 ``memory:digest:v2:{裸uuid}``。
    """
    return f"{settings.digest.cache_key_prefix}{DIGEST_FORMAT_VERSION}:{owner_key}"


def is_markdown_digest(text: str) -> bool:
    """判断文本是否满足 Digest 的 Markdown 输出契约。

    契约：至少一个 ATX 标题行，且不含 ``【】`` / ``== x ==`` 这类旧分节标记，
    也不允许把整篇内容包进代码块。
    """
    if not text or "```" in text or not _MARKDOWN_HEADING_RE.search(text):
        return False
    return _LEGACY_DIGEST_MARKER_RE.search(text) is None


@inject
@dataclass
class DigestManager:
    """Memory Digest 管理器。

    依赖注入:
        redis_client: Redis 实例（缓存层）
        Neo4j 驱动通过 ``current_app.extensions['neo4j']`` 获取，不在构造函数注入
    """

    redis_client: Redis

    # =========================================================
    # 主入口
    # =========================================================

    def get_digest(self, owner_key: str, *, allow_rebuild: bool = True) -> str:
        """先查 Redis 缓存；miss 时按 ``allow_rebuild`` 决定是否同步重建。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID，见 ``MemoryOwnerKey``）
            allow_rebuild: 是否允许缓存 miss 时**同步**重建（默认 True，保持既有语义）。
                **召回链路必须传 False**（2026-11-14 实测）：重建要 14–21s（Neo4j
                六段查询），而 `_system1_fast_path` 在召回主路径上——同步重建等于
                把简单查询从「命中 0.3ms」拖到「14s」。miss 时返回空串让调用方走
                深检（2.5s），重建交给 Celery（`invalidate` 已改为投递刷新任务）。

        Returns:
            Digest 文本字符串，不可用时返回空字符串
        """
        cache_key = self._cache_key(owner_key)

        # 1. 查 Redis 缓存
        try:
            cached = self.redis_client.get(cache_key)
            if cached is not None:
                MetricsCollector.record_digest_cache(hit=True)
                if isinstance(cached, bytes):
                    cached = cached.decode("utf-8")
                data = json.loads(cached)
                return data.get("text", "")
        except Exception:
            logger.warning(
                "get_digest: Redis 缓存读取失败 owner=%s，将走重建路径",
                owner_key,
                exc_info=True,
            )

        # 2. 缓存 miss
        MetricsCollector.record_digest_cache(hit=False)
        if not allow_rebuild:
            return ""
        try:
            return self.update_digest(owner_key)
        except Exception:
            logger.warning(
                "get_digest: 重建 Digest 失败 owner=%s", owner_key, exc_info=True
            )
            return ""

    def invalidate(self, owner_key: str, *, schedule_refresh: bool = True) -> None:
        """主动失效用户 Digest 缓存（内容变更后调用），并**派发后台重建**。

        ## 为什么必须派发（2026-12-01 生产实测断链）

        这个方法的注释从 2026-11-14 起就写着「改为投递 Celery 任务在 memory
        队列刷新」，但**函数体只删缓存、从未派发**——`schedule_refresh` 参数
        声明了却完全没用，`refresh_memory_digest` 任务注册了却没有任何调用方
        （AGENTS.md 所说的典型「任务无派发点」断链）。

        实测后果：

        | 步骤 | Digest 长度 |
        |---|---|
        | invalidate 前 | 809 |
        | **invalidate 后（allow_rebuild=False）** | **0** ← 召回链路实际拿到的 |
        | 等 3 秒后 | **仍为 0**（无人补） |

        即：**每写入一条记忆，画像缓存就被清空，且在用户下一次对话前不会自动
        重建**。召回链路为了不阻塞 14–21s 必须传 `allow_rebuild=False`，于是
        拿到空画像 → Agent 回答「我这边没有记录」。

        ## 时序设计

        1. 先删缓存（立即生效，避免读到旧内容）；
        2. 再派发 Celery 任务重建（秒级完成，赶在用户下一轮提问前填好）。

        派发失败**不影响删除**：下次 `allow_rebuild=True` 的调用方（如记忆
        摘要页）仍会同步重建，只是退回改造前的行为。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID，见 ``MemoryOwnerKey``）
            schedule_refresh: 是否派发后台重建；批量操作（如全量巩固）传 False
                可避免 N 次重建，由调用方在收尾时统一触发一次。
        """
        try:
            self.redis_client.delete(self._cache_key(owner_key))
        except Exception:
            logger.warning(
                "invalidate: Redis 缓存删除失败 owner=%s", owner_key, exc_info=True
            )

        if not schedule_refresh:
            return
        # 去重：一轮对话可能写入多条记忆，每次都派发会让 worker 重复重建
        # （重建要查 Neo4j 六段，14–21s）。用 Redis SETNX 保证同一用户在
        # 短窗口内只排一次。
        #
        # 窗口取 30s：重建本身秒级（异步、不阻塞召回），30s 足够覆盖
        # 「一轮对话的多次写入」，又不会让用户等太久才看到新画像。
        try:
            if not self.redis_client.set(
                self._refresh_pending_key(owner_key), "1", nx=True, ex=30
            ):
                return
        except Exception:
            # Redis 不可用时不去重（宁可重复重建，也不要漏掉刷新）
            logger.debug("invalidate: 刷新去重锁失败，继续派发", exc_info=True)

        try:
            # 用 `celery_app.send_task` 显式投递，**不用** `refresh_memory_digest.delay()`。
            #
            # 为什么（2026-12-01 生产实测）：`@shared_task` 在非 worker 进程里
            # 创建的是 **Proxy**（惰性代理），只有绑定到「当前 Celery app」时
            # `.delay()` 才会真正发送。API/Celery worker 通过 `imports` 加载本模块
            # 时，Proxy 可能尚未绑定 → `.delay()` 静默不发送、不抛异常。
            #
            # 实测症状：`invalidate()` 调用成功、去重锁拿到、队列长度为 0、
            # worker 侧 `inspect registered` 能看到任务，但任务永远不执行
            # （日志里连 "received" 都没有）。改用 send_task 显式指定队列后正常。
            from app.http.celery_app import celery_app

            # INFO 级必现日志：确认派发真的走到了（此前无法区分「没调用」
            # 「调用失败」「投递成功但 worker 没执行」三种情况）。
            sent = celery_app.send_task(
                "internal.task.memory_write_tasks.refresh_memory_digest",
                args=[str(owner_key)],
                queue="memory",
            )
            logger.info(
                "invalidate: 已派发 Digest 重建 owner=%s task_id=%s",
                str(owner_key)[:12],
                getattr(sent, "id", "?"),
            )
        except Exception:
            # broker 不可用/循环导入：静默降级为「下次显式重建」
            logger.warning(
                "invalidate: 派发 Digest 重建任务失败 owner=%s（降级为下次显式重建）",
                owner_key,
                exc_info=True,
            )

    @staticmethod
    def _refresh_pending_key(owner_key: str) -> str:
        """去重锁的 Redis key（唯一权威：invalidate 与任务释放共用）。"""
        return f"memory:digest:refresh_pending:{owner_key}"

    def release_refresh_lock(self, owner_key: str) -> None:
        """释放刷新去重锁（由 `refresh_memory_digest` 任务在 finally 调用）。

        为什么要释放而不是等自然过期：重建完成后到来的新写入应能**立刻**再次
        触发刷新；否则 30s 窗口内的写入会被静默吞掉，画像滞后。
        失败也释放——下一次写入重新派发，比「静默不刷新」安全。
        """
        try:
            self.redis_client.delete(self._refresh_pending_key(owner_key))
        except Exception:
            logger.debug("释放 Digest 刷新去重锁失败（锁会自然过期）", exc_info=True)

    def update_digest(self, owner_key: str) -> str:
        """从 Neo4j 查 4 部分 → 渲染 → 写 Redis。

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID，见 ``MemoryOwnerKey``）

        Returns:
            渲染后的 Digest 文本
        """
        # 1. 从 Neo4j 拉取数据（含显式陈述分组）
        #
        # 2026-10-19：**不再把「最近 10 条 Episode」塞进 Digest**。那些 Episode 曾是
        # 每条回复的摘要（对话日志），而对话本身已带最近 20 条历史 → 同一段话进两遍。
        # 现在日记走独立 Diary 层（按时间查询、不进 Digest），长期 Episode 只在
        # 深检/情景类问题里检索。Digest 只保留稳定画像与任务。
        profile = self._fetch_profile(owner_key)
        relationship = self._fetch_relationship(owner_key)
        skills = self._fetch_skills(owner_key)
        # 近期事件段只留一句指引（不再把最近 10 条对话摘要塞进来，避免与 history 重复）
        events = "（近期活动按时间记录在日记中；需要回顾时直接问「我今天/最近做了什么」）"
        tasks = self._fetch_tasks(owner_key)
        themes = self._fetch_themes(owner_key)

        # 2. 渲染 Digest
        digest_text = self._render_digest(
            profile, skills, events, tasks, themes, relationship
        )

        # 3. Token 计数与截断（enforce_token_limit=False 时不截断，用户体验优先）
        token_count = self._count_tokens(digest_text)
        max_tokens = settings.digest.max_tokens
        if settings.digest.enforce_token_limit and token_count > max_tokens:
            digest_text = self._truncate_digest(
                digest_text, profile, skills, events, tasks, themes, max_tokens
            )
            token_count = self._count_tokens(digest_text)

        # 4. 基因5: 检查并注入 Nudge Prompt（§2.6）
        # Nudge Prompt 在截断后追加，确保不被截断。读取后自动消费（删除），
        # 每条 Nudge 只注入一次。Agent 看到后可自主调用 memory_add 记录有价值信息。
        try:
            from internal.service.memory.post_execution_hook import NudgeEvaluator

            nudge_prompt = NudgeEvaluator.consume_nudge_prompt(owner_key)
            if nudge_prompt:
                digest_text += f"\n\n{nudge_prompt}"
                token_count = self._count_tokens(digest_text)
        except Exception:
            logger.warning("Nudge Prompt 注入失败", exc_info=True)

        # 5. 写 Redis 缓存
        cache_key = self._cache_key(owner_key)
        cache_data = json.dumps(
            {
                "text": digest_text,
                "tokens": token_count,
                "updated_at": datetime.now(UTC).isoformat(),
                "format_version": DIGEST_FORMAT_VERSION,
            },
            ensure_ascii=False,
        )
        try:
            self.redis_client.set(
                cache_key,
                cache_data,
                ex=settings.digest.cache_ttl_seconds,
            )
        except Exception:
            logger.warning(
                "update_digest: Redis 缓存写入失败 owner=%s", owner_key, exc_info=True
            )

        return digest_text

    # =========================================================
    # Neo4j 数据拉取
    # =========================================================

    def _fetch_profile(self, owner_key: str) -> str:
        """查用户画像（显式陈述通道优先，落库画像兜底）。

        无数据返回 "暂无用户画像数据"。

        ## 为什么显式陈述通道优先（2026-12-01 修复）

        两条通道能力不同：

        | 通道 | 数据源 | 时间轴 | 变化叙事 |
        |---|---|---|---|
        | 显式陈述（`_fetch_explicit_memories`） | `Episode.explicit_*` 属性 | ✅ 有 `created_at` | ✅ 「现在：B；此前：A（记录于…）」 |
        | 落库画像（`get_profile_text`） | `Trait`/`Preference` 节点 | ❌ 无时间 | ❌ 同主题并列 |

        原实现「落库非空就直接 return」让落库通道**短路**了显式通道，生产实测
        画像退化成同主题三条并列（「特别爱吃辣」「原本爱吃辣但胃不好」「用户表示
        自己特别爱吃辣」），模型无法判断先后——正是用户明确指出的缺陷：
        「不然模型分不清先爱吃辣还是先不爱吃辣」。

        改为显式通道优先后：有显式陈述就用带时间轴的版本；显式通道为空
        （如只有 Agent 写入的画像）才回退落库通道。

        落库同步（`sync_from_explicit_episodes`）仍然执行——它维护
        `Trait`/`Preference` 节点供 `ProfileGraphService` 的其它读路径使用，
        与「用哪条通道渲染 digest」是两件事。
        """
        stored = ""
        if settings.consolidation.profile_enabled:
            try:
                from internal.service.memory.profile_graph import ProfileGraphService

                profile_service = ProfileGraphService(neo4j_driver=self._get_driver())
                # sync 只扫 explicit_category 非空的 Episode，且幂等；
                # Digest 有 Redis 缓存 + 变更失效，重建频率可控。
                profile_service.sync_from_explicit_episodes(owner_key)
                stored = profile_service.get_profile_text(owner_key)
            except Exception:
                logger.warning(
                    "_fetch_profile: Profile 落库同步失败，继续走显式通道", exc_info=True
                )

        parts = []

        # 1. 显式陈述分组渲染（带时间轴 + 变化叙事，优先）
        explicit_profile = self._fetch_explicit_memories(owner_key)
        if explicit_profile:
            parts.append(explicit_profile)

        # 2. 落库画像兜底：仅当显式通道为空时使用（它没有时间轴）
        if not explicit_profile and stored:
            parts.append(stored)

        # 3. Entity 画像补充
        entity_profile = self._fetch_entity_profile(owner_key)
        if entity_profile and entity_profile != "暂无用户画像数据":
            parts.append(entity_profile)

        return "\n".join(parts) if parts else "暂无用户画像数据"

    def _fetch_explicit_memories(self, owner_key: str) -> str:
        """查询带 explicit_category 属性的 Episode 节点，按 category + polarity 分组渲染。

        Cypher 过滤 t_invalidated_at IS NULL，排除已被写时冲突解决标记的失效记忆。
        无数据返回空字符串。
        """
        driver = self._get_driver()
        if driver is None:
            return ""

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (e:Episode)
            WHERE {owner.neo4j_filter_condition("e")}
              AND e.explicit_category IS NOT NULL
              AND coalesce(e.sensitivity, 'normal') <> 'confidential'
              AND e.t_invalidated_at IS NULL
              AND e.is_active <> false
              AND (e.status IS NULL OR NOT (e.status IN ['superseded', 'deprecated']))
            RETURN e.explicit_category AS category,
                   e.explicit_polarity AS polarity,
                   e.content AS content,
                   e.summary AS summary,
                   e.created_at AS created_at,
                   e.salience_score AS salience_score
            ORDER BY e.created_at DESC
            LIMIT $limit
            """
            limit = int(settings.digest.explicit_max_items)
            with driver.session() as session:
                result = session.run(
                    cypher,
                    # 多取候选，按「近期 + 显著性」加权后再截断：
                    # 只按 created_at DESC LIMIT 会让三年前的旧偏好一直占位。
                    {"limit": max(limit * 4, limit), **owner.neo4j_props()},
                )
                records = list(result)

            if not records:
                return ""

            records.sort(key=lambda record: _profile_weight(record), reverse=True)
            # 截断用「近期 + 显著性」加权（避免三年前的旧偏好挤走当前偏好），
            # 但**渲染前必须按严格时间序重排**——变化叙事的「现在/此前」判定
            # 依赖真实先后，不能被显著性干扰（2026-12-01 生产实测时序颠倒）。
            kept = records[:limit]
            kept.sort(key=_profile_sort_key, reverse=True)
            return self._render_explicit_profile(kept)
        except Exception:
            logger.warning("_fetch_explicit_memories: 查询失败", exc_info=True)
            return ""

    @staticmethod
    def _render_explicit_profile(records: list) -> str:
        """按 category 分组渲染显式陈述为结构化文本。

        分组按 **category**（不是 category+polarity）：正负偏好必须同组，
        否则变化叙事无法合并（2026-12-01 修复）。

        2026-12-01 新增三组：健康 / 关系 / 约束——生产语料实测这三类内容
        此前被迫塞进偏好或身份，导致「胃炎」「手下五个人」「只用立邦漆」
        与真正的喜好混在一起，模型分不清哪条是不可协商的。
        """
        groups: dict[str, list[str]] = {
            "偏好": [],
            "厌恶": [],
            "习惯": [],
            "身份": [],
            "目标": [],
            "能力": [],
            "健康": [],
            "关系": [],
            "约束": [],
        }

        for record in records:
            category = record.get("category", "") or ""
            polarity = record.get("polarity", "") or ""
            summary = record.get("summary") or record.get("content") or ""

            if not summary:
                continue
            # 记录日期锚点（2026-11-24 I-001）：条目里的「后天/下周一」只有在
            # 知道「哪一天记的」时才能换算；否则模型会自己算出错误日期。
            #
            # 2026-12-01 修复：日期**不再拼进 text**，而是作为独立字段交给
            # `_render_with_change_narrative` 统一挂载。此前把日期拼进 text、
            # 渲染时又按 `recorded` 追加一次，生产实测输出
            # 「…（记录于 2026-12-01）（记录于 2026-12-01）」嵌套重复。
            recorded = business_date_text(record.get("created_at"))

            # 收集「结构化的条目」而不是直接拼字符串：后面要按主题归并成
            # 「以前 A → 后来 B」的变化叙事（2026-11-30 用户要求）。
            item = {
                "text": summary,
                "recorded": recorded,
                "created_at": record.get("created_at"),
                "category": category,
                "polarity": polarity,
            }
            # 分组必须按 **category**，不能按 polarity 拆（2026-12-01 修复）。
            #
            # ## 缺陷（生产实测）
            #
            # 原实现把「preference + negative」放进「厌恶」组、正向偏好放进
            # 「偏好」组。而变化叙事只在**组内**聚类 → 「爱吃辣」(偏好组) 与
            # 「不吃辣了」(厌恶组) 永远无法合并，模型只能看到两条孤立事实。
            #
            # 用户原话要求的「我记得你以前很爱吃辣，但是最近不爱吃了」因此
            # 无法实现——即使 polarity 判对了也不行。
            #
            # ## 修法
            #
            # 同 category 归同组（preference 与 aversion 仍分开，因为
            # 「讨厌被推销」和「爱吃辣」是两件不同的事）；polarity 交给
            # 变化叙事判断谁是现在、谁是此前（时间序 + 语义都具备）。
            if category == "aversion":
                groups["厌恶"].append(item)
            elif category == "preference":
                groups["偏好"].append(item)
            elif category == "habit":
                groups["习惯"].append(item)
            elif category == "identity":
                groups["身份"].append(item)
            elif category == "goal":
                groups["目标"].append(item)
            elif category == "capability":
                groups["能力"].append(item)
            elif category == "health":
                groups["健康"].append(item)
            elif category == "relationship":
                groups["关系"].append(item)
            elif category == "constraint":
                groups["约束"].append(item)
            elif category == "meta_instruction":
                # 元指令归入偏好组
                groups["偏好"].append(item)

        lines = []
        for group_name, items in groups.items():
            if not items:
                continue
            rendered = _render_with_change_narrative(items)
            # Markdown 列表 + 加粗分组名（前端 /memory 摘要页按 Markdown 渲染）
            lines.append(f"- **{group_name}**：{'、'.join(rendered)}")

        return chr(10).join(lines)


    def _fetch_entity_profile(self, owner_key: str) -> str:
        """查 Entity 画像（type='person' 或 'profile'），作为显式陈述的补充。

        无数据返回 "暂无用户画像数据"。
        """
        driver = self._get_driver()
        if driver is None:
            return "暂无用户画像数据"

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (e:Entity)
            WHERE {owner.neo4j_filter_condition("e")}
              AND e.type IN ['person', 'profile', 'user']
              AND e.is_active <> false
            RETURN e.name AS name, e.summary AS summary
            LIMIT $limit
            """
            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"limit": settings.digest.profile_max_items, **owner.neo4j_props()},
                )
                records = list(result)

            if not records:
                return "暂无用户画像数据"

            lines = []
            for record in records:
                name = record.get("name", "")
                summary = record.get("summary", "")
                if summary:
                    lines.append(f"- {name}: {summary[:100]}")
                else:
                    lines.append(f"- {name}")

            return "\n".join(lines) if lines else "暂无用户画像数据"
        except Exception:
            logger.warning("_fetch_entity_profile: 查询失败", exc_info=True)
            return "暂无用户画像数据"

    def _fetch_skills(self, owner_key: str) -> str:
        """查活跃技能 Tier0 摘要（基因2, §8.6）。

        Tier0 只注入 name + description + use_count，不加载 template/parameters，
        控制 context 成本。Agent 可通过 ``get_skill_detail`` 工具按需加载 Tier1/Tier2。

        优先从 Redis 缓存读取（key: skill:pool:{owner_key}，用户主体为裸 UUID）。
        无数据返回 "暂无已习得技能"。
        """
        # 优先从 Redis 缓存读取
        if self.redis_client is not None:
            try:
                cached = self.redis_client.get(f"skill:pool:{owner_key}")
                if cached:
                    cached_text = cached.decode("utf-8") if isinstance(cached, bytes) else cached
                    if cached_text:
                        return cached_text
            except Exception:
                logger.warning("_fetch_skills: Redis 缓存读取失败", exc_info=True)

        driver = self._get_driver()
        if driver is None:
            return "暂无已习得技能"

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            # Tier0: 只查摘要字段，不查 template（减少查询开销与 context 占用）
            cypher = f"""
            MATCH (s:Skill)
            WHERE {owner.neo4j_filter_condition("s")}
              AND s.status IN ['active', 'emerging']
              AND s.is_active <> false
            RETURN s.name AS name, s.description AS description,
                   s.use_count AS use_count
            ORDER BY CASE s.status WHEN 'active' THEN 0 ELSE 1 END,
                     s.maturity DESC, s.use_count DESC
            LIMIT $limit
            """
            tier0_max = settings.digest.skill_tier0_max_items
            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"limit": tier0_max, **owner.neo4j_props()},
                )
                records = list(result)

            if not records:
                return "暂无已习得技能"

            lines = []
            for record in records:
                name = record.get("name", "")
                desc = record.get("description", "")
                count = record.get("use_count", 0)
                if desc:
                    lines.append(f"- {name}: {desc} (使用: {count}次)")
                else:
                    lines.append(f"- {name} (使用: {count}次)")

            # Tier0 提示：引导 Agent 使用 get_skill_detail 工具加载详情
            if lines:
                lines.append("（如需技能模板与参数详情，调用 get_skill_detail 工具）")

            skills_text = "\n".join(lines) if lines else "暂无已习得技能"

            # 写回 Redis 缓存（TTL 5min）
            if self.redis_client is not None:
                try:
                    self.redis_client.setex(f"skill:pool:{owner_key}", 300, skills_text)
                except Exception:
                    logger.warning("_fetch_skills: Redis 缓存写入失败", exc_info=True)

            return skills_text
        except Exception:
            logger.warning("_fetch_skills: 查询失败", exc_info=True)
            return "暂无已习得技能"

    def get_skill_detail(self, owner_key: str, skill_name: str, tier: int = 1) -> str:
        """基因2: 按需加载技能详情（Tier1/Tier2, §8.6）。

        与 ``_fetch_skills``（Tier0 摘要注入）配合实现 Progressive Disclosure：
        - Tier0: Digest 注入 name + description + use_count（每轮对话自动）
        - Tier1: Agent 调用本方法查看 template + parameters（按需）
        - Tier2: Agent 调用本方法查看 source_memories + 相关 Episode（深度按需）

        Args:
            owner_key: 记忆主体键（用户主体为裸 UUID，见 ``MemoryOwnerKey``）
            skill_name: 技能名称（支持 CONTAINS 模糊匹配）
            tier: 加载层级（1=模板+参数，2=模板+参数+来源记忆）

        Returns:
            技能详情文本，未找到返回提示信息
        """
        driver = self._get_driver()
        if driver is None:
            return "技能详情不可用：图存储未连接"

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            if tier <= 1:
                # Tier1: template + parameters
                cypher = f"""
                MATCH (s:Skill)
                WHERE {owner.neo4j_filter_condition("s")}
                  AND s.status IN ['active', 'emerging']
                  AND s.name CONTAINS $skill_name
                RETURN s.id AS skill_id, s.name AS name,
                       s.description AS description,
                       s.template AS template, s.parameters AS parameters,
                       s.use_count AS use_count, s.maturity AS maturity
                LIMIT 1
                """
            else:
                # Tier2: template + parameters + source_memories
                cypher = f"""
                MATCH (s:Skill)
                WHERE {owner.neo4j_filter_condition("s")}
                  AND s.status IN ['active', 'emerging']
                  AND s.name CONTAINS $skill_name
                RETURN s.id AS skill_id, s.name AS name,
                       s.description AS description,
                       s.template AS template, s.parameters AS parameters,
                       s.use_count AS use_count, s.maturity AS maturity,
                       s.source_memories AS source_memories
                LIMIT 1
                """

            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"skill_name": skill_name[:50], **owner.neo4j_props()},
                )
                record = result.single()

            if record is None:
                return f"未找到名称包含 '{skill_name}' 的技能"

            # 真实使用计数：只有 Agent 主动加载技能详情才算 use，Digest 曝光不算。
            skill_id = str(record.get("skill_id") or "")
            if skill_id:
                try:
                    from internal.service.memory.skill_emergence import SkillEmergence

                    SkillEmergence(redis_client=self.redis_client).bump_use(
                        owner_key, skill_id
                    )
                except Exception:
                    logger.warning("get_skill_detail: bump_use 失败", exc_info=True)

            name = record.get("name", "")
            desc = record.get("description", "")
            template = record.get("template", "")
            parameters = record.get("parameters", [])
            if isinstance(parameters, str):
                # Neo4j 属性不支持 list[map]，SkillEmergence 以 JSON 字符串落库
                try:
                    parameters = json.loads(parameters)
                except (ValueError, TypeError):
                    parameters = []
            use_count = record.get("use_count", 0)
            maturity = record.get("maturity", 0.0)

            lines = [
                f"技能: {name}",
                f"描述: {desc}",
                f"使用次数: {use_count}, 成熟度: {maturity:.2f}",
            ]

            if template:
                lines.append(f"模板:\n{template}")

            if parameters:
                param_text = self._format_parameters(parameters)
                if param_text:
                    lines.append(f"参数:\n{param_text}")

            # Tier2: 加载 source_memories 内容
            if tier >= 2:
                source_memories = record.get("source_memories", [])
                if source_memories:
                    memory_texts = self._fetch_memory_contents(source_memories[:5])
                    if memory_texts:
                        lines.append(f"来源记忆:\n{memory_texts}")

            return "\n".join(lines)
        except Exception:
            logger.warning("get_skill_detail: 查询失败", exc_info=True)
            return "技能详情查询失败"

    @staticmethod
    def _format_parameters(parameters) -> str:
        """格式化参数列表为文本。"""
        if not parameters:
            return ""
        try:
            if isinstance(parameters, str):
                params = json.loads(parameters)
            else:
                params = parameters
            if not isinstance(params, list):
                return str(params)
            lines = []
            for p in params:
                if isinstance(p, dict):
                    name = p.get("name", "")
                    ptype = p.get("type", "")
                    pdesc = p.get("description", "")
                    lines.append(f"  - {name} ({ptype}): {pdesc}")
                else:
                    lines.append(f"  - {p}")
            return "\n".join(lines)
        except Exception:
            return str(parameters)

    def _fetch_memory_contents(self, memory_ids: list[str]) -> str:
        """批量获取记忆节点内容（用于 Tier2 深度加载）。"""
        if not memory_ids:
            return ""
        driver = self._get_driver()
        if driver is None:
            return ""
        try:
            cypher = """
            UNWIND $ids AS mid
            MATCH (n) WHERE (n:MemoryNode OR n:Episode) AND n.node_id = mid
            RETURN n.content AS content, n.summary AS summary
            LIMIT 10
            """
            with driver.session() as session:
                result = session.run(cypher, ids=memory_ids)
                records = list(result)
            lines = []
            for r in records:
                text = r.get("summary") or r.get("content") or ""
                if text:
                    lines.append(f"  - {text[:100]}")
            return "\n".join(lines)
        except Exception:
            logger.warning("_fetch_memory_contents: 查询失败", exc_info=True)
            return ""

    def _fetch_relationship(self, owner_key: str) -> str:
        """查「关系与近况」：相处方式偏好 + 最近一条高情绪日记。

        为什么需要（2026-11-10）：Digest 是**常驻注入块**，但此前只有画像/技能/任务——
        缺少陪伴类产品最在意的两块：**用户希望怎么被对待**（称呼、回答风格等
        ``meta_instruction`` 类偏好）与**最近的情绪状态**（近期日记里的一次具体经历）。
        两者都从既有数据派生，不新建表、不新增写路径。

        无数据返回 "暂无关系与近况记录"。
        """
        lines: list[str] = []
        # 1) 相处方式偏好（显式 meta_instruction → preference 行）
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.extension.database_extension import db
            from sqlalchemy import text as sql

            owner = MemoryOwnerKey.parse(owner_key)
            where, binds = owner.pg_sql_predicate("um")
            rows = db.session.execute(
                sql(
                    f"""SELECT um.content, um.created_at FROM user_memory um
                        WHERE {where} AND um.status='active'
                          AND um.memory_type='preference'
                          AND um.metadata->>'explicit_category' = 'meta_instruction'
                        ORDER BY um.created_at DESC LIMIT 3"""
                ),
                binds,
            ).fetchall()
            for content, created_at in rows:
                text_value = str(content or "").strip()
                if text_value:
                    recorded = business_date_text(created_at)
                    anchor = f"（记录于 {recorded}）" if recorded else ""
                    lines.append(f"- 相处方式：{text_value[:80]}{anchor}")
        except Exception:
            logger.warning("_fetch_relationship: 相处方式查询失败", exc_info=True)

        # 2) 最近一条日记（近 3 天，作为「近况」）
        try:
            from datetime import UTC, datetime, timedelta

            from internal.entity.memory_owner_entity import MemoryOwnerKey as _Key
            from internal.extension.database_extension import db as _db
            from sqlalchemy import text as _sql

            owner = _Key.parse(owner_key)
            where, binds = owner.pg_sql_predicate("um")
            cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=3)
            # 排除纯问句日记（2026-12-01）：`用户问过：X` 是「我问过什么」的流水，
            # 不是「我最近状态」。它们字面与查询高度相似，一旦作为「近况」注入，
            # 模型会把它当成本轮已知事实复述（实测「我团队几个人」被答成
            # 「你之前问过…」而不是「你带了六个人」）。
            # 判据与 `MemoryRetriever._is_pure_question_diary` 同源（单一权威，
            # 见 retriever._QUESTION_DIARY_PREFIXES），此处直接复用避免两套口径。
            from internal.service.memory.retriever import _is_pure_question_diary

            rows = _db.session.execute(
                _sql(
                    f"""SELECT um.content, um.created_at FROM user_memory um
                        WHERE {where} AND um.status='active'
                          AND um.memory_type='diary' AND um.created_at >= :cutoff
                        ORDER BY um.created_at DESC LIMIT 5"""
                ),
                {**binds, "cutoff": cutoff},
            ).fetchall()
            row = next(
                (r for r in rows if r[0] and not _is_pure_question_diary(str(r[0]))),
                None,
            )
            if row and row[0]:
                # 记录日期按业务时区（存储为 UTC naive），避免跨零点日期错一天
                day = business_date_text(row[1]) or "近期"
                lines.append(f"- 近况（记录于 {day}）：{str(row[0])[:80]}")
        except Exception:
            logger.warning("_fetch_relationship: 近况查询失败", exc_info=True)

        return chr(10).join(lines) if lines else "暂无关系与近况记录"

    def _fetch_tasks(self, owner_key: str) -> str:
        """查任务状态：**优先「进行中的工作项」**（PG `work_item`），再图里的 task Entity。

        2026-11-13 补缺口：原实现只查 Neo4j 里 `type=task/todo` 的 Entity，
        而「用户当前在推进什么」的权威存储是 `work_item` 表——两者不同源，
        导致 Digest（画像预热）里看不到进行中的项目。所谓「编译层」要覆盖
        「当前项目」，就必须读它。

        Entity 节点中 type='task'。

        无数据返回 "暂无待办任务"。
        """
        owner = MemoryOwnerKey.parse(owner_key)
        lines: list[str] = []

        # 1) 进行中的工作项（PG，权威来源）：queued/running/waiting_person/review/blocked
        #    是「未完成」集合（done/cancelled/failed/idle 不算当前项目）。
        try:
            from internal.extension.database_extension import db
            from sqlalchemy import text as _sql

            if owner.owner_account_id is not None:
                limit_items = max(int(settings.digest.tasks_max_items) // 2, 2)
                rows = db.session.execute(
                    _sql(
                        """SELECT title, state, updated_at FROM work_item
                           WHERE owner_account_id = :o
                             AND state IN ('queued','running','waiting_person','review','blocked')
                           ORDER BY updated_at DESC
                           LIMIT :n"""
                    ),
                    {"o": str(owner.owner_account_id), "n": limit_items},
                ).fetchall()
                for title, state, updated_at in rows:
                    title_text = str(title or "").strip()
                    if title_text:
                        recorded = business_date_text(updated_at)
                        anchor = f"，记录于 {recorded}" if recorded else ""
                        lines.append(f"- {title_text}（{state}{anchor}）")
        except Exception:
            logger.warning("_fetch_tasks: 工作项查询失败（忽略）", exc_info=True)

        driver = self._get_driver()
        if driver is None:
            return "\n".join(lines) if lines else "暂无待办任务"

        try:
            cypher = f"""
            MATCH (e:Entity)
            WHERE {owner.neo4j_filter_condition("e")}
              AND e.type IN ['task', 'todo']
              AND e.is_active <> false
            RETURN e.name AS name, e.summary AS summary, e.created_at AS created_at
            LIMIT $limit
            """
            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"limit": settings.digest.tasks_max_items, **owner.neo4j_props()},
                )
                records = list(result)
            for record in records:
                name = record.get("name", "")
                summary = record.get("summary", "")
                recorded = business_date_text(record.get("created_at"))
                anchor = f"（记录于 {recorded}）" if recorded else ""
                if summary:
                    lines.append(f"- {name}: {summary[:80]}{anchor}")
                else:
                    lines.append(f"- {name}{anchor}")

            return "\n".join(lines) if lines else "暂无待办任务"
        except Exception:
            logger.warning("_fetch_tasks: 查询失败", exc_info=True)
            return "暂无待办任务"

    def _fetch_themes(self, owner_key: str) -> str:
        """查长期主题（Community 节点，P5 新皮层层）。

        Community 由巩固阶段的 Community 归纳产生，代表跨会话/跨批次的高层
        主题概念。按 maturity 排序取前 N 条，无数据返回空字符串。
        """
        driver = self._get_driver()
        if driver is None:
            return ""

        try:
            owner = MemoryOwnerKey.parse(owner_key)
            cypher = f"""
            MATCH (c:Community)
            WHERE {owner.neo4j_filter_condition("c")}
              AND c.is_active <> false
              AND (c.status IS NULL OR c.status IN ['candidate', 'active'])
            RETURN c.title AS title, c.summary AS summary
            ORDER BY coalesce(c.maturity, 0.0) DESC, c.updated_at DESC
            LIMIT $limit
            """
            with driver.session() as session:
                result = session.run(
                    cypher,
                    {"limit": 5, **owner.neo4j_props()},
                )
                records = list(result)

            if not records:
                return ""

            lines = []
            for record in records:
                title = record.get("title", "")
                summary = record.get("summary", "")
                if not title:
                    continue
                if summary:
                    lines.append(f"- {title}: {summary[:100]}")
                else:
                    lines.append(f"- {title}")

            return "\n".join(lines)
        except Exception:
            logger.warning("_fetch_themes: 查询失败", exc_info=True)
            return ""

    # =========================================================
    # 渲染
    # =========================================================

    def _render_digest(
        self,
        profile: str,
        skills: str,
        events: str,
        tasks: str,
        themes: str = "",
        relationship: str = "",
    ) -> str:
        """渲染 Digest 为结构化文本。

        优先使用模板拼接，可选调用 LLM 进一步精炼。
        """
        # 模板拼接
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        digest_template = SystemPromptLibraryService().get_prompt_or_default(
            "memory_digest_template"
        )
        text = digest_template.format(
            updated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
            profile=profile,
            relationship=relationship or "暂无关系与近况记录",
            skills=skills,
            events=events,
            tasks=tasks,
            themes=themes,
        )
        # 机密记忆（身份证/手机号/密码等）不进入摘要：摘要会被注入对话与展示页，
        # 属于"无确认即读取"的路径，按敏感度分级必须排除。
        text = text + chr(10) + chr(10) + "> 机密记忆（身份证/手机号/银行卡/密码/验证码/密钥等）不进入摘要，需在对话中确认后读取。"

        # 可选：调用 LLM 精炼（探针检测到死机或异常时使用模板结果）
        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )

        try:
            llm = LanguageModelService.get_feature_model("memory_digest")
            from internal.service.system_prompt_library_service import SystemPromptLibraryService
            prompt = SystemPromptLibraryService().get_prompt_or_default(
                "memory_digest_refine_prompt"
            ).format(text=text)
            result = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_digest"
            )
            content = getattr(result, "content", None)
            if content and len(content) > 50:
                if is_markdown_digest(content):
                    return self._ensure_relationship_section(content, relationship)
                logger.warning(
                    "_render_digest: LLM 精炼结果不满足 Markdown 契约（缺标题或含旧格式标记），"
                    "回退模板结果",
                )
        except LLMActivityTimeoutError as exc:
            logger.warning(
                "_render_digest: LLM 探针检测到死机，使用模板结果（不写垃圾）: %s",
                exc,
            )
        except Exception:
            logger.warning("_render_digest: LLM 精炼失败，使用模板结果", exc_info=True)

        return self._ensure_relationship_section(text, relationship)

    @staticmethod
    def _ensure_relationship_section(text: str, relationship: str) -> str:
        """保证「关系与近况」段存在。

        为什么需要（2026-11-10 实测）：模板里已经有这一段，但**LLM 精炼会把它合并进
        「近期事件」**——精炼 prompt 只要求「保留 Markdown 结构」，模型会把相近段落
        合并掉，导致陪伴类最关心的「相处方式 + 近况」在最终摘要里消失。
        精炼结果里缺这一段时，这里按原文补回（放在「用户画像」之后）。
        """
        body = str(text or "")
        value = str(relationship or "").strip()
        if not value or value.startswith("暂无") or "关系与近况" in body:
            return body
        block = "## 关系与近况" + chr(10) + chr(10) + value + chr(10) + chr(10)
        marker = "## 用户画像"
        idx = body.find(marker)
        if idx < 0:
            # 没有画像段：插在标题后的第一行空行之后
            first_blank = body.find(chr(10) + chr(10))
            if first_blank < 0:
                return body + chr(10) + chr(10) + block
            return body[: first_blank + 2] + block + body[first_blank + 2 :]
        # 找到画像段的下一段起点
        next_idx = body.find(chr(10) + "## ", idx + len(marker))
        if next_idx < 0:
            return body + chr(10) + chr(10) + block
        return body[: next_idx + 1] + block + body[next_idx + 1 :]

    # =========================================================
    # 辅助方法
    # =========================================================

    def _cache_key(self, owner_key: str) -> str:
        """构造 Redis 缓存键（含输出格式版本，见 ``build_digest_cache_key``）。"""
        return build_digest_cache_key(owner_key)

    @staticmethod
    def _count_tokens(text: str) -> int:
        """估算文本 token 数。

        优先使用 tiktoken，不可用时按 1.5 中文字符 / 4 英文字符估算。
        """
        if not text:
            return 0
        try:
            import tiktoken

            encoding = tiktoken.get_encoding("cl100k_base")
            return len(encoding.encode(text))
        except Exception:
            # 简化估算
            chinese_count = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
            other_count = len(text) - chinese_count
            return int(chinese_count * 1.5 + other_count / 4)

    def _truncate_digest(
        self,
        full_text: str,
        profile: str,
        skills: str,
        events: str,
        tasks: str,
        themes: str = "",
        max_tokens: int = 2000,
    ) -> str:
        """超过 max_tokens 时按段截断（优先保留画像与技能）。"""
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        digest_template = SystemPromptLibraryService().get_prompt_or_default(
            "memory_digest_template"
        )
        # 逐步缩减 events 和 tasks
        for reduce_factor in [0.5, 0.25, 0.1, 0.0]:
            truncated_events = "\n".join(events.split("\n")[: max(1, int(len(events.split("\n")) * reduce_factor))])
            truncated_tasks = "\n".join(tasks.split("\n")[: max(1, int(len(tasks.split("\n")) * reduce_factor))])
            text = digest_template.format(
                updated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
                profile=profile,
                skills=skills,
                events=truncated_events,
                tasks=truncated_tasks,
                themes=themes,
            )
            if self._count_tokens(text) <= max_tokens:
                return text

        # 最终兜底：仅保留画像
        return digest_template.format(
            updated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
            profile=profile,
            skills="",
            events="",
            tasks="",
            themes="",
        )

    def _get_driver(self):
        """获取 Neo4j 驱动，不可用时返回 None。"""
        try:
            from internal.context import current_app

            driver = current_app.extensions.get("neo4j")
            if driver is not None:
                return driver
        except RuntimeError:
            pass
        try:
            from internal.extension.neo4j_extension import get_driver

            return get_driver()
        except Exception:
            logger.warning("_get_driver: 获取 Neo4j 驱动失败", exc_info=True)
            return None


_SIMILARITY_STOPWORDS = frozenset(
    {
        "我", "你", "他", "她", "的", "了", "是", "在", "有", "和", "就", "都",
        "很", "也", "还", "不", "没", "要", "会", "能", "可以", "喜欢", "爱",
        "讨厌", "吃", "喝", "现在", "以前", "最近", "总是", "经常", "已经",
    }
)


def _topic_tokens(text: str) -> set[str]:
    """粗粒度主题词（中文按 2-gram，英文按单词）：用于判断两条记忆是否同主题。

    不做精确分词（无 jieba 依赖），2-gram 对「爱吃辣 / 不爱吃辣 / 辣」这类
    短句已足够——它们的共有 bigram 是「吃辣」「爱吃」「爱吃辣」的一部分。
    """
    normalized = re.sub(r"[^0-9a-zA-Z一-鿿]+", "", str(text or "")).lower()
    if not normalized:
        return set()
    tokens: set[str] = set()
    # 英文单词
    for word in re.findall(r"[a-z]{3,}", normalized):
        if word not in _SIMILARITY_STOPWORDS:
            tokens.add(word)
    # 中文 2-gram
    han = re.findall(r"[一-鿿]+", normalized)
    for chunk in han:
        for i in range(len(chunk) - 1):
            bigram = chunk[i : i + 2]
            if bigram not in _SIMILARITY_STOPWORDS:
                tokens.add(bigram)
    return tokens


def _same_topic(a: str, b: str, *, threshold: float = 0.5) -> bool:
    """两条记忆是否讲同一件事。

    ## 主判据：覆盖率（交集 / 较短一侧的 token 数）

    用覆盖率而非 Jaccard：短句「爱吃辣」应当被长句「不爱吃辣了，因为肠胃炎」
    覆盖并判为同主题，而 Jaccard 会因长句多出的「因为/肠胃炎」把分母撑大
    （实测 0.22 < 0.34 导致漏判）。

    实测标定（threshold=0.5）：
    - 「爱吃辣」vs「不爱吃辣了，因为肠胃炎」→ 覆盖 2/2 = 1.00 → 同主题 ✓
    - 「不爱吃辣了」vs「超级爱吃辣」→ 覆盖 2/4 = 0.50 → 同主题 ✓（同一偏好）
    - 「爱吃辣」vs「爱喝咖啡」→ 覆盖 0/2 = 0.00 → 不同 ✓
    - 「爱喝咖啡」vs「爱喝茶」→ 覆盖 1/2 = 0.50 → 同主题（都属饮料偏好，合并合理）

    ## 补充判据：短句核心词被长句包含（2026-12-01 生产实测缺陷）

    覆盖率对「**短记忆 vs 长综述**」失效。生产实测：

    ```
    A: 「2026年10月（上个月）查出胃炎，医生要求戒辣，目前已基本不碰辣；
        曾是无辣不欢的重口味。相关建议（餐饮推荐、菜品、厨房配置）不再往辣上靠…」
        → 59 tokens
    B: 「用户极爱吃辣，无辣不欢，口味偏重辣」→ 14 tokens
    交集: {无辣, 辣不, 不欢, 口味} = 4
    覆盖率: 4/14 = 0.286 < 0.5 → 判为「不同主题」✗
    ```

    但两者显然讲同一件事（都是「吃辣」偏好）。覆盖率失败的原因：B 的 14 个
    token 里有大量「用户/口味/偏重」这类**无区分度的通用词**，它们拉低了分母。

    补充判据：**当一方明显更短（≤ 1/2）时，看它的「高区分度词」是否被长句
    完整覆盖**。高区分度 = 该词在长句里出现，且不是通用词。这样
    「无辣/辣不/不欢」全部命中 → 判同主题。

    通用词清单只放**跨主题都会出现的描述性词**（用户/内容/相关/建议等），
    不放具体名词——具体名词正是主题信号。
    """
    ta, tb = _topic_tokens(a), _topic_tokens(b)
    if not ta or not tb:
        return False
    inter = ta & tb
    if not inter:
        return False
    shorter_tokens = ta if len(ta) <= len(tb) else tb
    longer_tokens = tb if shorter_tokens is ta else ta
    coverage = len(inter) / len(shorter_tokens)
    if coverage >= threshold:
        return True

    # 补充判据：短侧的「核心字」是否被长侧完整覆盖（2026-12-01）。
    #
    # ## 为什么不能用 bigram 做补充判据
    #
    # bigram 在短句里会产生**跨词噪音**：B「用户极爱吃辣，无辣不欢，口味偏重辣」
    # 切出 `户极`(用户+极爱)、`欢口`(不欢+口味)、`辣无`(无辣+无辣不欢) 等
    # 跨词组合，它们在长综述里根本不可能出现——13 个「区分度词」里 9 个天然缺失，
    # 判据永远不成立。
    #
    # ## 改用字符级覆盖
    #
    # 「同主题」的本质是**讲的是同一样东西**——「无辣不欢」与「无辣不欢的重口味」
    # 共享的是字，不是 bigram 边界。用单字集合判断覆盖，对长 vs 短稳健得多。
    #
    # 为避免「辣」这种单字把「爱吃辣」和「爱吃辣条」误并，仍要求：
    # 1) 短侧至少有 2 个不同的实义字被覆盖；
    # 2) 短侧长度 ≤ 长侧一半（长度接近时覆盖率已足够可靠）。
    if len(shorter_tokens) * 2 > len(longer_tokens):
        return False
    short_chars = _topic_chars(a if shorter_tokens is ta else b)
    long_chars = _topic_chars(b if shorter_tokens is ta else a)
    if not short_chars:
        return False
    covered = short_chars & long_chars
    # 至少覆盖 30% 的实义字，且不少于 2 个（单字重合不构成同主题证据）
    return len(covered) >= 2 and len(covered) / len(short_chars) >= 0.3


# 跨主题都会出现的「描述性通用词」——不承载主题信息。
# 注意：这里**只放**「用户/相关/内容/建议」这类元描述，不放具体名词
# （具体名词如「辣」「装修」正是主题信号，必须参与判断）。
_GENERIC_DESCRIPTOR_TOKENS = frozenset(
    {
        "用户", "相关", "内容", "建议", "涉及", "方面", "情况", "方向", "配置",
        "推荐", "需要", "注意", "尽量", "避免", "不要", "可以", "如果", "因为",
        "所以", "但是", "而且", "已经", "目前", "基本", "包括", "例如", "比如",
    }
)


# 实义字：排除高频虚词与数字。单字级判据只用于「长 vs 短」补充判据，
# 不替代 bigram 覆盖率主判据。
_TOPIC_CHAR_STOPWORDS = frozenset(
    set("我的了是在有和就都也很还不要会能可以你我他她它们"
        "这那哪个什怎为何以便于对于把被从到向与及其之而且但却"
        "0123456789")
)


def _topic_chars(text: str) -> set[str]:
    """提取实义单字（用于「长 vs 短」同主题补充判据）。

    与 `_topic_tokens`（bigram）互补：bigram 抓词组边界、字符抓主题实质。
    长综述与短记忆共享的是「讲的是哪个东西」，用字级集合判断更稳健。
    """
    han = re.findall(r"[一-鿿]", str(text or ""))
    return {ch for ch in han if ch not in _TOPIC_CHAR_STOPWORDS}


def _render_with_change_narrative(items: list[dict]) -> list[str]:
    """把同主题的多条记忆合并成「以前 A → 后来 B（记录于 时间）」的变化叙事。

    ## 为什么需要（2026-11-30 用户原话）

    > 「需要融合优点，这样模型就可以回答『我记得你以前很爱吃辣，但是最近不爱吃了，
    > 好像是因为肠胃炎』这种回复……最重要的时间轴标记，不然模型分不清先后次序，
    > 不记得是先爱吃辣还是先不爱吃辣。」

    输入是按「近期 + 显著性」加权排序的条目（**最新的在前**，见
    ``_profile_weight``）。因此同主题的第一条 = 最新状态，其后 = 历史状态。

    输出：
    - 单条主题 → ``「A（记录于 11-30）」``（日期由本函数统一挂载）
    - 多条同主题 → ``「现在：B（记录于 11-30）；此前：A（记录于 11-20）」``
      这样模型既知道「现在是什么」，也知道「以前是什么、什么时候变的」。

    ## 日期挂载是**本函数的唯一职责**（2026-12-01 修复）

    调用方（`_fetch_explicit_memories`）只负责把 `recorded` 作为独立字段传进来，
    **不再预先把日期拼进 text**。此前两处都加，生产实测输出
    「…（记录于 2026-12-01）（记录于 2026-12-01）」嵌套重复。
    """
    if not items:
        return []

    def _with_date(item: dict) -> str:
        """文本 + 记录日期（无日期时原样返回）。"""
        text = str(item.get("text") or "")
        recorded = str(item.get("recorded") or "").strip()
        return f"{text}（记录于 {recorded}）" if recorded else text

    # 按主题聚类（顺序保持「最新在前」）
    clusters: list[list[dict]] = []
    for item in items:
        text = str(item.get("text") or "")
        placed = False
        for cluster in clusters:
            # 与簇内任一条同主题即归入（避免链式误并，只比首条=最新那条）
            if _same_topic(text, str(cluster[0].get("text") or "")):
                cluster.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])

    rendered: list[str] = []
    for cluster in clusters:
        if len(cluster) == 1:
            rendered.append(_with_date(cluster[0]))
            continue
        latest = cluster[0]
        older = cluster[1:]
        parts = [f"现在：{_with_date(latest)}"]
        # 最多回溯 2 条历史（再多对回答没帮助，只占 token）
        for prev in older[:2]:
            parts.append(f"此前：{_with_date(prev)}")
        narrative = "；".join(parts)

        # 极性翻转时补一句变化方向（2026-12-01）。
        #
        # 只靠「现在/此前」两条并列，模型仍可能读错方向（实测把
        # 「以前爱吃 → 现在不吃」复述成「一直爱吃」）。目前后极性不同时
        # 显式写出方向，模型无需自行推理：
        #   ``偏好变化：正向 → 负向（已不再如此）``
        prev_polarity = str(older[0].get("polarity") or "")
        latest_polarity = str(latest.get("polarity") or "")
        if (
            latest_polarity
            and prev_polarity
            and latest_polarity != prev_polarity
            and "neutral" not in (latest_polarity, prev_polarity)
        ):
            direction = f"偏好变化：{_polarity_cn(prev_polarity)} → {_polarity_cn(latest_polarity)}"
            narrative = f"{narrative}（{direction}）"

        rendered.append(narrative)
    return rendered


def _polarity_cn(polarity: str) -> str:
    """极性枚举 → 中文语义（面向模型与用户，不暴露英文枚举）。"""
    return {"positive": "喜欢/保持", "negative": "不喜欢/已停止"}.get(polarity, polarity)
