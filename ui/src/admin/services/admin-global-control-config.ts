import { get, post, put } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type { SiteFilingConfig } from '@/shared/services/site-filing'

/** 模型运行时降级配置 */
export interface RuntimeFallbackConfig {
  enabled: boolean
  retry_attempts: number
}

/** 外部素材获取配置 */
export interface MediaFetchConfig {
  enabled: boolean
  /** 体积上限（字节） */
  max_bytes_fallback: number
}

/** 会话 Checkpoint 配置 */
export interface AgentCheckpointConfig {
  enabled: boolean
}

/** 审批挂起-复活配置（阶段 2b：宽限耗尽挂起本轮，确认后预授权续跑） */
export interface ApprovalSuspendResumeConfig {
  enabled: boolean
}

/** 技能目录同步配置 */
export interface SkillCatalogSyncConfig {
  enabled: boolean
}

/** 图像请求策略配置 */
export interface ImageRequestPolicyConfig {
  policy: 'strict' | 'auto_upgrade'
}

/** 视觉兜底模型配置 */
export interface VisionFallbackConfig {
  provider: string
  model: string
}

/** 模型 Key 池熔断配置 */
export interface ModelKeyPoolConfig {
  failure_threshold: number
  cooldown_seconds: number
}

/** 路由决策置信度门控配置（0.0 表示不门控） */
export interface RoutingConfidenceConfig {
  task_classification_min_confidence: number
  intent_recognition_min_confidence: number
}

/** 工具结果压缩配置（长 JSON/日志结构化压缩 + 超长文本头尾截断，防上下文被撑爆） */
export interface ContextCompressionConfig {
  enabled: boolean
  /** 触发压缩的最小字符数 */
  min_chars: number
  /** 触发压缩的最小 token 数（估算） */
  min_tokens: number
  /** JSON 数组压缩时的采样条数上限 */
  max_items: number
  /** 日志压缩时的模板行数上限 */
  max_log_lines: number
}

/** 会话上下文治理配置（分段压缩/旧工具结果/checkpoint/请求级保留） */
export interface ContextBudgetConfig {
  enabled: boolean
  compact_buffer_tokens: number
  microcompact_keep_recent_groups: number
  checkpoint_ttl_minutes: number
  /** 会话分段关闭：消息数 / token / 存活时长三条件任一命中 */
  segment_close_max_messages: number
  segment_close_max_tokens: number
  segment_close_max_age_hours: number
  /** 历史分段语义召回扫描条数 */
  segment_recall_scan: number
  /** 摘要最大字符数 */
  summary_max_chars: number
  /** 单会话自动轮换（交接） */
  rotation_enabled: boolean
  rotation_max_turns: number
  rotation_idle_hours: number
  agent_thought_prompt_days: number
  agent_thought_days: number
}

/** TurnContext 动态来源（待办工作项/日程/后台任务/主动动态/工作台） */
export interface TurnContextConfig {
  enabled: boolean
  work_items_enabled: boolean
  work_items_max_chars: number
  schedules_enabled: boolean
  schedules_max_chars: number
  background_tasks_enabled: boolean
  background_tasks_max_chars: number
  proactive_feed_enabled: boolean
  proactive_feed_max_chars: number
  workbench_enabled: boolean
  workbench_max_chars: number
  max_items: number
  window_hours: number
  relevance_min_overlap: number
  total_max_chars: number
}

/** 首页会话路由（位置聚合 / 指代续接） */
export interface HomeRoutingConfig {
  enabled: boolean
  confidence_threshold: number
  llm_timeout_ms: number
  max_candidates: number
}

/** 工具选择器配置（向量召回：走 LLM 前按语义相似度缩窄候选集） */
export interface ToolSelectorConfig {
  /** 是否启用向量召回通道（embedding 不可用时自动回退全量候选） */
  vector_recall_enabled: boolean
  /** 缩窄后的候选条数上限 */
  vector_top_k: number
}

/** 运行时限额与调度配置（Agent 事件监听 / 审批等待 / 纠偏 TTL / 僵尸判定 / 调度时区） */
export interface RuntimeLimitsConfig {
  /** Agent 事件监听超时（秒） */
  agent_listen_timeout_seconds: number
  /** 单轮 Agent 最大工具循环步数 */
  agent_max_iterations: number
  /** 管理员允许配置的单轮步数上限 */
  agent_max_iterations_limit: number
  /** 单轮 Agent 最长墙钟时间（秒），0 = 不设硬上限 */
  agent_hard_runtime_seconds: number
  /** 无进展提醒阈值（秒）：只提醒、不终止 */
  agent_stall_warning_seconds: number
  /** 进程重启后是否自动恢复无主子任务 */
  auto_resume_lost_subtasks: boolean
  /** 高风险工具审批等待窗口（秒），同时作为纠正消息 TTL */
  tool_confirmation_wait_seconds: number
  /** 按执行 request_id 暂存的纠正消息 TTL（秒） */
  midturn_redirect_ttl_seconds: number
  /** 定时任务僵尸 run 判定阈值（小时） */
  schedule_stale_run_hours: number
  /** 业务时区（IANA 名称，cron 表达式按该时区解释） */
  app_timezone: string
  /** 设备后台任务硬天花板（秒） */
  device_background_max_timeout_seconds?: number
  /** 设备后台任务软预算（秒，超过只提示不杀） */
  device_background_soft_budget_seconds?: number
  /** 设备磁盘整理上限（秒） */
  device_defrag_max_timeout_seconds?: number
  /** 设备应用/目录搬移上限（秒） */
  device_mover_timeout_seconds?: number
}

