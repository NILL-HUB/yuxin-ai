# api/internal/service/public_ai_feature_service.py
"""公共 AI 功能配置服务。

提供按 feature_key 读取模型配置的统一入口。
被 LanguageModelService.get_feature_model / get_feature_credentials 调用。
"""
import logging
from dataclasses import dataclass
from typing import Any

from injector import inject

from internal.model import PublicAIFeatureConfig
from internal.model.resource_pool_entity import ResourcePoolConfig
from internal.service.runtime_model_pool_service import (
    DEFAULT_TIER,
    canonical_tier_code,
    is_tier_code,
)
from internal.service.tool_billing_switches import (
    TOOL_BILLING_SWITCHES,
    TOOL_BILLING_SWITCH_KEYS,
)
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


# 功能未显式配置 fallback_tier 时的默认档位（标准型），与模型池数字档位口径一致。
# 档位词表（含历史 cheap/standard/strong 别名）的**单一权威**在
# runtime_model_pool_service（canonical_tier_code / TIER_CODES），此处不另建映射表。
DEFAULT_FALLBACK_TIER = DEFAULT_TIER


# 系统预置的 feature_key 默认配置。
# feature_key 由代码注册，管理员在后台仅为其绑定模型/开关/档位，不能新建或删除。
# 启动时通过 ensure_builtin_features() 自动补齐缺失记录，避免迁移脚本多 head 问题。
# 注：runtime_fallback / media_fetch / agent_checkpoint_by_conversation 三条行为开关类
# feature 已迁移至「全局控制配置」板块（global_control_config 表，/admin/global-control-config），
# 此处仅保留模型绑定类 feature。
_BUILTIN_FEATURES: list[dict[str, Any]] = [
    {
        # 助手主回答模型（小钰的主 LLM）。2026-10-19 复核后重新登记进内置清单：
        # DB 里**早有这一行**（由更早版本的清单或运维创建，feature_name=首页助手对话），
        # 但内置清单里没有它 → 清单与 DB 漂移；`ensure_builtin_features` 只补不删，
        # 故运行不受影响，但全新部署会缺这一行、也没人知道它归哪个板块。
        # 真正修的是**解析优先级**：此前主模型由代码写死 `tier="3"`，档位池解析成功就
        # 覆盖管理员的绑定；现改为「绑定即生效，未绑定才按 model_routing.assistant_fallback_tier
        # 走档位池」。这里的目的只是让清单与 DB 一致。
        "feature_key": "assistant_agent",
        "feature_name": "首页助手对话",
        "feature_category": "chat",
        "feature_description": "首页助手（小钰）主对话模型：**在「公共 AI 配置」绑定后优先生效**；未绑定时按 global-control-config 的 model_routing.assistant_fallback_tier 走档位池",
        "model_type": "chat",
        "fallback_tier": "3",
        "billable": False,     # 主对话按 token 计费，这里只负责选模型
    },
    {
        # 主页会话路由：判断「上次那个视频」是续接旧会话还是新话题。
        # 精度优先：模型未绑定/超时/低置信时，服务端返回 clarify 让用户点选。
        "feature_key": "home_session_route",
        "feature_name": "主页会话路由",
        "feature_category": "routing",
        "feature_description": "判断主页新消息是否指代历史会话（resume/new/clarify）；未绑定时降级为反问，不猜",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 异步思考摘要：只把本轮已完成的工具动作压成一句第一人称旁白，
        # 不参与主回答、不向用户计费；默认走最便宜的 tier 1，管理员可单独绑定小模型。
        "feature_key": "thought_summary",
        "feature_name": "思考摘要旁白",
        "feature_category": "chat",
        "feature_description": "异步把本轮已完成的工具动作压成一句口语旁白（不阻塞主流式、不计费）",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 行动内容审查（B-7）：对外发送/发布前，由独立模型判断内容是否可自动发出。
        # 只升级风险、不参与执行；未绑定时审查层按「需确认」降级（fail-closed）。
        "feature_key": "action_content_review",
        "feature_name": "行动内容审查",
        "feature_category": "chat",
        "feature_description": "对外发送/发布前独立审查内容风险（只升级不降级；未绑定则一律需确认）",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 主动事件研判：规则 Gate 无法确定时，用轻量模型判断是否值得打扰用户。
        # 只决定 feed/ignore，不执行动作；observe 模式只记录「本来会做什么」。
        "feature_key": "proactive_assessment",
        "feature_name": "主动事件研判",
        "feature_category": "chat",
        "feature_description": "判断模糊的主动候选是否值得进入动态流（不执行动作，默认 observe）",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 垂直 Agent 自进化：从重复任务生成完整应用草稿（提示词/工具/知识库/画像）。
        # 平台侧成本，不计费；未绑定模型时使用确定性兜底草稿。
        "feature_key": "agent_evolution",
        "feature_name": "垂直 Agent 自进化",
        "feature_category": "chat",
        "feature_description": "识别用户重复任务并生成/优化垂直应用配置（平台成本，不计费）",
        "model_type": "chat",
        "fallback_tier": "2",
        "billable": False,
    },
    {
        "feature_key": "conductor",
        "feature_name": "指挥官决策",
        "feature_category": "routing",
        "feature_description": "LLM 指挥官：任务规划、Agent 派发、模型档位匹配",
        "model_type": "chat",
        "fallback_tier": "3",  # 指挥官需要强模型，默认档位 3
        # 用户口径（2026-12-14）：指挥官成本计入用户账单——「本来就是用户发起请求才触发的」。
        # 用量经 LLM 层统一记账（source_type='conductor'）；管理员仍可在 admin 改为系统承担。
        "billable": True,
    },
    # ---- 仍需保留的路由辅助能力 ----
    # 迁移 m8b9c0d1e2f3 曾以「指挥官已完全替代 orchestrator」为由删除这三条记录，
    # 但该理由只对 pool_intent_resolution / tool_selection 不成立：
    # home_service 仍调用 PoolIntentResolver().resolve()，tool_selection 仍由统一入口
    # OrchestratorService.build_tool_subset 调用（指挥官只派活、不碰工具清单）。
    # 记录缺失时 is_feature_enabled 返回 True、tier 回落默认档，导致静默降级
    # 且管理员在 /admin/public-ai-features 看不到、绑不了模型。此处显式登记以恢复
    # admin 可配；fallback_tier 取当前隐式生效的默认档 "2"，保证行为不变。
    #
    # task_classification 已于 2026-11-30 下线：TaskClassifierService.classify()
    # 全仓零调用点（DI 注册了但从未被获取），是纯死代码；其 _VALID_INTENTS 常量
    # 仍被 routing_quality_metrics_service 用作路由日志意图白名单，故保留常量。
    {
        "feature_key": "pool_intent_resolution",
        "feature_name": "子池匹配",
        "feature_category": "routing",
        "feature_description": "按语义把用户意图匹配到 Agent 子池（首页与旧 Orchestrator 共用）",
        "model_type": "chat",
        "fallback_tier": "2",
        "billable": False,
    },
    {
        "feature_key": "tool_selection",
        "feature_name": "工具选择",
        "feature_category": "routing",
        "feature_description": "按查询语义选择最相关的 builtin 工具（首页与旧 Orchestrator 共用）",
        "model_type": "chat",
        "fallback_tier": "2",
        "billable": False,
    },
    {
        "feature_key": "subtask_completion_evaluation",
        "feature_name": "子任务完成度评估",
        "feature_category": "routing",
        "feature_description": "编排层兜底评审子代理回答是否真正完成子任务（仅在结果可疑时调用一次）",
        "model_type": "chat",
        "fallback_tier": "2",
        "billable": False,     # 平台治理判定，用户不直接受益
    },
    {
        "feature_key": "quality_attribution",
        "feature_name": "任务失败归因",
        "feature_category": "routing",
        "feature_description": "离线把未解决/失败的任务片段归因到固定枚举，供质量改进使用（每账号每轮限量）",
        "model_type": "chat",
        "fallback_tier": "2",
        "billable": False,     # 平台治理判定，用户不直接受益
    },
    {
        "feature_key": "public_agent_router",
        "feature_name": "公共 Agent 路由裁决",
        "feature_category": "routing",
        "feature_description": "在召回的公共 Agent 候选中做二次相关性裁决，决定委派哪些 Agent",
        "model_type": "chat",
        "fallback_tier": "2",
        "billable": False,     # 平台路由决策，用户不直接受益
    },
    {
        "feature_key": "schedule_intent_parser",
        "feature_name": "定时任务配置解析",
        "feature_category": "routing",
        "feature_description": "把用户一句话需求解析为 6 段秒级 cron + 精化 prompt + 缺失字段反问",
        "model_type": "chat",
        "fallback_tier": "3",  # 配置解析需要较强的结构化输出能力
        "billable": False,     # 系统侧辅助调用（用户创建定时任务时后台解析），系统承担成本
    },
    {
        "feature_key": "admin_agent",
        "feature_name": "管理端 Agent 对话",
        # category 取 admin 端 FEATURE_CATEGORIES 既有值（无 "admin"，自造会让后台列表显示裸键）
        "feature_category": "routing",
        "feature_description": "管理端 Agent 的对话与板块动作执行（受管理员监督的后台自动化）",
        "model_type": "chat",
        "fallback_tier": "3",  # 治理动作需要较强的工具调用能力
        "billable": False,     # 系统治理功能：system_borne，系统承担成本（设计 §6.2）
    },
    {
        "feature_key": "vision_analyze",
        "feature_name": "视觉分析（图片/视频帧识别）",
        "feature_category": "assistant",
        "feature_description": "多模态视觉模型：图片 OCR 与摘要、视频关键帧/逐帧画面描述（L1 解析、视频时间线、以图搜图的视觉编码输入来源）",
        "model_type": "chat",   # 视觉调用走 OpenAI 兼容 image_url 多模态（本质是 chat LLM）
        "fallback_tier": "2",   # 标准型 Flash 级模型即可胜任视觉描述
        "billable": True,       # 用户主动发起（对话内识图/视频解析），按用量计费
    },
    {
        # 图片生成（按张 × 像素分档）：价格与档位在模型池
        # （model_type='image_generation'，resource_config.quantity_tiers）；
        # 本行只承载 billable 开关。
        #
        # 2026-12-03 核查：此前**没有任何 image_generation 计费特性行**，而
        # `feature_billable()` 缺行即返回 False —— 即使工具侧调了 charge_resource
        # 也一律「系统承担」。也就是说图片生成从未真正收过费，用户看到的
        # 「6 算力」只是同轮 LLM token 费用，与图片无关。
        "feature_key": "image_generation",
        "feature_name": "图片生成",
        "feature_category": "generation",
        "feature_description": "文生图/改图/拆图层（按张 × 单张像素分档计价；价格与档位配置在模型池）",
        "model_type": "image_generation",
        "fallback_tier": "2",
        "billable": True,       # 用户主动发起且明确产出资产，按实际出图张数计费
    },
    {
        # 视频生成（按秒）：价格在模型池（model_type='video_generation'，
        # billing_unit=second）。视频走异步作业，计费必须在**出片成功后**按实际秒数
        # 落账（提交时不扣，避免失败仍收费）。
        "feature_key": "video_generation",
        "feature_name": "视频生成",
        "feature_category": "generation",
        "feature_description": "文生视频/图生视频（按实际出片秒数计价；价格配置在模型池）",
        "model_type": "video_generation",
        "fallback_tier": "3",
        "billable": True,
    },
    {
        # 语音合成（2026-12-03 核查：tts_speak 工具此前完全没有计费）。
        "feature_key": "tts",
        "feature_name": "语音合成",
        "feature_category": "generation",
        "feature_description": "文本转语音（按实际合成量计价；价格配置在模型池）",
        "model_type": "tts",
        "fallback_tier": "2",
        "billable": True,
    },
    {
        # 语音识别（2026-12-03 核查：audio_transcribe 工具此前完全没有计费）。
        "feature_key": "asr",
        "feature_name": "语音识别",
        "feature_category": "generation",
        "feature_description": "语音转文本（按实际识别量计价；价格配置在模型池）",
        "model_type": "asr",
        "fallback_tier": "2",
        "billable": True,
    },
    {
        # OCR 文字识别（价格在模型池 model_type='ocr'）。
        "feature_key": "ocr",
        "feature_name": "OCR 文字识别",
        "feature_category": "generation",
        "feature_description": "图片文字识别（按次计价；价格配置在模型池）",
        "model_type": "ocr",
        "fallback_tier": "2",
        "billable": True,
    },
    # 内置/MCP/CLI/技能/API 工具计费开关**不在此清单**：
    # 它们不是 AI 功能（不调用 get_feature_model，只被 feature_billable 读取），
    # 见 `internal/service/tool_billing_switches.py`，由工具计费页管理。
    # ---- 2026-10-24 补登记：以下键在 DB 与运行时已存在，但不在内置清单 ----
    # 这些键由历史迁移/运维创建，`ensure_builtin_features` 不会自愈缺失行；
    # 补登记后，全新环境启动可自动补齐，管理端也能按统一分类展示。
    {
        "feature_key": "app_auto_creation",
        "feature_name": "应用自动创建",
        "feature_category": "assistant",
        "feature_description": "从用户描述自动生成应用草稿",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "assistant_agent_intro",
        "feature_name": "辅助 Agent 介绍",
        "feature_category": "conversation",
        "feature_description": "生成辅助 Agent 的开场白/介绍文案",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "code_assistant",
        "feature_name": "代码助手",
        "feature_category": "assistant",
        "feature_description": "对话内代码编写、解释与调试",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        "feature_key": "conversation_summary",
        "feature_name": "会话摘要",
        "feature_category": "conversation",
        # 系统自动行为（会话自动命名 / 关段摘要）：用户没发起、界面也看不到这笔扣费。
        # 2026-12-12 用户实测：「充 20 万算力发一条消息变成 199998，但会话只显示消耗 1」
        # —— 命名扣的 1 算力不可见，必然被判成乱计费。改为系统承担。
        "feature_description": "为长会话生成可读摘要/自动命名（系统自动行为，不计费）",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "direct_answer",
        "feature_name": "直接回答",
        "feature_category": "conversation",
        "feature_description": "无需工具/编排的轻量直接回答",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        "feature_key": "icon_image_generation",
        "feature_name": "图标图像生成",
        "feature_category": "icon",
        "feature_description": "为应用/工具/知识库生成图标图像",
        "model_type": "image_generation",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "icon_prompt",
        "feature_name": "图标提示词生成",
        "feature_category": "icon",
        "feature_description": "把名称/描述转成图标生成提示词",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "intent_recognition",
        "feature_name": "意图识别",
        "feature_category": "routing",
        "feature_description": "首页/入口的轻量意图识别",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_compression",
        "feature_name": "记忆压缩",
        "feature_category": "memory",
        "feature_description": "长记忆内容的压缩与要点提取",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_conflict_detection",
        "feature_name": "记忆冲突检测",
        "feature_category": "memory",
        "feature_description": "检测新旧记忆之间的冲突",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_consolidation",
        "feature_name": "记忆巩固",
        "feature_category": "memory",
        "feature_description": "把情景记忆巩固为长期知识",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_digest",
        "feature_name": "记忆摘要",
        "feature_category": "memory",
        "feature_description": "生成用户记忆摘要",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_entity_extraction",
        "feature_name": "实体关系抽取",
        "feature_category": "memory",
        "feature_description": "从对话中抽取实体与关系",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 多查询召回：把用户口语提问改写成一句完整检索查询（不编造事实），
        # 与原查询**并集**召回后统一 rerank。实测（2026-11-08，717 条合成语料）
        # 未命中救回 23/25、已命中零破坏；必须绑 1s 级小模型（9B 级），
        # 大模型（5.3s）会吃掉对话召回预算 → 未绑定时按 tier 1 兜底并受 2.5s 超时保护。
        "feature_key": "memory_query_rewrite",
        "feature_name": "记忆检索查询改写",
        "feature_category": "memory",
        "feature_description": "召回前把口语问句改写成完整检索查询，与原查询并集召回（超时/失败自动退回单查询）",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_explicit_detection",
        "feature_name": "显式陈述检测",
        "feature_category": "memory",
        "feature_description": "判断用户是否显式要求记住某事",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_policy_routing",
        "feature_name": "查询意图分类",
        "feature_category": "memory",
        "feature_description": "记忆检索前的查询意图与视图选路",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_salience_scoring",
        "feature_name": "显著性评分",
        "feature_category": "memory",
        "feature_description": "评估记忆内容的显著性/值得记住程度",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "memory_skill_emergence",
        "feature_name": "技能涌现",
        "feature_category": "memory",
        "feature_description": "从重复任务中归纳可复用技能（含检索指纹）",
        "model_type": "chat",
        "fallback_tier": "1",
        # **平台承担成本**（2026-12-04 用户决策）：
        # 「直接把整个记忆巩固设定成平台承担成本就可以了，这样用户完全无感知」
        #
        # 理由：记忆巩固是每日 03:00 的定时批处理，用户当时不在工作——
        # 半夜扣算力不可接受；且涌现/升级是纯文本处理，成本量级很小；
        # 此前的升级入口还挂在「管理员审批装工具」上，用户无法拒绝。
        # 与其余 memory_* feature（全部 billable=False）保持一致。
        "billable": False,
    },
    {
        "feature_key": "memory_write_conflict_resolution",
        "feature_name": "写时冲突判定",
        "feature_category": "memory",
        "feature_description": "写入记忆时判定覆盖/合并/冲突处理",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "prompt_optimization",
        "feature_name": "提示词优化",
        "feature_category": "assistant",
        "feature_description": "优化用户提供的提示词",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        "feature_key": "rerank_fallback",
        "feature_name": "重排兜底",
        "feature_category": "conversation",
        "feature_description": "无专用 rerank 模型时的 LLM 重排兜底",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        "feature_key": "schema_assistant",
        "feature_name": "Schema 助手",
        "feature_category": "assistant",
        "feature_description": "辅助生成/修正 OpenAPI 与 MCP Schema",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        "feature_key": "tag_assignment",
        "feature_name": "标签分配",
        "feature_category": "assistant",
        "feature_description": "为应用/工作流/知识库自动分配标签",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 知识库检索无命中时的查询扩展（query rewrite + HyDE）。系统自动行为不计费；
        # 默认随功能开关启用，未显式绑定时按 fallback_tier 回退；管理员可关闭或绑定专用模型。
        "feature_key": "knowledge_query_rewrite",
        "feature_name": "知识库查询改写",
        "feature_category": "general",
        "feature_description": "知识库检索无命中时改写查询/HyDE 扩展（可按功能开关关闭或绑定专用模型）",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 数字人口播按秒计费：提交预扣、完成结算；售价/成本在资源行（billing_unit=second）。
        "feature_key": "digital_human",
        "feature_name": "数字人口播（按秒）",
        "feature_category": "chat",
        "feature_description": "口播视频按实际时长计费，提交预扣、完成多退少补",
        "model_type": "digital_human",
        "fallback_tier": "1",
        "billable": True,
    },
    {
        # L1 对话式创作导师：把用户口语化经验整理成分身草稿（不计费）。
        "feature_key": "persona_guide",
        "feature_name": "分身创作导师",
        "feature_category": "conversation",
        "feature_description": "L1 对话式创作的导师模型：根据问答生成结构化分身草稿（不计费）",
        "model_type": "chat",
        "fallback_tier": "1",
        "billable": False,
    },
    {
        # 分身调用按次计费：价格在 persona_listing，由 charge_resource 固定算力通道扣费；
        # billable=False 时平台承担（内部试用期可关闭）。
        "feature_key": "persona_call",
        "feature_name": "合伙人分身调用",
        "feature_category": "conversation",
        "feature_description": "调用分身时按分身单价扣算力；关闭 billable 则平台承担",
        "model_type": "persona",
        "fallback_tier": "1",
        "billable": True,
    },
]

