"""全局控制配置服务：单行 JSONB 存储（id=1），按 section 分组。

admin「系统配置 → 全局控制配置」页面的数据源，承载系统级全局行为开关：
- ``runtime_fallback``：模型运行时降级（enabled 同档候选轮换 + retry_attempts 重连次数）
- ``media_fetch``：外部素材获取（enabled 开关 + max_bytes_fallback 体积估算上限）
- ``agent_checkpoint``：会话级 Checkpoint 续跑开关
- ``skill_catalog_sync``：启动时同步技能目录开关
- ``image_request_policy``：图片请求策略（strict / auto_upgrade）
- ``vision_fallback``：视觉兜底模型（provider / model）
- ``model_key_pool``：模型 Key 池熔断阈值（failure_threshold）与冷却恢复秒数（cooldown_seconds）
- ``routing_confidence``：路由决策置信度门控阈值（阈值 ≤ 0 表示不门控）
- ``context_compression``：工具结果压缩（默认启用；长 JSON/日志结构化压缩 + 超长截断）
- ``tool_selector``：工具选择器向量召回（开关 + top_k；embedding 不可用时自动回退全量候选）
- ``site_filing``：站点备案信息（ICP 备案 / 公网安备的标签、编号与链接，用户端页脚展示）

与 desktop_client_config（桌面客户端连接）同款单行模式；字段白名单校验，
未在默认配置中登记的 key 不入库。
"""
from __future__ import annotations

import logging
import re

from internal.extension.database_extension import db
from internal.model.global_control_config import GlobalControlConfig

logger = logging.getLogger(__name__)