/** 模型路由与工具披露预算（对应后端 `model_routing` section） */
export interface ModelRoutingConfig {
  /** 主模型未绑定「公共 AI 配置」时的兜底档位码 */
  assistant_fallback_tier: string
  tool_awareness_enabled: boolean
  tool_awareness_max_tools: number
  tool_awareness_expand_factor: number
  tool_awareness_hard_ceiling: number
  tool_awareness_desc_chars: number
}

/** 回收站容量管理（账号级上限 + 最旧优先自动清理） */
export interface RecycleBinConfig {
  /** 关闭后只记录占用，不自动删除 */
  auto_purge_enabled: boolean
  /** 上限占总配额百分比 */
  account_cap_percent: number
  /** 单账号上限封顶（字节） */
  account_cap_max_bytes: number
  /** 单账号上限下限（字节） */
  account_cap_min_bytes: number
}

/** 工具生命周期淘汰阈值（sweep 每日读取；关闭后只告警不下架） */
export interface ToolLifecycleConfig {
  enabled: boolean
  catalog_stale_days: number
  max_probe_failures: number
  idle_warn_days: number
  idle_retire_days: number
  min_success_sample: number
  min_success_rate: number
  usage_warmup_days: number
  sweep_dry_run: boolean
}

/** 外部工具目录源开关 */
export interface ToolCatalogConfig {
  modelscope_enabled: boolean
  mcp_registry_enabled: boolean
  smithery_enabled: boolean
  sync_page_limit: number
}

/** 实时语音链路（pipeline=串联管线；doubao_s2s=豆包端到端实时语音） */
export interface RealtimeVoiceConfig {
  enabled: boolean
  provider: 'pipeline' | 'doubao_s2s'
  /** 语音控制台 API Key 存储位：admin 只看到「***」（已配置）或空字符串 */
  api_key_encrypted: string
  resource_id: string
  speaker: string
  model_version: '1.2.1.1' | '2.2.0.0'
  bot_name: string
  system_role: string
  speaking_style: string
  strict_audit: boolean
}

export interface GlobalControlConfigs {
  runtime_fallback: RuntimeFallbackConfig
  media_fetch: MediaFetchConfig
  agent_checkpoint: AgentCheckpointConfig
  approval_suspend_resume: ApprovalSuspendResumeConfig
  skill_catalog_sync: SkillCatalogSyncConfig
  image_request_policy: ImageRequestPolicyConfig
  vision_fallback: VisionFallbackConfig
  model_key_pool: ModelKeyPoolConfig
  routing_confidence: RoutingConfidenceConfig
  context_compression: ContextCompressionConfig
  context_budget: ContextBudgetConfig
  turn_context: TurnContextConfig
  home_routing: HomeRoutingConfig
  tool_selector: ToolSelectorConfig
  runtime_limits: RuntimeLimitsConfig
  model_routing: ModelRoutingConfig
  recycle_bin: RecycleBinConfig
  tool_lifecycle: ToolLifecycleConfig
  tool_catalog: ToolCatalogConfig
  realtime_voice: RealtimeVoiceConfig
  site_filing: SiteFilingConfig
}

export const getGlobalControlConfigs = async (): Promise<GlobalControlConfigs> => {
  const response = await get<BaseResponse<{ configs: GlobalControlConfigs }>>('/admin/global-control-config')
  return response.data.configs
}

export const saveGlobalControlSection = async <T extends Record<string, unknown>>(
  section: string,
  configs: T,
): Promise<T> => {
  const response = await put<BaseResponse<{ section: string; configs: T }>>('/admin/global-control-config', {
    body: { section, configs },
  })
  return response.data.configs
}

/** 实时语音试听：按当前配置（或指定音色）合成一句，返回 WAV base64。 */
export interface RealtimeVoicePreview {
  speaker: string
  format: string
  sample_rate: number
  audio: string
}

export const previewRealtimeVoice = async (payload: {
  text?: string
  speaker?: string
}): Promise<RealtimeVoicePreview> => {
  const response = await post<BaseResponse<RealtimeVoicePreview>>(
    '/admin/global-control-config/voice-preview',
    { body: payload },
  )
  return response.data
}