# 启动补齐清单 = AI 功能 + 工具计费开关。
# 工具计费开关只被 feature_billable 读取，不属于公共 AI 目录（列表默认不返回）。
ALL_FEATURE_SEEDS: list[dict[str, Any]] = [*_BUILTIN_FEATURES, *TOOL_BILLING_SWITCHES]


@inject
@dataclass
class PublicAIFeatureService:
    """公共 AI 功能配置读取服务。"""

    db: SQLAlchemy

    def ensure_builtin_features(self) -> int:
        """启动时补齐系统预置的 feature_key 记录。

        清单 = 公共 AI 功能（_BUILTIN_FEATURES）+ 工具计费开关（TOOL_BILLING_SWITCHES，
        只被 feature_billable 读取，不出现在公共 AI 目录）。已存在的 feature_key
        不覆盖（保留管理员配置）。返回新插入的记录数。
        """
        inserted = 0
        for feat in ALL_FEATURE_SEEDS:
            existing = self.get_feature_config(feat["feature_key"])
            if existing is not None:
                continue
            try:
                self.db.session.add(PublicAIFeatureConfig(
                    feature_key=feat["feature_key"],
                    feature_name=feat["feature_name"],
                    feature_category=feat["feature_category"],
                    feature_description=feat["feature_description"],
                    model_config_id=None,
                    enabled=bool(feat.get("default_enabled", True)),
                    fallback_tier=feat["fallback_tier"],
                    model_type=feat["model_type"],
                    billable=feat["billable"],
                    extra_config={},
                ))
                inserted += 1
            except Exception:
                logger.warning(
                    "ensure_builtin_features: 插入失败 feature_key=%s",
                    feat["feature_key"],
                    exc_info=True,
                )
        if inserted > 0:
            self.db.session.commit()
            logger.info("ensure_builtin_features: 补齐 %d 条预置功能配置", inserted)
        return inserted

    def get_feature_config(self, feature_key: str) -> PublicAIFeatureConfig | None:
        """按 feature_key 读取配置记录，不存在返回 None。"""
        try:
            return self.db.session.query(PublicAIFeatureConfig).filter_by(
                feature_key=feature_key,
            ).first()
        except Exception:
            logger.warning("get_feature_config: 读取失败 feature_key=%s", feature_key, exc_info=True)
            return None

    def get_feature_model_config(self, feature_key: str) -> ResourcePoolConfig | None:
        """读取功能绑定的 resource_pool_config 记录。

        优先返回 model_config_id 指向的模型；未配置或不可用时返回 None
        （调用方应根据 fallback_tier 自动降级）。
        """
        cfg = self.get_feature_config(feature_key)
        # 工具计费开关不是 AI 功能：即使历史上误绑过模型也绝不返回，
        # 防止 `get_feature_model` 把计费开关当成 LLM 配置使用。
        if (
            cfg is None
            or getattr(cfg, "feature_category", "") == "tool"
            or not cfg.enabled
            or cfg.model_config_id is None
        ):
            return None
        try:
            model = self.db.session.query(ResourcePoolConfig).filter_by(
                id=cfg.model_config_id,
            ).first()
        except Exception:
            logger.warning("get_feature_model_config: 模型查询失败 feature_key=%s", feature_key, exc_info=True)
            return None
        if model is None or (model.status or "").lower() != "active":
            # 绑定失效必须**显式**记录：调用方会按 fallback_tier 降级，
            # 但管理员需要知道「配置里看起来绑了模型，实际没生效」。
            logger.warning(
                "公共 AI 绑定模型已失效，按 fallback_tier 显式降级 "
                "feature_key=%s model_config_id=%s status=%s exists=%s",
                feature_key,
                cfg.model_config_id,
                getattr(model, "status", "missing"),
                model is not None,
            )
            return None
        return model

    def touch_last_called(self, feature_key: str) -> None:
        """更新功能最后调用时间，用于管理员识别未使用的配置。

        在 get_feature_model() 成功返回时调用。采用低频更新策略：同进程内 60s 内
        重复调用跳过，避免高频功能每次调用都写库。
        """
        import time as _time
        now = _time.time()
        cache_key = f"_touch_ts:{feature_key}"
        last = getattr(self, cache_key, 0)
        if now - last < 60:
            return
        setattr(self, cache_key, now)
        try:
            from sqlalchemy import text
            self.db.session.execute(
                text(
                    "UPDATE public_ai_feature_config SET last_called_at = NOW() "
                    "WHERE feature_key = :key"
                ),
                {"key": feature_key},
            )
            self.db.session.commit()
        except Exception:
            logger.debug("touch_last_called 更新失败 feature_key=%s", feature_key, exc_info=True)
            self.db.session.rollback()

    def get_feature_fallback_tier(self, feature_key: str) -> str:
        """读取功能的回退档位，未配置返回默认档位。

        档位口径为模型池的数字档位字符串（"0"~"5"，见 resource_pool_config.tier /
        model_tier_policy.tier_code），缺省回落到标准档 "2"。历史字符串档位
        （cheap/standard/strong）经 canonical_tier_code 归一化；无法识别时显式
        告警并回落默认档，绝不把未知值透传给档位解析（否则会静默走默认模型）。
        """
        cfg = self.get_feature_config(feature_key)
        raw_tier = (cfg.fallback_tier or "").strip() if cfg is not None else ""
        if not raw_tier:
            return DEFAULT_FALLBACK_TIER
        tier = canonical_tier_code(raw_tier)
        if not is_tier_code(tier):
            logger.warning(
                "功能 fallback_tier 非法，已回落默认档位 feature_key=%s raw=%r default=%s",
                feature_key,
                raw_tier,
                DEFAULT_FALLBACK_TIER,
            )
            return DEFAULT_FALLBACK_TIER
        return tier

    def get_feature_model_type(self, feature_key: str) -> str:
        """读取功能所需的模型类型，未配置返回 'chat'。"""
        cfg = self.get_feature_config(feature_key)
        if cfg is None:
            return "chat"
        return (cfg.model_type or "chat").lower()

    def is_feature_enabled(self, feature_key: str) -> bool:
        """功能是否启用。未配置记录视为启用（走 fallback）。"""
        cfg = self.get_feature_config(feature_key)
        if cfg is None:
            return True
        return bool(cfg.enabled)

    def is_tool_billing_switch(self, feature_key: str) -> bool:
        """该 feature_key 是否只是工具计费开关（不属于公共 AI 模型绑定目录）。

        用启动清单做零 DB 判断：`get_feature_model()` 是记忆/路由热路径，
        不能为一次防护多打一条 SQL。
        """
        return str(feature_key or "") in TOOL_BILLING_SWITCH_KEYS

    def list_all_features(self) -> list[PublicAIFeatureConfig]:
        """列出公共 AI 功能（不含工具计费开关），用于管理后台模型绑定页。"""
        return (
            self.db.session.query(PublicAIFeatureConfig)
            .filter(PublicAIFeatureConfig.feature_category != "tool")
            .order_by(
                PublicAIFeatureConfig.feature_category.asc(),
                PublicAIFeatureConfig.feature_key.asc(),
            )
            .all()
        )

    def list_tool_billing_switches(self) -> list[PublicAIFeatureConfig]:
        """列出工具计费开关（唯一一套：「工具管理 → 凭证与计费」使用）。"""
        return (
            self.db.session.query(PublicAIFeatureConfig)
            .filter(PublicAIFeatureConfig.feature_category == "tool")
            .order_by(PublicAIFeatureConfig.feature_key.asc())
            .all()
        )