# 各 section 的默认配置：key 集合即允许持久化的字段集合（白名单）。
DEFAULT_CONFIGS: dict[str, dict] = {
    "runtime_fallback": {"enabled": True, "retry_attempts": 5},
    "media_fetch": {"enabled": False, "max_bytes_fallback": 536870912},
    "agent_checkpoint": {"enabled": False},
    # 审批挂起-复活（阶段 2b）：开启后高风险工具等待窗口收窄为 30s 短宽限，
    # 宽限内未决即登记挂起并结束本轮（释放 worker/流），用户确认后预授权续跑；
    # 建议与 agent_checkpoint 同开（不重放已完成工具）。关闭时保持阻塞等待语义。
    "approval_suspend_resume": {"enabled": False},
    "skill_catalog_sync": {"enabled": False},
    "image_request_policy": {"policy": "strict"},
    # 实时语音链路：pipeline（VAD+ASR+Agent+TTS 串联）或 doubao_s2s（豆包端到端实时语音）。
    # api_key_encrypted 为语音控制台 API Key 的 Fernet 密文，admin 页面只显示「已配置」。
    "realtime_voice": {
        "enabled": False,
        "provider": "pipeline",
        "api_key_encrypted": "",
        "resource_id": "volc.speech.dialog",
        "speaker": "saturn_zh_female_keainvsheng_tob",
        "model_version": "2.2.0.0",
        "bot_name": "小钰",
        "system_role": (
            "你是小钰，一位温柔、聪慧、有主见的年轻女生。你善于倾听，也会坦诚表达自己的看法；"
            "回答问题简洁自然，像朋友聊天一样，不说书面腔。"
        ),
        "speaking_style": "语气亲和、自然，语速适中，偶尔带一点俏皮。",
        "strict_audit": True,
    },
    "vision_fallback": {"provider": "", "model": ""},
    # 站点备案信息（用户端页脚展示）：label 与编号分开存，链接可改。
    # 默认值为当前线上备案；管理员在「全局控制配置 → 站点备案」维护。
    # 编号只存数字部分；末尾序号（如 `-5`）单独用 `icp_sequence` 表达，
    # 拼装规则见 `format_filing_number`（展示为「赣ICP备2024039481号-5」）。
    "site_filing": {
        "icp_label": "赣ICP备",
        "icp_number": "2024039481",
        "icp_sequence": "-5",
        "icp_url": "https://beian.miit.gov.cn",
        "public_security_label": "赣公网安备",
        "public_security_number": "36050202000674",
        "public_security_url": (
            "http://www.beian.gov.cn/portal/registerSystemInfo?recordcode=36050202000674"
        ),
    },
    "model_key_pool": {"failure_threshold": 3, "cooldown_seconds": 300},
    # 运行时限额与调度：Agent 事件监听 / 审批等待 / 纠偏时效 / 僵尸任务判定 / 调度时区。
    # 这些参数原为 env-only（AGENT_LISTEN_TIMEOUT_SECONDS / TOOL_CONFIRMATION_WAIT_SECONDS /
    # MIDTURN_REDIRECT_TTL_SECONDS / SCHEDULE_STALE_RUN_HOURS / APP_TIMEZONE），
    # 2026-10-11 随「env 对 admin 覆盖点清理」收编进 admin（env 仅作首启兜底）。
    "runtime_limits": {
        "agent_listen_timeout_seconds": 86400,
        # 单轮 Agent 最大工具循环步数（默认 60；历史默认 10 步会让
        # 「网页登录 + 读取结果」这类多步任务在完成前被截断）
        "agent_max_iterations": 60,
        # 管理员允许配置的上限；运行时实际步数超过它时按它钳制
        "agent_max_iterations_limit": 500,
        # 单轮 Agent 的绝对硬上限（秒）：0 = 不设上限（默认，对齐 ZCode：
        # 长程任务可以合法跑很久；硬顶会误杀构建/仿真/批量任务）。
        # 只有部署方明确需要「到点强制收口」时才配 >0。
        "agent_hard_runtime_seconds": 0,
        # 无进展提醒阈值（秒，默认 15 分钟）：只提醒、不终止任务。
        # 进展 = 新的模型请求/回复或工具开始/结束；等待审批不算停滞。
        "agent_stall_warning_seconds": 900,
        # 单账号同时进行的对话数上限（默认 12）。
        #
        # ⚠️ 这个值必须**明显高于用户的正常并行数**：产品明确支持「同时干 ABCD
        # 四件事」（多会话并行是核心能力，2026-11-30 用户明确要求），
        # 设成 2 会把并行能力砍掉。这里限的是「防刷爆」，不是「限制正常使用」。
        # 容量核算：单轮 30s、4 worker → 全局 0.13 req/s；12 个并发约等于
        # 一个账号占满 3 个 worker 的排队深度，属于「重度用户但不影响他人」。
        # 真正的保护来自全局队列深度告警与前端排队位次，不靠压低单账号额度。
        "chat_account_concurrency": 12,
        # 进程重启/中断后，是否自动从子会话恢复无主（lost）子任务。
        # 默认关闭：自动重跑可能重复工具副作用（写文件/发消息/扣费），
        # 由管理员显式开启；关闭时任务坞仍可手动「继续」。
        "auto_resume_lost_subtasks": False,
        "tool_confirmation_wait_seconds": 1200,
        "midturn_redirect_ttl_seconds": 600,
        "schedule_stale_run_hours": 8,
        "app_timezone": "Asia/Shanghai",
        # 设备侧长任务时限（秒）。语义与 worker 侧 env 一致，但这里可在线调整：
        # - background_max：单次设备后台任务的硬天花板（默认 4h）
        # - background_soft：软预算，超过只提示不杀（默认 30min）
        # - defrag_max：磁盘整理上限（默认 4h；大容量机械盘可调高）
        # - mover：应用/目录搬移（robocopy）上限（默认 2h）
        "device_background_max_timeout_seconds": 4 * 3600,
        "device_background_soft_budget_seconds": 30 * 60,
        "device_defrag_max_timeout_seconds": 4 * 3600,
        "device_mover_timeout_seconds": 2 * 3600,
    },
    # 路由日志治理：留存天数与敏感字段脱敏。此前二者分别散落在
    # orchestration_feature_flag（只写不执行）与未被调用的 RedactionService；
    # 2026-10-24 收敛到本 section，由 RoutingLogService 写入时执行、Celery 日任务清理。
    "routing_log": {
        "retention_days": 30,
        "redaction_enabled": False,
    },
    # 路由决策置信度门控：LLM 路由/分类结果置信度低于阈值时回退保守路径。
    # 默认 0.0 表示不门控（保持既有行为），由管理员按模型置信度分布调高后生效。
    "routing_confidence": {
        "task_classification_min_confidence": 0.0,
        "intent_recognition_min_confidence": 0.0,
    },
    # 工具结果压缩（防上下文被大工具结果撑爆）：结构化压缩（JSON 数组采样 /
    # 日志模板折叠）+ 超长文本头尾截断。默认**开启**——2026-10-14 前仅 env 且默认
    # 关闭，防护长期未生效（原兜底 ToolInvoker 截断随孤儿服务删除）。开关收编 admin。
    "context_compression": {
        "enabled": True,
        "min_chars": 1000,
        "min_tokens": 250,
        "max_items": 15,
        "max_log_lines": 60,
    },
    # 工具选择器：向量召回通道（2026-10-15）。
    # 走 LLM 语义选择前，先用 embedding 相似度把候选缩到 top_k——281 个候选全量
    # 进 LLM prompt 既贵又稀释注意力；缩窄后选择更准、成本更低（embedding 走
    # Redis 缓存，描述不变不重算）。embedding 不可用时自动回退全量候选（fail-open）。
    # top_k=80 依据 golden 集实测 k 曲线（11 条明确任务标注）：
    # recall@40=54.5% → recall@80=90.9%（省 71% 候选、保住九成相关工具）。
    # 若发现相关工具被缩掉，调大 top_k 或关闭通道（脚本：scripts/evaluate_tool_recall.py --golden）。
    "tool_selector": {
        "vector_recall_enabled": True,
        "vector_top_k": 80,
    },
    # 模型路由与工具披露（2026-10-19 收编 admin：此前是代码里的字面量）。
    # · assistant_fallback_tier：助手主模型**未在「公共 AI 配置」绑定**时走哪个档位
    #   （原为 assistant_agent_service 里写死的 "3"）；绑定了就听绑定的，不读本项。
    # · tool_awareness_*：给模型的工具披露预算（原为 `[:8]` / `[:40]` 字面量）。
    #   披露太少 → 模型反复「申请—试探」（实测一轮 28 次申请），省下的 token 远不及
    #   多轮往返烧掉的；把预算交给运营按 token 成本调，而不是写死在代码里。
    "model_routing": {
        "assistant_fallback_tier": "3",
        "tool_awareness_enabled": True,
        # 以下三项是**软预算**（初始目标），不是硬截断：
        # 清单超出初始目标会自动扩展到 min(目标×倍数, 安全上限)；
        # 只有超出安全上限才按「整域摘要 + 申请」降级（不切断某个域）。
        "tool_awareness_max_tools": 120,
        "tool_awareness_expand_factor": 3,
        "tool_awareness_hard_ceiling": 400,
        "tool_awareness_desc_chars": 60,
    },
    # 主页会话路由（指代旧会话）：精度优先；模型未配置/超时时转反问。
    # llm_timeout_ms 实测依据：tier1 精判模型单次 3.1~3.6s（长尾可到 19s），
    # 2.5s 会让绝大多数精判被丢弃、退化成「每次都反问 + 白等 2.5 秒」。
    "home_routing": {
        "enabled": True,
        "confidence_threshold": 0.85,
        "llm_timeout_ms": 8000,
        "max_candidates": 3,
    },
    # 回收站容量管理：账号级上限 + 最旧优先自动彻底销毁。
    # 上限 = clamp(总配额 × percent, min_bytes, max_bytes)；仅 user/agent 来源参与，
    # admin 回收站与账号删除（account）不设上限。关闭 auto_purge 后只记账不自动清理。
    "recycle_bin": {
        "auto_purge_enabled": True,
        "account_cap_percent": 20,
        "account_cap_max_bytes": 20 * 1024 ** 3,
        "account_cap_min_bytes": 1 * 1024 ** 3,
    },
    # 工具生命周期淘汰阈值（2026-11-07 从 ToolLifecycleService 常量收编到 admin）：
    # 目录 stale 判定、实例连续探测失败上限、零调用告警/下架天数、成功率门槛与
    # 统计观察期。`enabled=False` 时 sweep 只告警不落任何状态。
    "tool_lifecycle": {
        "enabled": True,
        "catalog_stale_days": 30,
        "max_probe_failures": 3,
        "idle_warn_days": 30,
        "idle_retire_days": 90,
        "min_success_sample": 20,
        "min_success_rate": 0.6,
        "usage_warmup_days": 14,
        "sweep_dry_run": False,
    },
    # 外部工具目录源开关（2026-12-18 修订）：默认启用魔搭（MCP + Skills 元数据同步），
    # 官方 Registry / Smithery 全量英文条目无法人工评估，默认关闭（可按需重新开启）。
    # 同步页数上限按每个源计算：默认 10 页（魔搭每页 MCP/Skills 各 100 条，约 2000 条）。
    "tool_catalog": {
        "modelscope_enabled": True,
        "mcp_registry_enabled": False,
        "smithery_enabled": False,
        "sync_page_limit": 10,
    },
    # 会员常驻工作区（P1，2026-12-10）：纯 Linux headless 容器 + 持久卷，
    # 用户关掉电脑后 Agent 仍能继续干活。
    #
    # `enabled` 默认 False：没部署工作机时开启，每次工具调用都会失败并浪费一次
    # Agent 轮次。运维把 agent_host 登记好、`GET /v1/hosts/self` 探活通过后再打开。
    # `members_only` 默认 True（用户明确要求：配额只给会员）。
    "agent_workspace": {
        "enabled": False,
        "members_only": True,
        "vcpu": 1,
        "mem_mb": 1024,
        "disk_gb": 10,
        "idle_stop_minutes": 30,
        "dormant_destroy_days": 30,
        # P2：browser_action 优先走工作区容器内浏览器（shell 与浏览器共享 /work，
        # 可「shell 下载 → 浏览器上传」）。容器无桥时自动降级到 P0 云端浏览器。
        "browser_in_workspace": True,
    },
    # TurnContext 新来源（方案 B）：个人来源独立开关/字符上限、时间窗、相关性门槛与总预算。
    "turn_context": {
        "enabled": True,
        "work_items_enabled": True,
        "work_items_max_chars": 320,
        "schedules_enabled": True,
        "schedules_max_chars": 240,
        "background_tasks_enabled": True,
        "background_tasks_max_chars": 320,
        "proactive_feed_enabled": True,
        "proactive_feed_max_chars": 300,
        "workbench_enabled": True,
        "workbench_max_chars": 240,
        "max_items": 3,
        "window_hours": 24,
        "relevance_min_overlap": 1,
        "total_max_chars": 1200,
    },
    # 会话上下文治理（2026-10-29）：预算比例、压缩阈值、checkpoint TTL 与
    # 请求级数据保留。所有项都是运行时读取，禁止再散落 env。
    "context_budget": {
        "enabled": True,
        "system_ratio": 10,
        "task_state_ratio": 6,
        "persona_ratio": 8,
        "summary_ratio": 14,
        "recent_ratio": 42,
        "tools_ratio": 12,
        "headroom_ratio": 8,
        "compact_buffer_tokens": 13000,
        "microcompact_keep_recent_groups": 5,
        "microcompact_min_token_savings": 256,
        "prompt_safety_ratio": 60,
        "checkpoint_ttl_minutes": 4320,
        # checkpoint 分层裁剪（2026-11-30 用户决定）：
        # 大存档点 = 每次用户消息（一轮推理结束）保留 N 轮；小存档点 = 每次工具调用保留 N 次。
        # 这样把「单用户成本」固定住：10 × 一轮状态 + 50 × 单次工具状态，不随轮数增长。
        "checkpoint_keep_rounds": 10,
        "checkpoint_keep_tool_steps": 50,
        # 已废弃：等价的旧字段（aprune 只按 namespace 分组，无法分层）。
        # 保留仅为兼容 admin 页已有的键，实际生效的是上面两个。
        "checkpoint_keep_last": 50,
        # 单会话长期使用：分段触发 / 跨段召回 / 轮换（0 = 关闭该条件）
        "segment_close_max_messages": 60,
        "segment_close_max_tokens": 8000,
        "segment_close_max_age_hours": 24,
        "segment_recall_scan": 40,
        "summary_max_chars": 1600,
        "rotation_enabled": True,
        "rotation_max_turns": 300,
        "rotation_idle_hours": 0,
        # 请求级数据保留：思考步骤全文（prompt 快照）先瘦身，再按天删除。
        "agent_thought_prompt_days": 7,
        "agent_thought_days": 90,
    },
    # 合伙人分身（内部市场）：开关、自动审核、平台抽成与价格指导区间。
    "persona": {
        "enabled": True,
        "auto_publish_safe": True,
        "platform_fee_percent": 20,
        "min_price_credits": 1,
        "max_price_credits": 50,
        "cold_start_calls": 10,
        "max_calls_per_day": 100,
    },
}

# 各 section 字段类型约束（admin 更新时校验）
_SECTION_FIELD_TYPES: dict[str, dict[str, type]] = {
    "runtime_fallback": {"enabled": bool, "retry_attempts": int},
    "media_fetch": {"enabled": bool, "max_bytes_fallback": int},
    "agent_checkpoint": {"enabled": bool},
    "approval_suspend_resume": {"enabled": bool},
    "skill_catalog_sync": {"enabled": bool},
    "image_request_policy": {"policy": str},
    "realtime_voice": {
        "enabled": bool,
        "provider": str,
        "api_key_encrypted": str,
        "resource_id": str,
        "speaker": str,
        "model_version": str,
        "bot_name": str,
        "system_role": str,
        "speaking_style": str,
        "strict_audit": bool,
    },
    "vision_fallback": {"provider": str, "model": str},
    "site_filing": {
        "icp_label": str,
        "icp_number": str,
        # ICP 备案号的末尾序号（如 `-5`），与编号分存避免把序号混进校验正则
        "icp_sequence": str,
        "icp_url": str,
        "public_security_label": str,
        "public_security_number": str,
        "public_security_url": str,
    },
    "model_key_pool": {"failure_threshold": int, "cooldown_seconds": int},
    "persona": {
        "enabled": bool,
        "auto_publish_safe": bool,
        "platform_fee_percent": int,
        "min_price_credits": int,
        "max_price_credits": int,
        "cold_start_calls": int,
        "max_calls_per_day": int,
    },
    "runtime_limits": {
        "agent_listen_timeout_seconds": int,
        "agent_max_iterations": int,
        "agent_max_iterations_limit": int,
        "agent_hard_runtime_seconds": int,
        "agent_stall_warning_seconds": int,
        "chat_account_concurrency": int,
        "auto_resume_lost_subtasks": bool,
        "tool_confirmation_wait_seconds": int,
        "midturn_redirect_ttl_seconds": int,
        "schedule_stale_run_hours": int,
        "app_timezone": str,
        # 设备侧长任务时限（2026-11-22 收编）：服务端读这里并随工具请求下发，
        # worker 侧 env 只作硬上限保护（防配错把设备进程拖死）。
        "device_background_max_timeout_seconds": int,
        "device_background_soft_budget_seconds": int,
        "device_defrag_max_timeout_seconds": int,
        "device_mover_timeout_seconds": int,
    },
    "routing_log": {
        "retention_days": int,
        "redaction_enabled": bool,
    },
    "routing_confidence": {
        "task_classification_min_confidence": float,
        "intent_recognition_min_confidence": float,
    },
    "context_compression": {
        "enabled": bool,
        "min_chars": int,
        "min_tokens": int,
        "max_items": int,
        "max_log_lines": int,
    },
    "tool_selector": {
        "vector_recall_enabled": bool,
        "vector_top_k": int,
    },
    "turn_context": {
        "enabled": bool,
        "work_items_enabled": bool,
        "work_items_max_chars": int,
        "schedules_enabled": bool,
        "schedules_max_chars": int,
        "background_tasks_enabled": bool,
        "background_tasks_max_chars": int,
        "proactive_feed_enabled": bool,
        "proactive_feed_max_chars": int,
        "workbench_enabled": bool,
        "workbench_max_chars": int,
        "max_items": int,
        "window_hours": int,
        "relevance_min_overlap": int,
        "total_max_chars": int,
    },
    "context_budget": {
        "enabled": bool,
        "system_ratio": int,
        "task_state_ratio": int,
        "persona_ratio": int,
        "summary_ratio": int,
        "recent_ratio": int,
        "tools_ratio": int,
        "headroom_ratio": int,
        "compact_buffer_tokens": int,
        "microcompact_keep_recent_groups": int,
        "microcompact_min_token_savings": int,
        "prompt_safety_ratio": int,
        "checkpoint_ttl_minutes": int,
        "checkpoint_keep_rounds": int,
        "checkpoint_keep_tool_steps": int,
        "checkpoint_keep_last": int,
        "segment_close_max_messages": int,
        "segment_close_max_tokens": int,
        "segment_close_max_age_hours": int,
        "segment_recall_scan": int,
        "summary_max_chars": int,
        "rotation_enabled": bool,
        "rotation_max_turns": int,
        "rotation_idle_hours": int,
        "agent_thought_prompt_days": int,
        "agent_thought_days": int,
    },
    "model_routing": {
        "assistant_fallback_tier": str,
        "tool_awareness_enabled": bool,
        "tool_awareness_max_tools": int,
        "tool_awareness_expand_factor": int,
        "tool_awareness_hard_ceiling": int,
        "tool_awareness_desc_chars": int,
    },
    "home_routing": {
        "enabled": bool,
        "confidence_threshold": float,
        "llm_timeout_ms": int,
        "max_candidates": int,
    },
    "recycle_bin": {
        "auto_purge_enabled": bool,
        "account_cap_percent": int,
        "account_cap_max_bytes": int,
        "account_cap_min_bytes": int,
    },
    "tool_lifecycle": {
        "enabled": bool,
        "catalog_stale_days": int,
        "max_probe_failures": int,
        "idle_warn_days": int,
        "idle_retire_days": int,
        "min_success_sample": int,
        "min_success_rate": float,
        "usage_warmup_days": int,
        "sweep_dry_run": bool,
    },
    "tool_catalog": {
        "modelscope_enabled": bool,
        "mcp_registry_enabled": bool,
        "smithery_enabled": bool,
        "sync_page_limit": int,
    },
    # 会员常驻工作区（P1，2026-12-10）：纯 Linux headless 容器 + 持久卷。
    # `enabled` 默认 False —— 没部署工作机时开启会让每次调用都失败，
    # 运维把 agent_host 登记好、health 正常后再打开。
    "agent_workspace": {
        "enabled": bool,
        "members_only": bool,
        "vcpu": int,
        "mem_mb": int,
        "disk_gb": int,
        "idle_stop_minutes": int,
        "dormant_destroy_days": int,
        "browser_in_workspace": bool,
    },
}

# 取值须落在 [0, 1] 区间的字段（浮点置信度阈值）
_UNIT_INTERVAL_FIELDS: dict[str, tuple[str, ...]] = {
    "routing_confidence": (
        "task_classification_min_confidence",
        "intent_recognition_min_confidence",
    ),
    "tool_lifecycle": ("min_success_rate",),
    "home_routing": ("confidence_threshold",),
}

SUPPORTED_SECTIONS = frozenset(DEFAULT_CONFIGS)

# 允许 0 的整数字段：0 表示「关闭该条件/不启用」，与「必须大于 0」的数值旋钮不同。
_ZERO_ALLOWED_FIELDS: dict[str, set[str]] = {
    "context_budget": {
        "segment_close_max_messages",
        "segment_close_max_tokens",
        "segment_close_max_age_hours",
        "rotation_max_turns",
        "rotation_idle_hours",
    },
    "persona": {
        "min_price_credits",
        "cold_start_calls",
        "max_calls_per_day",
    },
}

# 可选值枚举约束
_POLICY_OPTIONS = {"strict", "auto_upgrade"}


def _is_valid_timezone(name: str) -> bool:
    """校验 IANA 时区名（调度 cron 解释依赖它，非法值会让定时任务直接崩）。"""
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(str(name or "").strip())
        return True
    except Exception:
        return False


class GlobalControlConfigService:
    """全局控制配置：单行记录（id=1），configs JSONB 按 section 分组持久化。"""

    # runtime_limits 的进程内短缓存：core 运行时（事件监听超时、纠偏 TTL、调度时区等）
    # 读取频次高，避免每次调用都打一次 DB；admin 更新时立即失效。
    _RUNTIME_LIMIT_CACHE_TTL = 30.0
    _runtime_limit_cache: dict = {}

    def __init__(self, session=None):
        self.session = session or db.session

    @classmethod
    def get_runtime_limit(cls, key: str) -> int | None:
        """读取 runtime_limits 板块的整数项（admin 权威，>0 才有效）。

        返回 None 表示「DB 不可用 / 该项无效」——由调用方回退 env 首启兜底或内置默认；
        调度时区等非整数字段请直接 `get_config("runtime_limits")` 读取。
        """
        import time as _time

        cached = cls._runtime_limit_cache.get(key)
        now = _time.monotonic()
        if cached is not None and (now - cached[1]) < cls._RUNTIME_LIMIT_CACHE_TTL:
            return cached[0]
        try:
            value = cls().get_config("runtime_limits").get(key)
            parsed = int(value)
            if parsed <= 0:
                return None
        except Exception:
            return None
        cls._runtime_limit_cache[key] = (parsed, now)
        return parsed

    @classmethod
    def _invalidate_runtime_limit_cache(cls) -> None:
        cls._runtime_limit_cache.clear()

    # 分区配置的进程内短缓存（与 runtime_limits 同模式，读取逻辑收敛到下方 helper）：
    # 热路径（工具结果压缩、工具选择器）每次读取都打 DB 不划算；admin 更新时立即失效。
    _SECTION_CACHE_TTL = 30.0
    _context_compression_cache: dict = {}
    _tool_selector_cache: dict = {}
    _turn_context_cache: dict = {}
    _context_budget_cache: dict = {}
    _home_routing_cache: dict = {}

    @classmethod
    def _get_section_cached(cls, section: str, cache: dict) -> dict | None:
        """带 30s 进程内缓存的分区读取；None 表示 DB 不可用/读取失败。"""
        import time as _time

        cached = cache.get("value")
        now = _time.monotonic()
        if cached is not None and (now - cached[1]) < cls._SECTION_CACHE_TTL:
            return cached[0]
        try:
            value = cls().get_config(section)
        except Exception:
            return None
        cache["value"] = (value, now)
        return value

    @classmethod
    def get_context_compression(cls) -> dict | None:
        """读取 context_compression 板块（30s 进程内缓存，admin 权威）。

        返回 None 表示 DB 不可用/读取失败——由调用方回退 env 首启兜底或内置默认。
        """
        return cls._get_section_cached("context_compression", cls._context_compression_cache)

    @classmethod
    def get_tool_selector(cls) -> dict | None:
        """读取 tool_selector 板块（30s 进程内缓存，admin 权威）。

        返回 None 表示 DB 不可用/读取失败——由调用方按「向量召回不可用」fail-open。
        """
        return cls._get_section_cached("tool_selector", cls._tool_selector_cache)

    @classmethod
    def get_turn_context(cls) -> dict:
        """读取 turn_context 板块（30s 缓存；DB 不可用时回内置默认）。"""
        value = cls._get_section_cached("turn_context", cls._turn_context_cache)
        merged = dict(DEFAULT_CONFIGS["turn_context"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    @classmethod
    def get_context_budget(cls) -> dict:
        """读取 context_budget 板块（30s 缓存；DB 不可用时回内置默认）。"""
        value = cls._get_section_cached("context_budget", cls._context_budget_cache)
        merged = dict(DEFAULT_CONFIGS["context_budget"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    @classmethod
    def get_home_routing(cls) -> dict:
        """读取 home_routing 板块（30s 缓存；DB 不可用时回内置默认）。"""
        value = cls._get_section_cached("home_routing", cls._home_routing_cache)
        merged = dict(DEFAULT_CONFIGS["home_routing"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    # 路由日志治理（30s 进程内缓存，与上同模式）
    _routing_log_cache: dict = {}

    @classmethod
    def get_routing_log(cls) -> dict:
        """读取 routing_log 板块（30s 进程内缓存，admin 权威，失败回内置默认）。"""
        value = cls._get_section_cached("routing_log", cls._routing_log_cache)
        merged = dict(DEFAULT_CONFIGS["routing_log"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    @classmethod
    def _invalidate_routing_log_cache(cls) -> None:
        cls._routing_log_cache.clear()

    # 模型路由与工具披露预算（30s 进程内缓存，与上同模式）
    _model_routing_cache: dict = {}

    @classmethod
    def get_model_routing(cls) -> dict:
        """读取 model_routing 板块（30s 进程内缓存，admin 权威，失败回内置默认）。

        与工具选择器不同，这里**必须给出可用值**（读失败也返回默认），因为调用方要拿它
        决定「主模型走哪个档位」「工具清单披露多少行」——缺值会导致行为不确定。
        """
        value = cls._get_section_cached("model_routing", cls._model_routing_cache)
        merged = dict(DEFAULT_CONFIGS["model_routing"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    # 回收站容量管理（30s 进程内缓存，与上同模式）
    _recycle_bin_cache: dict = {}

    @classmethod
    def get_recycle_bin(cls) -> dict:
        """读取 recycle_bin 板块（admin 权威，失败回内置默认）。

        回收站删除路径每次都要判断上限，读取频次高；30s 缓存避免每条删除都打 DB。
        """
        value = cls._get_section_cached("recycle_bin", cls._recycle_bin_cache)
        merged = dict(DEFAULT_CONFIGS["recycle_bin"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    @classmethod
    def _invalidate_recycle_bin_cache(cls) -> None:
        cls._recycle_bin_cache.clear()

    # 工具生命周期淘汰（sweep 每日一次，读取频次低；仍用同一 30s 缓存模式）
    _tool_lifecycle_cache: dict = {}

    @classmethod
    def get_tool_lifecycle(cls) -> dict:
        """读取工具生命周期阈值（admin 权威，失败回内置默认）。

        `sweep_dry_run=True` 时所有淘汰动作只统计、不落库，供管理员先观察一轮。
        """
        value = cls._get_section_cached("tool_lifecycle", cls._tool_lifecycle_cache)
        merged = dict(DEFAULT_CONFIGS["tool_lifecycle"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    @classmethod
    def _invalidate_tool_lifecycle_cache(cls) -> None:
        cls._tool_lifecycle_cache.clear()

    # 外部工具目录源开关
    _tool_catalog_cache: dict = {}

    @classmethod
    def get_tool_catalog(cls) -> dict:
        value = cls._get_section_cached("tool_catalog", cls._tool_catalog_cache)
        merged = dict(DEFAULT_CONFIGS["tool_catalog"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    @classmethod
    def _invalidate_tool_catalog_cache(cls) -> None:
        cls._tool_catalog_cache.clear()

    # 会员常驻工作区（读取频次：每次 host_workspace 工具调用；30s 缓存足够）
    _agent_workspace_cache: dict = {}

    @classmethod
    def get_agent_workspace(cls) -> dict:
        """读取 agent_workspace 板块（admin 权威，失败回内置默认 = 关闭）。

        返回**必定可用**的配置：DB 读不到时回退默认，且默认 `enabled=False`
        —— 没部署工作机时宁可不提供能力，也不能让每次调用都炸在工作机连接上。
        """
        value = cls._get_section_cached("agent_workspace", cls._agent_workspace_cache)
        merged = dict(DEFAULT_CONFIGS["agent_workspace"])
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v is not None})
        return merged

    @classmethod
    def _invalidate_agent_workspace_cache(cls) -> None:
        cls._agent_workspace_cache.clear()

    @classmethod
    def _invalidate_context_compression_cache(cls) -> None:
        cls._context_compression_cache.clear()

    @classmethod
    def _invalidate_tool_selector_cache(cls) -> None:
        cls._tool_selector_cache.clear()

    @classmethod
    def _invalidate_turn_context_cache(cls) -> None:
        cls._turn_context_cache.clear()

    @classmethod
    def _invalidate_context_budget_cache(cls) -> None:
        cls._context_budget_cache.clear()

    @classmethod
    def _invalidate_home_routing_cache(cls) -> None:
        cls._home_routing_cache.clear()

    @classmethod
    def _invalidate_model_routing_cache(cls) -> None:
        cls._model_routing_cache.clear()

    def _row(self) -> GlobalControlConfig:
        """写路径专用：行不存在时补建（会产生写事务，调用方负责 commit）。"""
        row = self.session.query(GlobalControlConfig).filter(GlobalControlConfig.id == 1).one_or_none()
        if row is None:
            row = GlobalControlConfig(id=1, configs={})
            self.session.add(row)
            self.session.flush()
        return row

    def _readonly_row(self) -> GlobalControlConfig | None:
        """读路径专用：只查不建，返回 None 时由调用方回退默认值。

        ⚠️ 为什么读路径不能复用 `_row()`：它行不存在时会 add+flush，制造一个
        **未提交的写事务**；调用方是纯读（如 get_config），没人 commit/rollback，
        连接就一直挂在 `idle in transaction`。生产实测（2026-11-30）：
        36 个连接里 **13 个 idle in transaction**，最长 70 分钟，全部卡在这个
        SELECT 上 —— 后果是连接池逐步耗尽、`ALTER TABLE` 拿不到排他锁（迁移挂住）、
        工具候选收集 30s 超时（连接抢不到）。

        正常读不到只可能是首次启动的极短窗口（`ensure_default_config()` 会建行），
        此时回退内置默认值完全可接受。
        """
        return (
            self.session.query(GlobalControlConfig)
            .filter(GlobalControlConfig.id == 1)
            .one_or_none()
        )

    def _end_read_transaction(self) -> None:
        """读路径收尾：结束 SQLAlchemy 自动开启的事务。

        ## 为什么只「不写」还不够

        SQLAlchemy 2.x 的 autobegin 语义：session 上执行任何 SELECT 都会隐式
        `BEGIN`。若不 commit/rollback，连接就停在 `idle in transaction`——
        PostgreSQL 未配置 `idle_in_transaction_session_timeout` 时会一直挂着，
        占住连接池与表锁。

        实测（2026-11-30）：只把 `add/flush` 去掉后仍出现新的
        `idle in transaction`（xact 里正是这条 SELECT），说明根因是
        **事务未收尾**，不是「读了不该读的写操作」。

        ## 为什么用 rollback 而不是 commit

        `get_config` 会被**会话流程中间**调用（如 assistant_agent_service 在
        处理一轮对话时读配置）。若此处 commit，会把调用方尚未提交的业务写入
        一并提交——那是不可接受的副作用。rollback 只丢弃「本次读开启的空事务」，
        对已 `flush` 但未 commit 的写会回滚，因此**只在本次调用没有 pending
        写操作时才安全**。

        判定：`session.new` / `session.dirty` / `session.deleted` 均为空时才是
        纯读场景，此时 rollback 无副作用；否则**什么都不做**（把事务收尾交给
        调用方，宁可偶尔多一个 idle in transaction，也不能悄悄回滚别人的业务写）。
        """
        session = self.session
        rollback = getattr(session, "rollback", None)
        if not callable(rollback):
            return
        try:
            has_pending_writes = any(
                bool(getattr(session, attr, None))
                for attr in ("new", "dirty", "deleted")
            )
        except Exception:
            has_pending_writes = True  # 无法判定 → 保守处理，不动事务
        if has_pending_writes:
            return
        try:
            rollback()
        except Exception:
            logger.warning("结束配置读事务失败（忽略）", exc_info=True)

    def get_config(self, section: str) -> dict:
        """读取指定 section 的配置，未知 section 或字段缺失时回退默认值。"""
        defaults = DEFAULT_CONFIGS.get(section)
        if defaults is None:
            return {}
        cfg = dict(defaults)
        # 读路径：只查不建（_readonly_row），且读完必须结束隐式事务，
        # 否则连接停在 idle in transaction（见 _end_read_transaction）。
        try:
            row = self._readonly_row()
            if row is not None and row.configs and isinstance(row.configs, dict):
                raw = row.configs.get(section)
                if isinstance(raw, dict):
                    cfg.update({k: v for k, v in raw.items() if k in defaults})
        except Exception:
            logger.warning("读取全局控制配置失败，使用默认值 section=%s", section, exc_info=True)
            try:
                self.session.rollback()
            except Exception:
                pass
        finally:
            self._end_read_transaction()
        return cfg

    def get_all_configs(self) -> dict:
        """读取全部 section 配置，供 admin 页面展示。"""
        configs = {section: self.get_config(section) for section in SUPPORTED_SECTIONS}
        voice = configs.get("realtime_voice")
        if isinstance(voice, dict):
            voice = dict(voice)
            # 密钥只暴露「是否已配置」，绝不返回密文或明文
            voice["api_key_encrypted"] = "***" if voice.get("api_key_encrypted") else ""
            configs["realtime_voice"] = voice
        return configs

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def update_config(self, section: str, patch: dict) -> dict:
        """更新指定 section 的配置（字段白名单 + 类型/枚举校验）。"""
        defaults = DEFAULT_CONFIGS.get(section)
        if defaults is None:
            raise ValueError(f"不支持的配置分组: {section}")
        if not isinstance(patch, dict):
            raise ValueError(f"{section} 配置必须是对象")
        types = _SECTION_FIELD_TYPES.get(section, {})

        cfg = self.get_config(section)
        if section == "realtime_voice":
            # 明文 api_key 只进不出：写入时加密为 api_key_encrypted，读取侧只返回掩码。
            plain_key = patch.get("api_key")
            if isinstance(plain_key, str) and plain_key.strip():
                from internal.service.tool_credential_encryptor import encrypt_value

                cfg["api_key_encrypted"] = encrypt_value(plain_key.strip())
            if patch.get("clear_api_key") is True:
                cfg["api_key_encrypted"] = ""
        for key, value in patch.items():
            if key not in defaults:
                continue
            if section == "realtime_voice" and key == "api_key_encrypted" and value == "***":
                # admin 页面回传的掩码占位，不代表真实密钥变更
                continue
            expected = types.get(key)
            if expected is bool:
                if not isinstance(value, bool):
                    raise ValueError(f"{key} 必须是布尔值")
                cfg[key] = value
            elif expected is float:
                # 先排除 bool（bool 是 int 的子类），仅接受真正的数值
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"{key} 必须是数字")
                cfg[key] = float(value)
            elif expected is int:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"{key} 必须是整数")
                allow_zero = key in _ZERO_ALLOWED_FIELDS.get(section, set())
                if value < 0 or (value == 0 and not allow_zero):
                    # 保持既有旋钮的错误文案不变；仅新增的「0=关闭」字段提示可为 0。
                    suffix = "大于等于 0" if allow_zero else "大于 0"
                    raise ValueError(f"{key} 必须{suffix}")
                cfg[key] = value
            elif expected is str:
                if not isinstance(value, str):
                    raise ValueError(f"{key} 必须是字符串")
                cfg[key] = str(value).strip()

        if section == "site_filing":
            # 备案编号与链接会直接渲染成用户端页脚 <a href>：只允许安全字符与 http(s) 链接。
            # 编号里**不含序号**：ICP 的 `-5` 这类序号单独存 `icp_sequence`，
            # 否则同一条正则既要接受「2024039481」又要接受「-5」会放行非法值。
            for key in ("icp_number", "public_security_number"):
                number = str(cfg.get(key) or "")
                if number and not re.fullmatch(r"[0-9A-Za-z]{4,32}", number):
                    raise ValueError(f"{key} 格式不正确（4-32 位数字/字母）")
            sequence = str(cfg.get("icp_sequence") or "")
            if sequence and not re.fullmatch(r"-[0-9]{1,4}", sequence):
                raise ValueError("icp_sequence 格式不正确（形如 -5，短横线 + 1-4 位数字）")
            for key in ("icp_url", "public_security_url"):
                url = str(cfg.get(key) or "")
                if url and not re.match(r"^https?://", url, re.I):
                    raise ValueError(f"{key} 必须是 http(s) 链接")

        if section == "image_request_policy" and cfg["policy"] not in _POLICY_OPTIONS:
            raise ValueError(f"图像请求策略仅支持: {'/'.join(sorted(_POLICY_OPTIONS))}")

        if section == "runtime_limits" and not _is_valid_timezone(cfg["app_timezone"]):
            raise ValueError(f"调度时区无效: {cfg['app_timezone']}（需 IANA 名称，如 Asia/Shanghai）")
        if section == "runtime_limits" and int(cfg["agent_max_iterations"]) > int(
            cfg["agent_max_iterations_limit"]
        ):
            raise ValueError(
                "单轮最大执行步数不能超过管理员可调上限"
                f"（当前上限 {cfg['agent_max_iterations_limit']}）"
            )

        for key in _UNIT_INTERVAL_FIELDS.get(section, ()):
            if not 0.0 <= cfg[key] <= 1.0:
                raise ValueError(f"{key} 必须在 0 到 1 之间")

        if section == "tool_lifecycle" and int(cfg["idle_retire_days"]) <= int(
            cfg["idle_warn_days"]
        ):
            raise ValueError("下架天数必须大于告警天数，否则工具刚告警就被下架")

        if section == "realtime_voice":
            if cfg["provider"] not in ("pipeline", "doubao_s2s"):
                raise ValueError("语音链路仅支持 pipeline / doubao_s2s")
            if cfg["model_version"] not in ("1.2.1.1", "2.2.0.0"):
                raise ValueError("豆包实时语音模型版本仅支持 1.2.1.1(O2.0) / 2.2.0.0(SC2.0)")
            if cfg["enabled"] and cfg["provider"] == "doubao_s2s" and not cfg["api_key_encrypted"]:
                raise ValueError("启用豆包端到端实时语音前，请先填写语音控制台 API Key")

        row = self._row()
        all_configs = dict(row.configs or {})
        all_configs[section] = cfg
        row.configs = all_configs
        self.session.commit()
        # 运行时限额缓存立即失效，避免 admin 改完仍按旧值跑最多 30s
        if section == "runtime_limits":
            self._invalidate_runtime_limit_cache()
        if section == "context_compression":
            self._invalidate_context_compression_cache()
        if section == "tool_selector":
            self._invalidate_tool_selector_cache()
        if section == "turn_context":
            self._invalidate_turn_context_cache()
        if section == "routing_log":
            self._invalidate_routing_log_cache()
        if section == "model_routing":
            self._invalidate_model_routing_cache()
        if section == "recycle_bin":
            self._invalidate_recycle_bin_cache()
        if section == "context_budget":
            self._invalidate_context_budget_cache()
        if section == "home_routing":
            self._invalidate_home_routing_cache()
        if section == "tool_lifecycle":
            self._invalidate_tool_lifecycle_cache()
        if section == "tool_catalog":
            self._invalidate_tool_catalog_cache()
        if section == "agent_workspace":
            self._invalidate_agent_workspace_cache()
        if section == "realtime_voice":
            try:
                from internal.service.realtime_voice_service import RealtimeVoiceService

                RealtimeVoiceService.invalidate_config_cache()
            except Exception:  # noqa: BLE001 - 缓存失效失败不影响配置落库
                logger.warning("invalidate realtime voice cache failed", exc_info=True)
        logger.info("global control config updated section=%s keys=%s", section, list(cfg.keys()))
        return cfg

    # ------------------------------------------------------------------
    # 启动补齐
    # ------------------------------------------------------------------
    def ensure_default_config(self) -> None:
        """确保单行记录存在（幂等，供启动时调用）。"""
        row = self.session.query(GlobalControlConfig).filter(GlobalControlConfig.id == 1).one_or_none()
        if row is not None:
            return
        self.session.add(GlobalControlConfig(id=1, configs={}))
        self.session.commit()
        logger.info("global_control_config 默认行已补齐")
