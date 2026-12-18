<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import AdminGroupedShell from '@/admin/components/AdminGroupedShell.vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { getErrorMessage } from '@/shared/utils/error'
import { getAdminProactiveStats, type AdminProactiveStats } from '@/admin/services/admin-proactive-stats'
import {
  getGlobalControlConfigs,
  previewRealtimeVoice,
  saveGlobalControlSection,
} from '@/admin/services/admin-global-control-config'
import {
  checkDesktopUpdate,
  getDesktopClientConfig,
  saveDesktopClientConfig,
  type DesktopUpdateCheckResult,
} from '@/admin/services/admin-desktop-client-config'

const { t } = useI18n()

const form = reactive({
  runtime_fallback: {
    enabled: true,
    retry_attempts: 5,
  },
  media_fetch: {
    enabled: false,
    // 以 MB 输入，保存时换算为字节
    max_bytes_fallback_mb: 512,
  },
  agent_checkpoint: {
    enabled: false,
  },
  approval_suspend_resume: {
    enabled: false,
  },
  skill_catalog_sync: {
    enabled: false,
  },
  image_request_policy: {
    policy: 'strict' as 'strict' | 'auto_upgrade',
  },
  vision_fallback: {
    provider: '',
    model: '',
  },
  // 站点备案（用户端页脚）：默认值与后端 DEFAULT_CONFIGS 一致，admin 保存后以后端为准
  site_filing: {
    icp_label: '赣ICP备',
    icp_number: '2024039481',
    icp_sequence: '-5',
    icp_url: 'https://beian.miit.gov.cn',
    public_security_label: '赣公网安备',
    public_security_number: '36050202000674',
    public_security_url:
      'http://www.beian.gov.cn/portal/registerSystemInfo?recordcode=36050202000674',
  },
  model_key_pool: {
    failure_threshold: 3,
    cooldown_seconds: 300,
  },
  routing_confidence: {
    // 0 表示不门控（保持既有路由行为）
    task_classification_min_confidence: 0,
    intent_recognition_min_confidence: 0,
  },
  context_compression: {
    enabled: true,
    min_chars: 1000,
    min_tokens: 250,
    max_items: 15,
    max_log_lines: 60,
  },
  context_budget: {
    enabled: true,
    compact_buffer_tokens: 13000,
    microcompact_keep_recent_groups: 5,
    checkpoint_ttl_minutes: 4320,
    segment_close_max_messages: 60,
    segment_close_max_tokens: 8000,
    segment_close_max_age_hours: 24,
    segment_recall_scan: 40,
    summary_max_chars: 1600,
    rotation_enabled: true,
    rotation_max_turns: 300,
    rotation_idle_hours: 0,
    agent_thought_prompt_days: 7,
    agent_thought_days: 90,
  },
  turn_context: {
    enabled: true,
    work_items_enabled: true,
    work_items_max_chars: 320,
    schedules_enabled: true,
    schedules_max_chars: 240,
    background_tasks_enabled: true,
    background_tasks_max_chars: 320,
    proactive_feed_enabled: true,
    proactive_feed_max_chars: 300,
    workbench_enabled: true,
    workbench_max_chars: 240,
    max_items: 3,
    window_hours: 24,
    relevance_min_overlap: 1,
    total_max_chars: 1200,
  },
  home_routing: {
    enabled: true,
    confidence_threshold: 0.85,
    llm_timeout_ms: 2500,
    max_candidates: 3,
  },
  tool_selector: {
    vector_recall_enabled: true,
    vector_top_k: 80,
  },
  model_routing: {
    // 主模型未在「公共 AI 配置」绑定时走哪个档位（替代代码里写死的 "3"）
    assistant_fallback_tier: '3',
    // 工具清单披露预算：太小会导致模型反复「申请—试探」，反而多烧几轮 token
    tool_awareness_enabled: true,
    // 软预算：清单超出初始目标会自动扩展（×倍数，封顶于安全上限）
    tool_awareness_max_tools: 120,
    tool_awareness_expand_factor: 3,
    tool_awareness_hard_ceiling: 400,
    tool_awareness_desc_chars: 60,
  },
  runtime_limits: {
    agent_listen_timeout_seconds: 86400,
    agent_max_iterations: 60,
    agent_max_iterations_limit: 500,
    // 0 = 不设绝对硬上限（默认，对齐 ZCode：长任务可合法跑很久）
    agent_hard_runtime_seconds: 0,
    // 无进展提醒阈值：只提醒、不终止
    agent_stall_warning_seconds: 900,
    // 进程重启后自动从子会话恢复无主子任务（默认关闭，避免重复副作用）
    auto_resume_lost_subtasks: false,
    tool_confirmation_wait_seconds: 1200,
    midturn_redirect_ttl_seconds: 600,
    schedule_stale_run_hours: 8,
    app_timezone: 'Asia/Shanghai',
    // 设备侧长任务时限（秒）：服务端读取后随工具请求下发，worker 侧 env 仅兜底
    device_background_max_timeout_seconds: 14400,
    device_background_soft_budget_seconds: 1800,
    device_defrag_max_timeout_seconds: 14400,
    device_mover_timeout_seconds: 7200,
  },
  recycle_bin: {
    auto_purge_enabled: true,
    account_cap_percent: 20,
    // 以 GB 输入，保存时换算为字节
    account_cap_max_gb: 20,
    account_cap_min_gb: 1,
  },
  tool_lifecycle: {
    enabled: true,
    catalog_stale_days: 30,
    max_probe_failures: 3,
    idle_warn_days: 30,
    idle_retire_days: 90,
    min_success_sample: 20,
    min_success_rate: 0.6,
    usage_warmup_days: 14,
    sweep_dry_run: false,
  },
  tool_catalog: {
    modelscope_enabled: true,
    mcp_registry_enabled: false,
    smithery_enabled: false,
    sync_page_limit: 10,
  },
  agent_workspace: {
    // 没部署工作机时保持关闭：开启后每次工具调用都会真的去连工作机
    enabled: false,
    // 用户已确认：配额只给会员
    members_only: true,
    vcpu: 1,
    mem_mb: 1024,
    disk_gb: 10,
    idle_stop_minutes: 30,
    dormant_destroy_days: 30,
    // P2：浏览器优先跑在工作区容器内（shell 与浏览器共享 /work，可文件互通）
    browser_in_workspace: true,
  },
  realtime_voice: {
    enabled: false,
    provider: 'pipeline' as 'pipeline' | 'doubao_s2s',
    speaker: 'saturn_zh_female_keainvsheng_tob',
    model_version: '2.2.0.0' as '1.2.1.1' | '2.2.0.0',
    bot_name: '小钰',
    system_role: '',
    speaking_style: '',
    strict_audit: true,
    // 只表示「后端已有密钥」，明文永远不回传
    api_key_configured: false,
  },
})

const apiOrigin = ref('')
const updateFeedUrl = ref('')
const updateEnabled = ref(false)
const downloadEnabled = ref(true)
const desktopDownloadUrl = ref('')
const desktopVersion = ref('')
const androidDownloadUrl = ref('')
const androidVersion = ref('')
// App 更新渠道（与桌面推送独立）与多端图标
const appUpdateEnabled = ref(false)
const appUpdateFeedUrl = ref('')
const appIconUrl = ref('')
const desktopIconUrl = ref('')
const releaseNotes = ref('')
const checkingUpdate = ref(false)
const updateCheckResult = ref<DesktopUpdateCheckResult | null>(null)

const loading = ref(false)
const saving = ref(false)
// 实时语音：API Key 只进不出（已配置时输入框留空，输入新值才覆盖）
const voiceApiKey = ref('')
const voiceApiKeyClear = ref(false)
const savingVoice = ref(false)
const voicePreviewLoading = ref(false)
let voicePreviewAudio: HTMLAudioElement | null = null

const loadConfig = async () => {
  loading.value = true
  try {
    const [configs, desktop] = await Promise.all([
      getGlobalControlConfigs(),
      getDesktopClientConfig(),
    ])
    form.runtime_fallback.enabled = configs.runtime_fallback?.enabled ?? true
    form.runtime_fallback.retry_attempts = configs.runtime_fallback?.retry_attempts ?? 5
    form.media_fetch.enabled = configs.media_fetch?.enabled ?? false
    form.media_fetch.max_bytes_fallback_mb =
      Math.round((configs.media_fetch?.max_bytes_fallback ?? 536870912) / 1048576)
    form.agent_checkpoint.enabled = configs.agent_checkpoint?.enabled ?? false
    form.approval_suspend_resume.enabled = configs.approval_suspend_resume?.enabled ?? false
    form.skill_catalog_sync.enabled = configs.skill_catalog_sync?.enabled ?? false
    form.image_request_policy.policy =
      configs.image_request_policy?.policy === 'auto_upgrade' ? 'auto_upgrade' : 'strict'
    form.vision_fallback.provider = configs.vision_fallback?.provider || ''
    form.vision_fallback.model = configs.vision_fallback?.model || ''
    if (configs.site_filing) {
      form.site_filing.icp_label = configs.site_filing.icp_label || ''
      form.site_filing.icp_number = configs.site_filing.icp_number || ''
      form.site_filing.icp_sequence = configs.site_filing.icp_sequence || ''
      form.site_filing.icp_url = configs.site_filing.icp_url || ''
      form.site_filing.public_security_label =
        configs.site_filing.public_security_label || ''
      form.site_filing.public_security_number =
        configs.site_filing.public_security_number || ''
      form.site_filing.public_security_url =
        configs.site_filing.public_security_url || ''
    }
    form.model_key_pool.failure_threshold = configs.model_key_pool?.failure_threshold ?? 3
    form.model_key_pool.cooldown_seconds = configs.model_key_pool?.cooldown_seconds ?? 300
    form.routing_confidence.task_classification_min_confidence =
      configs.routing_confidence?.task_classification_min_confidence ?? 0
    form.routing_confidence.intent_recognition_min_confidence =
      configs.routing_confidence?.intent_recognition_min_confidence ?? 0
    form.context_compression.enabled = configs.context_compression?.enabled ?? true
    form.context_compression.min_chars = configs.context_compression?.min_chars ?? 1000
    form.context_compression.min_tokens = configs.context_compression?.min_tokens ?? 250
    form.context_compression.max_items = configs.context_compression?.max_items ?? 15
    form.context_compression.max_log_lines = configs.context_compression?.max_log_lines ?? 60
    form.context_budget.enabled = configs.context_budget?.enabled ?? true
    form.context_budget.compact_buffer_tokens =
      configs.context_budget?.compact_buffer_tokens ?? 13000
    form.context_budget.microcompact_keep_recent_groups =
      configs.context_budget?.microcompact_keep_recent_groups ?? 5
    form.context_budget.checkpoint_ttl_minutes =
      configs.context_budget?.checkpoint_ttl_minutes ?? 4320
    form.context_budget.segment_close_max_messages =
      configs.context_budget?.segment_close_max_messages ?? 60
    form.context_budget.segment_close_max_tokens =
      configs.context_budget?.segment_close_max_tokens ?? 8000
    form.context_budget.segment_close_max_age_hours =
      configs.context_budget?.segment_close_max_age_hours ?? 24
    form.context_budget.segment_recall_scan =
      configs.context_budget?.segment_recall_scan ?? 40
    form.context_budget.summary_max_chars =
      configs.context_budget?.summary_max_chars ?? 1600
    form.context_budget.rotation_enabled =
      configs.context_budget?.rotation_enabled ?? true
    form.context_budget.rotation_max_turns =
      configs.context_budget?.rotation_max_turns ?? 300
    form.context_budget.rotation_idle_hours =
      configs.context_budget?.rotation_idle_hours ?? 0
    form.context_budget.agent_thought_prompt_days =
      configs.context_budget?.agent_thought_prompt_days ?? 7
    form.context_budget.agent_thought_days =
      configs.context_budget?.agent_thought_days ?? 90
    form.home_routing.enabled = configs.home_routing?.enabled ?? true
    form.home_routing.confidence_threshold =
      configs.home_routing?.confidence_threshold ?? 0.85
    form.home_routing.llm_timeout_ms = configs.home_routing?.llm_timeout_ms ?? 2500
    form.home_routing.max_candidates = configs.home_routing?.max_candidates ?? 3
    form.tool_selector.vector_recall_enabled =
      configs.tool_selector?.vector_recall_enabled ?? true
    form.tool_selector.vector_top_k = configs.tool_selector?.vector_top_k ?? 80
    form.model_routing.assistant_fallback_tier =
      configs.model_routing?.assistant_fallback_tier || '3'
    form.model_routing.tool_awareness_enabled =
      configs.model_routing?.tool_awareness_enabled ?? true
    form.model_routing.tool_awareness_max_tools =
      configs.model_routing?.tool_awareness_max_tools ?? 120
    form.model_routing.tool_awareness_expand_factor =
      configs.model_routing?.tool_awareness_expand_factor ?? 3
    form.model_routing.tool_awareness_hard_ceiling =
      configs.model_routing?.tool_awareness_hard_ceiling ?? 400
    form.model_routing.tool_awareness_desc_chars =
      configs.model_routing?.tool_awareness_desc_chars ?? 60
    form.runtime_limits.agent_listen_timeout_seconds =
      configs.runtime_limits?.agent_listen_timeout_seconds ?? 86400
    form.runtime_limits.agent_max_iterations =
      configs.runtime_limits?.agent_max_iterations ?? 60
    form.runtime_limits.agent_max_iterations_limit =
      configs.runtime_limits?.agent_max_iterations_limit ?? 500
    form.runtime_limits.agent_hard_runtime_seconds =
      configs.runtime_limits?.agent_hard_runtime_seconds ?? 0
    form.runtime_limits.agent_stall_warning_seconds =
      configs.runtime_limits?.agent_stall_warning_seconds ?? 900
    form.runtime_limits.auto_resume_lost_subtasks =
      configs.runtime_limits?.auto_resume_lost_subtasks ?? false
    form.runtime_limits.tool_confirmation_wait_seconds =
      configs.runtime_limits?.tool_confirmation_wait_seconds ?? 1200
    form.runtime_limits.midturn_redirect_ttl_seconds =
      configs.runtime_limits?.midturn_redirect_ttl_seconds ?? 600
    form.runtime_limits.schedule_stale_run_hours =
      configs.runtime_limits?.schedule_stale_run_hours ?? 8
    form.runtime_limits.app_timezone = configs.runtime_limits?.app_timezone || 'Asia/Shanghai'
    form.runtime_limits.device_background_max_timeout_seconds =
      configs.runtime_limits?.device_background_max_timeout_seconds ?? 14400
    form.runtime_limits.device_background_soft_budget_seconds =
      configs.runtime_limits?.device_background_soft_budget_seconds ?? 1800
    form.runtime_limits.device_defrag_max_timeout_seconds =
      configs.runtime_limits?.device_defrag_max_timeout_seconds ?? 14400
    form.runtime_limits.device_mover_timeout_seconds =
      configs.runtime_limits?.device_mover_timeout_seconds ?? 7200
    form.recycle_bin.auto_purge_enabled =
      configs.recycle_bin?.auto_purge_enabled ?? true
    form.recycle_bin.account_cap_percent = configs.recycle_bin?.account_cap_percent ?? 20
    form.recycle_bin.account_cap_max_gb = Math.round(
      (configs.recycle_bin?.account_cap_max_bytes ?? 20 * 1073741824) / 1073741824,
    )
    form.recycle_bin.account_cap_min_gb = Math.round(
      (configs.recycle_bin?.account_cap_min_bytes ?? 1073741824) / 1073741824,
    )
    Object.assign(form.tool_lifecycle, configs.tool_lifecycle || {})
    Object.assign(form.tool_catalog, configs.tool_catalog || {})
    Object.assign(form.agent_workspace, configs.agent_workspace || {})
    Object.assign(form.turn_context, configs.turn_context || {})
    const voice = configs.realtime_voice
    if (voice) {
      form.realtime_voice.enabled = Boolean(voice.enabled)
      form.realtime_voice.provider = voice.provider === 'doubao_s2s' ? 'doubao_s2s' : 'pipeline'
      form.realtime_voice.speaker = voice.speaker || 'saturn_zh_female_keainvsheng_tob'
      form.realtime_voice.model_version = voice.model_version === '1.2.1.1' ? '1.2.1.1' : '2.2.0.0'
      form.realtime_voice.bot_name = voice.bot_name || '小钰'
      form.realtime_voice.system_role = voice.system_role || ''
      form.realtime_voice.speaking_style = voice.speaking_style || ''
      form.realtime_voice.strict_audit = voice.strict_audit ?? true
      form.realtime_voice.api_key_configured = Boolean(voice.api_key_encrypted)
    }
    voiceApiKey.value = ''
    voiceApiKeyClear.value = false
    apiOrigin.value = desktop.api_origin || ''
    updateFeedUrl.value = desktop.update_feed_url || ''
    updateEnabled.value = Boolean(desktop.update_enabled)
    downloadEnabled.value = desktop.download_enabled !== false
    desktopDownloadUrl.value = desktop.desktop_download_url || ''
    desktopVersion.value = desktop.desktop_version || ''
    androidDownloadUrl.value = desktop.android_download_url || ''
    appUpdateEnabled.value = Boolean(desktop.app_update_enabled)
    appUpdateFeedUrl.value = desktop.app_update_feed_url || ''
    appIconUrl.value = desktop.app_icon_url || ''
    desktopIconUrl.value = desktop.desktop_icon_url || ''
    releaseNotes.value = desktop.release_notes || ''
    androidVersion.value = desktop.android_version || ''
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.globalControlConfig.loadFailed')))
  } finally {
    loading.value = false
  }
}

const handleSave = async () => {
  if (!Number.isFinite(form.runtime_fallback.retry_attempts) || form.runtime_fallback.retry_attempts <= 0) {
    Message.error(t('admin.globalControlConfig.fields.retryAttemptsInvalid'))
    return
  }
  if (
    !Number.isFinite(form.model_key_pool.failure_threshold) ||
    form.model_key_pool.failure_threshold <= 0
  ) {
    Message.error(t('admin.globalControlConfig.fields.failureThresholdInvalid'))
    return
  }
  if (
    !Number.isFinite(form.media_fetch.max_bytes_fallback_mb) ||
    form.media_fetch.max_bytes_fallback_mb <= 0
  ) {
    Message.error(t('admin.globalControlConfig.fields.maxBytesMbInvalid'))
    return
  }
  if (
    !Number.isFinite(form.routing_confidence.task_classification_min_confidence) ||
    !Number.isFinite(form.routing_confidence.intent_recognition_min_confidence) ||
    form.routing_confidence.task_classification_min_confidence < 0 ||
    form.routing_confidence.task_classification_min_confidence > 1 ||
    form.routing_confidence.intent_recognition_min_confidence < 0 ||
    form.routing_confidence.intent_recognition_min_confidence > 1
  ) {
    Message.error(t('admin.globalControlConfig.fields.routingConfidenceInvalid'))
    return
  }
  const runtimeLimitKeys = [
    'agent_listen_timeout_seconds',
    'agent_max_iterations',
    'agent_max_iterations_limit',
    'agent_stall_warning_seconds',
    'tool_confirmation_wait_seconds',
    'midturn_redirect_ttl_seconds',
    'schedule_stale_run_hours',
    // 设备侧长任务时限（秒）：必须为正整数
    'device_background_max_timeout_seconds',
    'device_background_soft_budget_seconds',
    'device_defrag_max_timeout_seconds',
    'device_mover_timeout_seconds',
  ] as const
  if (runtimeLimitKeys.some((key) => !Number.isFinite(form.runtime_limits[key]) || form.runtime_limits[key] <= 0)) {
    Message.error(t('admin.globalControlConfig.fields.runtimeLimitInvalid'))
    return
  }
  // 绝对硬上限允许 0（= 不设上限，默认），只拒绝负数/非数字。
  if (
    !Number.isFinite(form.runtime_limits.agent_hard_runtime_seconds)
    || form.runtime_limits.agent_hard_runtime_seconds < 0
  ) {
    Message.error(t('admin.globalControlConfig.fields.runtimeLimitInvalid'))
    return
  }
  if (
    form.runtime_limits.agent_max_iterations >
    form.runtime_limits.agent_max_iterations_limit
  ) {
    Message.error(t('admin.globalControlConfig.fields.agentMaxIterationsInvalid'))
    return
  }
  if (!form.runtime_limits.app_timezone.trim().includes('/')) {
    Message.error(t('admin.globalControlConfig.fields.appTimezoneInvalid'))
    return
  }
  const compressionNumbers = [
    form.context_compression.min_chars,
    form.context_compression.min_tokens,
    form.context_compression.max_items,
    form.context_compression.max_log_lines,
  ]
  if (compressionNumbers.some((value) => !Number.isFinite(value) || value <= 0)) {
    Message.error(t('admin.globalControlConfig.fields.contextCompressionInvalid'))
    return
  }
  if (
    !Number.isFinite(form.tool_selector.vector_top_k) ||
    form.tool_selector.vector_top_k <= 0
  ) {
    Message.error(t('admin.globalControlConfig.fields.vectorTopKInvalid'))
    return
  }
  const budgetNumbers = [
    form.context_budget.compact_buffer_tokens,
    form.context_budget.microcompact_keep_recent_groups,
    form.context_budget.checkpoint_ttl_minutes,
    form.context_budget.segment_recall_scan,
    form.context_budget.summary_max_chars,
    form.context_budget.agent_thought_prompt_days,
    form.context_budget.agent_thought_days,
  ]
  if (budgetNumbers.some((value) => !Number.isFinite(value) || value <= 0)) {
    Message.error(t('admin.globalControlConfig.fields.contextBudgetInvalid'))
    return
  }
  const budgetZeroAllowed = [
    form.context_budget.segment_close_max_messages,
    form.context_budget.segment_close_max_tokens,
    form.context_budget.segment_close_max_age_hours,
    form.context_budget.rotation_max_turns,
    form.context_budget.rotation_idle_hours,
  ]
  if (budgetZeroAllowed.some((value) => !Number.isFinite(value) || value < 0)) {
    Message.error(t('admin.globalControlConfig.fields.contextBudgetZeroInvalid'))
    return
  }
  if (
    !Number.isFinite(form.home_routing.confidence_threshold) ||
    form.home_routing.confidence_threshold <= 0 ||
    form.home_routing.confidence_threshold > 1
  ) {
    Message.error(t('admin.globalControlConfig.fields.routeThresholdInvalid'))
    return
  }
  if (
    !Number.isFinite(form.home_routing.llm_timeout_ms) ||
    form.home_routing.llm_timeout_ms <= 0 ||
    !Number.isFinite(form.home_routing.max_candidates) ||
    form.home_routing.max_candidates <= 0
  ) {
    Message.error(t('admin.globalControlConfig.fields.homeRoutingInvalid'))
    return
  }
  if (
    !Number.isFinite(form.recycle_bin.account_cap_percent) ||    form.recycle_bin.account_cap_percent <= 0 ||
    !Number.isFinite(form.recycle_bin.account_cap_max_gb) ||
    form.recycle_bin.account_cap_max_gb <= 0 ||
    !Number.isFinite(form.recycle_bin.account_cap_min_gb) ||
    form.recycle_bin.account_cap_min_gb <= 0
  ) {
    Message.error(t('admin.globalControlConfig.fields.recycleBinInvalid'))
    return
  }
  if (form.recycle_bin.account_cap_max_gb < form.recycle_bin.account_cap_min_gb) {
    Message.error(t('admin.globalControlConfig.fields.recycleBinRangeInvalid'))
    return
  }
  const turnContextValues = [
    form.turn_context.work_items_max_chars,
    form.turn_context.schedules_max_chars,
    form.turn_context.background_tasks_max_chars,
    form.turn_context.proactive_feed_max_chars,
    form.turn_context.workbench_max_chars,
    form.turn_context.max_items,
    form.turn_context.window_hours,
    form.turn_context.relevance_min_overlap,
    form.turn_context.total_max_chars,
  ]
  if (turnContextValues.some((value) => !Number.isFinite(value) || value < 1)) {
    Message.error(t('admin.globalControlConfig.fields.turnContextInvalid'))
    return
  }
  saving.value = true
  try {
    await Promise.all([
      saveGlobalControlSection('runtime_fallback', {
        enabled: form.runtime_fallback.enabled,
        retry_attempts: Math.round(form.runtime_fallback.retry_attempts),
      }),
      saveGlobalControlSection('media_fetch', {
        enabled: form.media_fetch.enabled,
        max_bytes_fallback: Math.round(form.media_fetch.max_bytes_fallback_mb * 1048576),
      }),
      saveGlobalControlSection('agent_checkpoint', {
        enabled: form.agent_checkpoint.enabled,
      }),
      saveGlobalControlSection('approval_suspend_resume', {
        enabled: form.approval_suspend_resume.enabled,
      }),
      saveGlobalControlSection('skill_catalog_sync', {
        enabled: form.skill_catalog_sync.enabled,
      }),
      saveGlobalControlSection('image_request_policy', {
        policy: form.image_request_policy.policy,
      }),
      saveGlobalControlSection('vision_fallback', {
        provider: form.vision_fallback.provider.trim(),
        model: form.vision_fallback.model.trim(),
      }),
      saveGlobalControlSection('model_key_pool', {
        failure_threshold: Math.round(form.model_key_pool.failure_threshold),
        cooldown_seconds: Math.round(form.model_key_pool.cooldown_seconds),
      }),
      saveGlobalControlSection('routing_confidence', {
        task_classification_min_confidence:
          form.routing_confidence.task_classification_min_confidence,
        intent_recognition_min_confidence:
          form.routing_confidence.intent_recognition_min_confidence,
      }),
      saveGlobalControlSection('context_compression', {
        enabled: form.context_compression.enabled,
        min_chars: Math.round(form.context_compression.min_chars),
        min_tokens: Math.round(form.context_compression.min_tokens),
        max_items: Math.round(form.context_compression.max_items),
        max_log_lines: Math.round(form.context_compression.max_log_lines),
      }),
      saveGlobalControlSection('context_budget', {
        enabled: form.context_budget.enabled,
        compact_buffer_tokens: Math.round(form.context_budget.compact_buffer_tokens),
        microcompact_keep_recent_groups: Math.round(
          form.context_budget.microcompact_keep_recent_groups,
        ),
        checkpoint_ttl_minutes: Math.round(form.context_budget.checkpoint_ttl_minutes),
        segment_close_max_messages: Math.round(
          form.context_budget.segment_close_max_messages,
        ),
        segment_close_max_tokens: Math.round(
          form.context_budget.segment_close_max_tokens,
        ),
        segment_close_max_age_hours: Math.round(
          form.context_budget.segment_close_max_age_hours,
        ),
        segment_recall_scan: Math.round(form.context_budget.segment_recall_scan),
        summary_max_chars: Math.round(form.context_budget.summary_max_chars),
        rotation_enabled: form.context_budget.rotation_enabled,
        rotation_max_turns: Math.round(form.context_budget.rotation_max_turns),
        rotation_idle_hours: Math.round(form.context_budget.rotation_idle_hours),
        agent_thought_prompt_days: Math.round(
          form.context_budget.agent_thought_prompt_days,
        ),
        agent_thought_days: Math.round(form.context_budget.agent_thought_days),
      }),
      saveGlobalControlSection('turn_context', {
        enabled: form.turn_context.enabled,
        work_items_enabled: form.turn_context.work_items_enabled,
        work_items_max_chars: Math.round(form.turn_context.work_items_max_chars),
        schedules_enabled: form.turn_context.schedules_enabled,
        schedules_max_chars: Math.round(form.turn_context.schedules_max_chars),
        background_tasks_enabled: form.turn_context.background_tasks_enabled,
        background_tasks_max_chars: Math.round(form.turn_context.background_tasks_max_chars),
        proactive_feed_enabled: form.turn_context.proactive_feed_enabled,
        proactive_feed_max_chars: Math.round(form.turn_context.proactive_feed_max_chars),
        workbench_enabled: form.turn_context.workbench_enabled,
        workbench_max_chars: Math.round(form.turn_context.workbench_max_chars),
        max_items: Math.round(form.turn_context.max_items),
        window_hours: Math.round(form.turn_context.window_hours),
        relevance_min_overlap: Math.round(form.turn_context.relevance_min_overlap),
        total_max_chars: Math.round(form.turn_context.total_max_chars),
      }),
      saveGlobalControlSection('home_routing', {
        enabled: form.home_routing.enabled,
        confidence_threshold: form.home_routing.confidence_threshold,
        llm_timeout_ms: Math.round(form.home_routing.llm_timeout_ms),
        max_candidates: Math.round(form.home_routing.max_candidates),
      }),
      saveGlobalControlSection('tool_selector', {
        vector_recall_enabled: form.tool_selector.vector_recall_enabled,
        vector_top_k: Math.round(form.tool_selector.vector_top_k),
      }),
      saveGlobalControlSection('model_routing', {
        assistant_fallback_tier: form.model_routing.assistant_fallback_tier.trim(),
        tool_awareness_enabled: form.model_routing.tool_awareness_enabled,
        tool_awareness_max_tools: Math.round(form.model_routing.tool_awareness_max_tools),
        tool_awareness_expand_factor: Math.round(form.model_routing.tool_awareness_expand_factor),
        tool_awareness_hard_ceiling: Math.round(form.model_routing.tool_awareness_hard_ceiling),
        tool_awareness_desc_chars: Math.round(form.model_routing.tool_awareness_desc_chars),
      }),
      saveGlobalControlSection('runtime_limits', {
        agent_listen_timeout_seconds: Math.round(form.runtime_limits.agent_listen_timeout_seconds),
        agent_max_iterations: Math.round(form.runtime_limits.agent_max_iterations),
        agent_max_iterations_limit: Math.round(
          form.runtime_limits.agent_max_iterations_limit,
        ),
        agent_hard_runtime_seconds: Math.round(
          form.runtime_limits.agent_hard_runtime_seconds,
        ),
        agent_stall_warning_seconds: Math.round(
          form.runtime_limits.agent_stall_warning_seconds,
        ),
        auto_resume_lost_subtasks: Boolean(
          form.runtime_limits.auto_resume_lost_subtasks,
        ),
        tool_confirmation_wait_seconds: Math.round(
          form.runtime_limits.tool_confirmation_wait_seconds,
        ),
        midturn_redirect_ttl_seconds: Math.round(form.runtime_limits.midturn_redirect_ttl_seconds),
        schedule_stale_run_hours: Math.round(form.runtime_limits.schedule_stale_run_hours),
        app_timezone: form.runtime_limits.app_timezone.trim(),
        device_background_max_timeout_seconds: Math.round(
          form.runtime_limits.device_background_max_timeout_seconds,
        ),
        device_background_soft_budget_seconds: Math.round(
          form.runtime_limits.device_background_soft_budget_seconds,
        ),
        device_defrag_max_timeout_seconds: Math.round(
          form.runtime_limits.device_defrag_max_timeout_seconds,
        ),
        device_mover_timeout_seconds: Math.round(
          form.runtime_limits.device_mover_timeout_seconds,
        ),
      }),
      saveGlobalControlSection('recycle_bin', {
        auto_purge_enabled: form.recycle_bin.auto_purge_enabled,
        account_cap_percent: Math.round(form.recycle_bin.account_cap_percent),
        account_cap_max_bytes: Math.round(
          form.recycle_bin.account_cap_max_gb * 1073741824,
        ),
        account_cap_min_bytes: Math.round(
          form.recycle_bin.account_cap_min_gb * 1073741824,
        ),
      }),
      saveGlobalControlSection('tool_lifecycle', {
        ...form.tool_lifecycle,
        catalog_stale_days: Math.round(form.tool_lifecycle.catalog_stale_days),
        max_probe_failures: Math.round(form.tool_lifecycle.max_probe_failures),
        idle_warn_days: Math.round(form.tool_lifecycle.idle_warn_days),
        idle_retire_days: Math.round(form.tool_lifecycle.idle_retire_days),
        min_success_sample: Math.round(form.tool_lifecycle.min_success_sample),
        usage_warmup_days: Math.round(form.tool_lifecycle.usage_warmup_days),
      }),
      saveGlobalControlSection('tool_catalog', {
        ...form.tool_catalog,
        sync_page_limit: Math.round(form.tool_catalog.sync_page_limit),
      }),
      saveGlobalControlSection('agent_workspace', {
        ...form.agent_workspace,
        vcpu: Math.round(form.agent_workspace.vcpu),
        mem_mb: Math.round(form.agent_workspace.mem_mb),
        disk_gb: Math.round(form.agent_workspace.disk_gb),
        idle_stop_minutes: Math.round(form.agent_workspace.idle_stop_minutes),
        dormant_destroy_days: Math.round(form.agent_workspace.dormant_destroy_days),
      }),
      saveGlobalControlSection('site_filing', {
        icp_label: form.site_filing.icp_label.trim(),
        icp_number: form.site_filing.icp_number.trim(),
        icp_sequence: form.site_filing.icp_sequence.trim(),
        icp_url: form.site_filing.icp_url.trim(),
        public_security_label: form.site_filing.public_security_label.trim(),
        public_security_number: form.site_filing.public_security_number.trim(),
        public_security_url: form.site_filing.public_security_url.trim(),
      }),
      saveDesktopClientConfig({
        api_origin: apiOrigin.value.trim(),
        update_feed_url: updateFeedUrl.value.trim(),
        update_enabled: updateEnabled.value,
        download_enabled: downloadEnabled.value,
        desktop_download_url: desktopDownloadUrl.value.trim(),
        desktop_version: desktopVersion.value.trim(),
        android_download_url: androidDownloadUrl.value.trim(),
        android_version: androidVersion.value.trim(),
        app_update_enabled: appUpdateEnabled.value,
        app_update_feed_url: appUpdateFeedUrl.value.trim(),
        app_icon_url: appIconUrl.value.trim(),
        desktop_icon_url: desktopIconUrl.value.trim(),
        release_notes: releaseNotes.value.trim(),
      }),
    ])
    Message.success(t('admin.globalControlConfig.saved'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.globalControlConfig.saveFailed')))
  } finally {
    saving.value = false
  }
}

const saveRealtimeVoice = async () => {
  if (savingVoice.value) return
  savingVoice.value = true
  try {
    const patch: Record<string, unknown> = {
      enabled: form.realtime_voice.enabled,
      provider: form.realtime_voice.provider,
      speaker: form.realtime_voice.speaker.trim(),
      model_version: form.realtime_voice.model_version,
      bot_name: form.realtime_voice.bot_name.trim() || '小钰',
      system_role: form.realtime_voice.system_role.trim(),
      speaking_style: form.realtime_voice.speaking_style.trim(),
      strict_audit: form.realtime_voice.strict_audit,
    }
    if (voiceApiKeyClear.value) patch.clear_api_key = true
    else if (voiceApiKey.value.trim()) patch.api_key = voiceApiKey.value.trim()
    await saveGlobalControlSection('realtime_voice', patch)
    voiceApiKey.value = ''
    voiceApiKeyClear.value = false
    Message.success(t('admin.globalControlConfig.saved'))
    await loadConfig()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.globalControlConfig.saveFailed')))
  } finally {
    savingVoice.value = false
  }
}

const previewVoice = async () => {
  if (voicePreviewLoading.value) return
  voicePreviewLoading.value = true
  try {
    const data = await previewRealtimeVoice({ speaker: form.realtime_voice.speaker.trim() })
    if (voicePreviewAudio) {
      voicePreviewAudio.pause()
      voicePreviewAudio = null
    }
    const binary = atob(data.audio || '')
    const bytes = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
    const blob = new Blob([bytes as unknown as BlobPart], { type: 'audio/wav' })
    const audio = new Audio(URL.createObjectURL(blob))
    voicePreviewAudio = audio
    audio.onended = () => URL.revokeObjectURL(audio.src)
    await audio.play()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.globalControlConfig.fields.voicePreviewFailed')))
  } finally {
    voicePreviewLoading.value = false
  }
}

const handleCheckUpdate = async () => {
  if (checkingUpdate.value) return
  checkingUpdate.value = true
  try {
    const result = await checkDesktopUpdate()
    updateCheckResult.value = result
    if (!result?.ok) {
      Message.warning(result?.detail || t('admin.globalControlConfig.fields.updateCheckFailed'))
    }
  } catch (error) {
    updateCheckResult.value = null
    Message.error(getErrorMessage(error, t('admin.globalControlConfig.fields.updateCheckFailed')))
  } finally {
    checkingUpdate.value = false
  }
}

const proactiveStats = ref<AdminProactiveStats | null>(null)

const loadProactiveStats = async () => {
  try {
    const resp = await getAdminProactiveStats(7)
    proactiveStats.value = resp.data
  } catch {
    proactiveStats.value = null
  }
}


// ---------------------------------------------------------------------------
// 分区导航与搜索（2026-11-26 重设计）
//
// 21 个配置卡单页堆叠时「找一个配置要滑很久」；这里按使用场景分成 6 组，
// 左侧常驻导航 + 顶部搜索（跨组匹配标题/关键词）+ 顶部固定保存。
// 组内卡片仍是原有 section（不动字段绑定，避免回归）。
// ---------------------------------------------------------------------------
type GcfgSectionKey =
  | 'proactiveStats'
  | 'runtimeFallback'
  | 'runtimeLimits'
  | 'contextCompression'
  | 'contextBudget'
  | 'turnContext'
  | 'approvalSuspendResume'
  | 'agentCheckpoint'
  | 'modelKeyPool'
  | 'routingConfidence'
  | 'modelRouting'
  | 'toolSelector'
  | 'homeRouting'
  | 'mediaFetch'
  | 'imageRequestPolicy'
  | 'visionFallback'
  | 'realtimeVoice'
  | 'skillCatalogSync'
  | 'toolLifecycle'
  | 'toolCatalog'
  | 'agentWorkspace'
  | 'recycleBin'
  | 'desktopClient'
  | 'siteFiling'

type GcfgGroup = {
  key: string
  labelKey: string
  sections: GcfgSectionKey[]
}

const GCFG_GROUPS: GcfgGroup[] = [
  { key: 'overview', labelKey: 'admin.globalControlConfig.nav.groups.overview', sections: ['proactiveStats'] },
  {
    key: 'execution',
    labelKey: 'admin.globalControlConfig.nav.groups.execution',
    sections: [
      'runtimeFallback',
      'runtimeLimits',
      'contextCompression',
      'contextBudget',
      'turnContext',
      'approvalSuspendResume',
      'agentCheckpoint',
    ],
  },
  {
    key: 'model',
    labelKey: 'admin.globalControlConfig.nav.groups.model',
    sections: ['modelKeyPool', 'routingConfidence', 'modelRouting', 'toolSelector', 'homeRouting'],
  },
  {
    key: 'media',
    labelKey: 'admin.globalControlConfig.nav.groups.media',
    sections: ['mediaFetch', 'imageRequestPolicy', 'visionFallback', 'realtimeVoice'],
  },
  {
    key: 'tools',
    labelKey: 'admin.globalControlConfig.nav.groups.tools',
    sections: ['skillCatalogSync', 'toolLifecycle', 'toolCatalog', 'agentWorkspace'],
  },
  {
    key: 'system',
    labelKey: 'admin.globalControlConfig.nav.groups.system',
    sections: ['recycleBin', 'desktopClient', 'siteFiling'],
  },
]

/** 搜索关键词（标题由 i18n 提供，关键词用于口语化检索：中英混输都能命中）。 */
const GCFG_SECTION_KEYWORDS: Record<GcfgSectionKey, string[]> = {
  proactiveStats: ['主动式', '动态', '统计', 'proactive', 'stats'],
  runtimeFallback: ['降级', '重试', 'fallback', 'retry'],
  runtimeLimits: ['运行时限', '迭代', '步数', '停滞', '时区', '设备', '后台', '超时', 'limits', 'iteration', 'timezone', 'device'],
  contextCompression: ['上下文', '压缩', 'compression', 'context'],
  contextBudget: ['上下文', '预算', 'budget', 'context'],
  turnContext: ['动态上下文', '待办', '日程', '后台任务', '主动动态', '工作台', 'turn context'],
  approvalSuspendResume: ['审批', '挂起', '复活', 'approval', 'suspend', 'resume'],
  agentCheckpoint: ['检查点', '断点', '续跑', 'checkpoint'],
  modelKeyPool: ['模型池', 'KEY', '密钥', 'keypool', 'model'],
  routingConfidence: ['路由', '置信度', 'confidence', 'routing'],
  modelRouting: ['模型路由', '档位', '工具披露', 'tier', 'model routing'],
  toolSelector: ['工具选择', 'tool selector'],
  homeRouting: ['首页', '路由', 'home routing'],
  mediaFetch: ['素材', '下载', '视频音频', 'media', 'fetch'],
  imageRequestPolicy: ['图片', '请求', '尺寸', 'image', 'request'],
  visionFallback: ['视觉', '回退', 'vision', 'fallback'],
  realtimeVoice: ['语音', '实时', '试听', 'voice', 'realtime', 'tts'],
  skillCatalogSync: ['技能', '同步', 'skill', 'sync'],
  toolLifecycle: ['工具', '生命周期', '清理', 'lifecycle', 'tool'],
  toolCatalog: ['工具目录', '能力目录', 'catalog'],
  agentWorkspace: [
    '工作区',
    '常驻',
    '会员',
    '云电脑',
    '配额',
    '空闲',
    'workspace',
    'agent host',
  ],
  recycleBin: ['回收站', '留存', 'recycle'],
  desktopClient: ['桌面客户端', '更新', '客户端', 'desktop', 'client', 'update'],
  siteFiling: ['备案', 'ICP', '公网安备', '页脚', 'filing', 'beian'],
}

const GCFG_GROUP_STORAGE_KEY = 'admin-gcfg-group'

const activeGroup = ref(
  (() => {
    try {
      const saved = localStorage.getItem(GCFG_GROUP_STORAGE_KEY) || ''
      return GCFG_GROUPS.some((group) => group.key === saved) ? saved : 'overview'
    } catch {
      return 'overview'
    }
  })(),
)
const sectionQuery = ref('')

const sectionTitle = (key: GcfgSectionKey): string => {
  if (key === 'proactiveStats') return t('admin.proactiveStats.title')
  return t(`admin.globalControlConfig.sections.${key}.title`)
}

/** 搜索命中的 section（标题 / 关键词，大小写不敏感）。 */
const matchedSections = computed<GcfgSectionKey[]>(() => {
  const query = sectionQuery.value.trim().toLowerCase()
  if (!query) return []
  return GCFG_GROUPS.flatMap((group) => group.sections).filter((key) => {
    const title = sectionTitle(key).toLowerCase()
    if (title.includes(query)) return true
    return (GCFG_SECTION_KEYWORDS[key] || []).some((word) =>
      word.toLowerCase().includes(query),
    )
  })
})

const searching = computed(() => sectionQuery.value.trim().length > 0)

const isSectionVisible = (key: GcfgSectionKey): boolean => {
  if (searching.value) return matchedSections.value.includes(key)
  const group = GCFG_GROUPS.find((item) => item.key === activeGroup.value)
  return Boolean(group && group.sections.includes(key))
}

const gcfgNavGroups = computed(() =>
  GCFG_GROUPS.map((group) => ({
    key: group.key,
    label: t(group.labelKey),
    count: group.sections.length,
  })),
)

const gcfgSearchResults = computed(() =>
  matchedSections.value.map((key) => ({ key, label: sectionTitle(key) })),
)

const selectGroup = (key: string) => {
  activeGroup.value = key
  sectionQuery.value = ''
  try {
    localStorage.setItem(GCFG_GROUP_STORAGE_KEY, key)
  } catch {
    // 隐私模式/存储不可用：仅当前会话生效
  }
}

onMounted(() => {
  void loadConfig()
  void loadProactiveStats()
})
</script>

<template>
  <AdminGroupedShell
    :groups="gcfgNavGroups"
    :active-key="activeGroup"
    v-model:search-query="sectionQuery"
    :searching="searching"
    :results="gcfgSearchResults"
    :search-placeholder="t('admin.globalControlConfig.nav.searchPlaceholder')"
    :searching-text="
      t('admin.globalControlConfig.nav.searching', { count: matchedSections.length })
    "
    :no-results-text="t('admin.globalControlConfig.nav.noResults')"
    @select="selectGroup"
  >
    <template #title>
      <p class="gcfg-kicker">Global Control</p>
      <h2>{{ t('admin.globalControlConfig.title') }}</h2>
    </template>
    <template #actions>
      <a-button type="primary" :loading="saving" @click="handleSave">
        {{ t('admin.globalControlConfig.save') }}
      </a-button>
    </template>

    <p class="gcfg-desc">{{ t('admin.globalControlConfig.description') }}</p>
    <a-spin :loading="loading">
      <section
        v-show="isSectionVisible('proactiveStats')"
        class="config-card config-card--wide"
      >
        <div class="card-header">
          <h3>{{ t('admin.proactiveStats.title') }}</h3>
          <p>
            {{
              t('admin.proactiveStats.description', {
                days: proactiveStats?.days || 7,
              })
            }}
          </p>
        </div>
        <a-descriptions v-if="proactiveStats" :column="3" size="small" bordered>
          <a-descriptions-item :label="t('admin.proactiveStats.total')">
            {{ proactiveStats.total }}
          </a-descriptions-item>
          <a-descriptions-item :label="t('admin.proactiveStats.activeUsers')">
            {{ proactiveStats.active_users }}
          </a-descriptions-item>
          <a-descriptions-item :label="t('admin.proactiveStats.shadow')">
            {{ proactiveStats.shadow }}
          </a-descriptions-item>
        </a-descriptions>
        <div
          v-if="proactiveStats?.by_decision && Object.keys(proactiveStats.by_decision).length"
          class="flex flex-wrap gap-3 pt-2 text-xs text-muted"
        >
          <span v-for="(count, decision) in proactiveStats.by_decision" :key="decision">
            {{ decision }}: {{ count }}
          </span>
        </div>
        <p v-else class="hint-text">{{ t('admin.proactiveStats.empty') }}</p>
      </section>

      <div class="config-grid">
        <!-- 模型运行时降级 -->
        <section
        v-show="isSectionVisible('runtimeFallback')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.runtimeFallback.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.runtimeFallback.description') }}</p>
          </div>
          <a-form :model="form.runtime_fallback" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.runtime_fallback.enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.retryAttempts')" field="retry_attempts">
              <a-input-number v-model="form.runtime_fallback.retry_attempts" :min="1" :step="1" :precision="0" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.retryAttemptsHint') }}</p>
        </section>

        <!-- 外部素材获取 -->
        <section
        v-show="isSectionVisible('mediaFetch')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.mediaFetch.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.mediaFetch.description') }}</p>
          </div>
          <a-form :model="form.media_fetch" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.media_fetch.enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.maxBytesMb')" field="max_bytes_fallback_mb">
              <a-input-number v-model="form.media_fetch.max_bytes_fallback_mb" :min="1" :step="1" :precision="0" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.maxBytesMbHint') }}</p>
        </section>

        <!-- 会话 Checkpoint -->
        <section
        v-show="isSectionVisible('agentCheckpoint')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.agentCheckpoint.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.agentCheckpoint.description') }}</p>
          </div>
          <a-form :model="form.agent_checkpoint" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.agent_checkpoint.enabled" />
            </a-form-item>
          </a-form>
        </section>

        <!-- 审批挂起-复活（阶段 2b） -->
        <section
        v-show="isSectionVisible('approvalSuspendResume')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.approvalSuspendResume.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.approvalSuspendResume.description') }}</p>
          </div>
          <a-form :model="form.approval_suspend_resume" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.approval_suspend_resume.enabled" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.approvalSuspendResumeHint') }}</p>
        </section>

        <!-- 技能目录同步 -->
        <section
        v-show="isSectionVisible('skillCatalogSync')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.skillCatalogSync.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.skillCatalogSync.description') }}</p>
          </div>
          <a-form :model="form.skill_catalog_sync" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.skill_catalog_sync.enabled" />
            </a-form-item>
          </a-form>
        </section>

        <!-- 图像请求策略 -->
        <section
        v-show="isSectionVisible('imageRequestPolicy')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.imageRequestPolicy.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.imageRequestPolicy.description') }}</p>
          </div>
          <a-form :model="form.image_request_policy" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.policy')" field="policy">
              <a-select v-model="form.image_request_policy.policy">
                <a-option value="strict">{{ t('admin.globalControlConfig.fields.policyStrict') }}</a-option>
                <a-option value="auto_upgrade">{{ t('admin.globalControlConfig.fields.policyAutoUpgrade') }}</a-option>
              </a-select>
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.policyHint') }}</p>
        </section>

        <!-- 视觉兜底模型 -->
        <section
        v-show="isSectionVisible('visionFallback')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.visionFallback.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.visionFallback.description') }}</p>
          </div>
          <a-form :model="form.vision_fallback" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.provider')" field="provider">
              <a-input
                v-model="form.vision_fallback.provider"
                :placeholder="t('admin.globalControlConfig.fields.providerPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.model')" field="model">
              <a-input
                v-model="form.vision_fallback.model"
                :placeholder="t('admin.globalControlConfig.fields.modelPlaceholder')"
                allow-clear
              />
            </a-form-item>
          </a-form>
        </section>

        <!-- 模型 Key 池 -->
        <section
        v-show="isSectionVisible('modelKeyPool')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.modelKeyPool.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.modelKeyPool.description') }}</p>
          </div>
          <a-form :model="form.model_key_pool" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.failureThreshold')" field="failure_threshold">
              <a-input-number v-model="form.model_key_pool.failure_threshold" :min="1" :step="1" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.cooldownSeconds')" field="cooldown_seconds">
              <a-input-number v-model="form.model_key_pool.cooldown_seconds" :min="1" :step="1" :precision="0" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.failureThresholdHint') }}</p>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.cooldownSecondsHint') }}</p>
        </section>

        <!-- 路由置信度门控 -->
        <section
        v-show="isSectionVisible('routingConfidence')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.routingConfidence.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.routingConfidence.description') }}</p>
          </div>
          <a-form :model="form.routing_confidence" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.taskClassificationMinConfidence')"
              field="task_classification_min_confidence"
            >
              <a-input-number
                v-model="form.routing_confidence.task_classification_min_confidence"
                :min="0"
                :max="1"
                :step="0.05"
                :precision="2"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.intentRecognitionMinConfidence')"
              field="intent_recognition_min_confidence"
            >
              <a-input-number
                v-model="form.routing_confidence.intent_recognition_min_confidence"
                :min="0"
                :max="1"
                :step="0.05"
                :precision="2"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.routingConfidenceHint') }}</p>
        </section>

        <!-- 运行时限额与调度 -->
        <section
        v-show="isSectionVisible('runtimeLimits')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.runtimeLimits.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.runtimeLimits.description') }}</p>
          </div>
          <a-form :model="form.runtime_limits" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentListenTimeoutSeconds')"
              field="agent_listen_timeout_seconds"
            >
              <a-input-number
                v-model="form.runtime_limits.agent_listen_timeout_seconds"
                :min="60"
                :step="60"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentMaxIterations')"
              field="agent_max_iterations"
            >
              <a-input-number
                v-model="form.runtime_limits.agent_max_iterations"
                :min="1"
                :step="10"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentMaxIterationsLimit')"
              field="agent_max_iterations_limit"
            >
              <a-input-number
                v-model="form.runtime_limits.agent_max_iterations_limit"
                :min="1"
                :step="50"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentHardRuntimeSeconds')"
              field="agent_hard_runtime_seconds"
            >
              <a-input-number
                v-model="form.runtime_limits.agent_hard_runtime_seconds"
                :min="0"
                :step="300"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentStallWarningSeconds')"
              field="agent_stall_warning_seconds"
            >
              <a-input-number
                v-model="form.runtime_limits.agent_stall_warning_seconds"
                :min="60"
                :step="60"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.autoResumeLostSubtasks')"
              field="auto_resume_lost_subtasks"
            >
              <a-switch v-model="form.runtime_limits.auto_resume_lost_subtasks" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.toolConfirmationWaitSeconds')"
              field="tool_confirmation_wait_seconds"
            >
              <a-input-number
                v-model="form.runtime_limits.tool_confirmation_wait_seconds"
                :min="60"
                :step="60"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.midturnRedirectTtlSeconds')"
              field="midturn_redirect_ttl_seconds"
            >
              <a-input-number
                v-model="form.runtime_limits.midturn_redirect_ttl_seconds"
                :min="30"
                :step="30"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.scheduleStaleRunHours')"
              field="schedule_stale_run_hours"
            >
              <a-input-number
                v-model="form.runtime_limits.schedule_stale_run_hours"
                :min="1"
                :step="1"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.appTimezone')"
              field="app_timezone"
            >
              <a-input
                v-model="form.runtime_limits.app_timezone"
                :placeholder="t('admin.globalControlConfig.fields.appTimezonePlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.deviceBackgroundMaxTimeoutSeconds')"
              field="device_background_max_timeout_seconds"
              :extra="t('admin.globalControlConfig.fields.deviceBackgroundMaxTimeoutSecondsHint')"
            >
              <a-input-number
                v-model="form.runtime_limits.device_background_max_timeout_seconds"
                :min="60"
                :max="86400"
                :step="600"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.deviceBackgroundSoftBudgetSeconds')"
              field="device_background_soft_budget_seconds"
              :extra="t('admin.globalControlConfig.fields.deviceBackgroundSoftBudgetSecondsHint')"
            >
              <a-input-number
                v-model="form.runtime_limits.device_background_soft_budget_seconds"
                :min="60"
                :max="43200"
                :step="60"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.deviceDefragMaxTimeoutSeconds')"
              field="device_defrag_max_timeout_seconds"
              :extra="t('admin.globalControlConfig.fields.deviceDefragMaxTimeoutSecondsHint')"
            >
              <a-input-number
                v-model="form.runtime_limits.device_defrag_max_timeout_seconds"
                :min="300"
                :max="43200"
                :step="600"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.deviceMoverTimeoutSeconds')"
              field="device_mover_timeout_seconds"
              :extra="t('admin.globalControlConfig.fields.deviceMoverTimeoutSecondsHint')"
            >
              <a-input-number
                v-model="form.runtime_limits.device_mover_timeout_seconds"
                :min="60"
                :max="14400"
                :step="600"
                :precision="0"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.runtimeLimitsHint') }}</p>
        </section>

        <!-- 工具结果压缩 -->
        <section
        v-show="isSectionVisible('contextCompression')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.contextCompression.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.contextCompression.description') }}</p>
          </div>
          <a-form :model="form.context_compression" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.context_compression.enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.minChars')" field="min_chars">
              <a-input-number v-model="form.context_compression.min_chars" :min="100" :step="100" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.minTokens')" field="min_tokens">
              <a-input-number v-model="form.context_compression.min_tokens" :min="1" :step="50" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.maxItems')" field="max_items">
              <a-input-number v-model="form.context_compression.max_items" :min="1" :step="1" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.maxLogLines')" field="max_log_lines">
              <a-input-number v-model="form.context_compression.max_log_lines" :min="1" :step="10" :precision="0" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.contextCompressionHint') }}</p>
        </section>

        <!-- 会话上下文治理：压缩阈值 / microcompact / checkpoint / 请求级保留 -->
        <section
        v-show="isSectionVisible('contextBudget')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.contextBudget.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.contextBudget.description') }}</p>
          </div>
          <a-form :model="form.context_budget" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.context_budget.enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.compactBufferTokens')"
              field="compact_buffer_tokens"
            >
              <a-input-number
                v-model="form.context_budget.compact_buffer_tokens"
                :min="1000"
                :step="1000"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.microcompactKeepRecentGroups')"
              field="microcompact_keep_recent_groups"
            >
              <a-input-number
                v-model="form.context_budget.microcompact_keep_recent_groups"
                :min="1"
                :step="1"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.checkpointTtlMinutes')"
              field="checkpoint_ttl_minutes"
            >
              <a-input-number
                v-model="form.context_budget.checkpoint_ttl_minutes"
                :min="60"
                :step="60"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentThoughtPromptDays')"
              field="agent_thought_prompt_days"
            >
              <a-input-number
                v-model="form.context_budget.agent_thought_prompt_days"
                :min="1"
                :step="1"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentThoughtDays')"
              field="agent_thought_days"
            >
              <a-input-number
                v-model="form.context_budget.agent_thought_days"
                :min="2"
                :step="1"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.segmentCloseMaxMessages')"
              field="segment_close_max_messages"
            >
              <a-input-number
                v-model="form.context_budget.segment_close_max_messages"
                :min="0"
                :step="10"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.segmentCloseMaxTokens')"
              field="segment_close_max_tokens"
            >
              <a-input-number
                v-model="form.context_budget.segment_close_max_tokens"
                :min="0"
                :step="500"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.segmentCloseMaxAgeHours')"
              field="segment_close_max_age_hours"
            >
              <a-input-number
                v-model="form.context_budget.segment_close_max_age_hours"
                :min="0"
                :step="1"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.segmentRecallScan')"
              field="segment_recall_scan"
            >
              <a-input-number
                v-model="form.context_budget.segment_recall_scan"
                :min="1"
                :step="5"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.summaryMaxChars')"
              field="summary_max_chars"
            >
              <a-input-number
                v-model="form.context_budget.summary_max_chars"
                :min="100"
                :step="100"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.rotationEnabled')"
              field="rotation_enabled"
            >
              <a-switch v-model="form.context_budget.rotation_enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.rotationMaxTurns')"
              field="rotation_max_turns"
            >
              <a-input-number
                v-model="form.context_budget.rotation_max_turns"
                :min="0"
                :step="50"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.rotationIdleHours')"
              field="rotation_idle_hours"
            >
              <a-input-number
                v-model="form.context_budget.rotation_idle_hours"
                :min="0"
                :step="12"
                :precision="0"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.contextBudgetHint') }}</p>
        </section>

        <!-- 动态上下文来源（方案 B：待办/日程/后台任务/主动动态/工作台） -->
        <section
        v-show="isSectionVisible('turnContext')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.turnContext.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.turnContext.description') }}</p>
          </div>
          <a-form :model="form.turn_context" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.enabled')" field="enabled">
              <a-switch v-model="form.turn_context.enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextMaxItems')" field="max_items">
              <a-input-number v-model="form.turn_context.max_items" :min="1" :max="20" :step="1" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextWindowHours')" field="window_hours">
              <a-input-number v-model="form.turn_context.window_hours" :min="1" :max="720" :step="1" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextMinOverlap')" field="relevance_min_overlap">
              <a-input-number v-model="form.turn_context.relevance_min_overlap" :min="1" :max="10" :step="1" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextTotalMaxChars')" field="total_max_chars">
              <a-input-number v-model="form.turn_context.total_max_chars" :min="1" :step="100" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextWorkItemsEnabled')" field="work_items_enabled">
              <a-switch v-model="form.turn_context.work_items_enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextWorkItemsMaxChars')" field="work_items_max_chars">
              <a-input-number v-model="form.turn_context.work_items_max_chars" :min="1" :step="20" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextSchedulesEnabled')" field="schedules_enabled">
              <a-switch v-model="form.turn_context.schedules_enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextSchedulesMaxChars')" field="schedules_max_chars">
              <a-input-number v-model="form.turn_context.schedules_max_chars" :min="1" :step="20" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextBackgroundTasksEnabled')" field="background_tasks_enabled">
              <a-switch v-model="form.turn_context.background_tasks_enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextBackgroundTasksMaxChars')" field="background_tasks_max_chars">
              <a-input-number v-model="form.turn_context.background_tasks_max_chars" :min="1" :step="20" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextProactiveFeedEnabled')" field="proactive_feed_enabled">
              <a-switch v-model="form.turn_context.proactive_feed_enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextProactiveFeedMaxChars')" field="proactive_feed_max_chars">
              <a-input-number v-model="form.turn_context.proactive_feed_max_chars" :min="1" :step="20" :precision="0" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextWorkbenchEnabled')" field="workbench_enabled">
              <a-switch v-model="form.turn_context.workbench_enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.turnContextWorkbenchMaxChars')" field="workbench_max_chars">
              <a-input-number v-model="form.turn_context.workbench_max_chars" :min="1" :step="20" :precision="0" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.turnContextHint') }}</p>
        </section>

        <!-- 主页会话路由 -->
        <section
        v-show="isSectionVisible('homeRouting')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.homeRouting.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.homeRouting.description') }}</p>
          </div>
          <a-form :model="form.home_routing" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.enabled')"
              field="enabled"
            >
              <a-switch v-model="form.home_routing.enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.routeConfidenceThreshold')"
              field="confidence_threshold"
            >
              <a-input-number
                v-model="form.home_routing.confidence_threshold"
                :min="0.5"
                :max="1"
                :step="0.05"
                :precision="2"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.routeLlmTimeoutMs')"
              field="llm_timeout_ms"
            >
              <a-input-number
                v-model="form.home_routing.llm_timeout_ms"
                :min="500"
                :step="500"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.routeMaxCandidates')"
              field="max_candidates"
            >
              <a-input-number
                v-model="form.home_routing.max_candidates"
                :min="1"
                :max="5"
                :step="1"
                :precision="0"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.homeRoutingHint') }}</p>
        </section>

        <!-- 工具选择器（向量召回） -->
        <section
        v-show="isSectionVisible('toolSelector')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.toolSelector.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.toolSelector.description') }}</p>
          </div>
          <a-form :model="form.tool_selector" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.vectorRecallEnabled')"
              field="vector_recall_enabled"
            >
              <a-switch v-model="form.tool_selector.vector_recall_enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.vectorTopK')" field="vector_top_k">
              <a-input-number v-model="form.tool_selector.vector_top_k" :min="1" :step="5" :precision="0" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.vectorRecallHint') }}</p>
        </section>

        <!-- 模型路由与工具披露（主模型兜底档位 / 工具清单预算） -->
        <section
        v-show="isSectionVisible('modelRouting')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.modelRouting.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.modelRouting.description') }}</p>
          </div>
          <a-form :model="form.model_routing" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.assistantFallbackTier')"
              field="assistant_fallback_tier"
            >
              <a-select v-model="form.model_routing.assistant_fallback_tier">
                <a-option value="1">{{ t('admin.globalControlConfig.fields.tierLight') }}</a-option>
                <a-option value="2">{{ t('admin.globalControlConfig.fields.tierStandard') }}</a-option>
                <a-option value="3">{{ t('admin.globalControlConfig.fields.tierStrong') }}</a-option>
              </a-select>
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.toolAwarenessEnabled')"
              field="tool_awareness_enabled"
            >
              <a-switch v-model="form.model_routing.tool_awareness_enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.toolAwarenessMaxTools')"
              field="tool_awareness_max_tools"
            >
              <a-input-number
                v-model="form.model_routing.tool_awareness_max_tools"
                :min="10"
                :step="10"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.toolAwarenessExpandFactor')"
              field="tool_awareness_expand_factor"
            >
              <a-input-number
                v-model="form.model_routing.tool_awareness_expand_factor"
                :min="1"
                :max="20"
                :step="1"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.toolAwarenessHardCeiling')"
              field="tool_awareness_hard_ceiling"
            >
              <a-input-number
                v-model="form.model_routing.tool_awareness_hard_ceiling"
                :min="10"
                :step="50"
                :precision="0"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.toolAwarenessDescChars')"
              field="tool_awareness_desc_chars"
            >
              <a-input-number
                v-model="form.model_routing.tool_awareness_desc_chars"
                :min="20"
                :step="10"
                :precision="0"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.modelRoutingHint') }}</p>
        </section>

        <!-- 回收站容量管理：账号级上限 + 最旧优先自动清理 -->
        <section
        v-show="isSectionVisible('recycleBin')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.recycleBin.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.recycleBin.description') }}</p>
          </div>
          <a-form :model="form.recycle_bin" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.autoPurgeEnabled')"
              field="auto_purge_enabled"
            >
              <a-switch v-model="form.recycle_bin.auto_purge_enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.accountCapPercent')"
              field="account_cap_percent"
            >
              <a-input-number
                v-model="form.recycle_bin.account_cap_percent"
                :min="1"
                :max="100"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.accountCapMaxGb')"
              field="account_cap_max_gb"
            >
              <a-input-number
                v-model="form.recycle_bin.account_cap_max_gb"
                :min="1"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.accountCapMinGb')"
              field="account_cap_min_gb"
            >
              <a-input-number
                v-model="form.recycle_bin.account_cap_min_gb"
                :min="1"
                class="w-full"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.recycleBinHint') }}</p>
        </section>

        <!-- 工具生命周期淘汰：目录 stale / 实例失联 / 零调用下架阈值 -->
        <section
        v-show="isSectionVisible('toolLifecycle')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.toolLifecycle.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.toolLifecycle.description') }}</p>
          </div>
          <a-form :model="form.tool_lifecycle" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.lifecycleEnabled')"
              field="enabled"
            >
              <a-switch v-model="form.tool_lifecycle.enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.lifecycleDryRun')"
              field="sweep_dry_run"
            >
              <a-switch v-model="form.tool_lifecycle.sweep_dry_run" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.catalogStaleDays')"
              field="catalog_stale_days"
            >
              <a-input-number
                v-model="form.tool_lifecycle.catalog_stale_days"
                :min="1"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.maxProbeFailures')"
              field="max_probe_failures"
            >
              <a-input-number
                v-model="form.tool_lifecycle.max_probe_failures"
                :min="1"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.idleWarnDays')"
              field="idle_warn_days"
            >
              <a-input-number
                v-model="form.tool_lifecycle.idle_warn_days"
                :min="1"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.idleRetireDays')"
              field="idle_retire_days"
            >
              <a-input-number
                v-model="form.tool_lifecycle.idle_retire_days"
                :min="1"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.minSuccessSample')"
              field="min_success_sample"
            >
              <a-input-number
                v-model="form.tool_lifecycle.min_success_sample"
                :min="1"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.minSuccessRate')"
              field="min_success_rate"
            >
              <a-input-number
                v-model="form.tool_lifecycle.min_success_rate"
                :min="0"
                :max="1"
                :step="0.05"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.usageWarmupDays')"
              field="usage_warmup_days"
            >
              <a-input-number
                v-model="form.tool_lifecycle.usage_warmup_days"
                :min="1"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.toolLifecycleHint') }}</p>
        </section>

        <!-- 外部工具目录源开关 -->
        <section
        v-show="isSectionVisible('toolCatalog')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.toolCatalog.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.toolCatalog.description') }}</p>
          </div>
          <a-form :model="form.tool_catalog" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.modelscopeEnabled')"
              field="modelscope_enabled"
            >
              <a-switch v-model="form.tool_catalog.modelscope_enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.mcpRegistryEnabled')"
              field="mcp_registry_enabled"
            >
              <a-switch v-model="form.tool_catalog.mcp_registry_enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.smitheryEnabled')"
              field="smithery_enabled"
            >
              <a-switch v-model="form.tool_catalog.smithery_enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.syncPageLimit')"
              field="sync_page_limit"
            >
              <a-input-number
                v-model="form.tool_catalog.sync_page_limit"
                :min="1"
                :max="1000"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.toolCatalogHint') }}</p>
        </section>

        <!-- 会员常驻工作区：纯 Linux headless 容器 + 持久卷（P1） -->
        <section
        v-show="isSectionVisible('agentWorkspace')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.agentWorkspace.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.agentWorkspace.description') }}</p>
          </div>
          <a-form :model="form.agent_workspace" layout="vertical">
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceEnabled')"
              field="enabled"
            >
              <a-switch v-model="form.agent_workspace.enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceMembersOnly')"
              field="members_only"
            >
              <a-switch v-model="form.agent_workspace.members_only" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceBrowser')"
              field="browser_in_workspace"
            >
              <a-switch v-model="form.agent_workspace.browser_in_workspace" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceVcpu')"
              field="vcpu"
            >
              <a-input-number
                v-model="form.agent_workspace.vcpu"
                :min="1"
                :max="8"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceMemMb')"
              field="mem_mb"
            >
              <a-input-number
                v-model="form.agent_workspace.mem_mb"
                :min="256"
                :max="32768"
                :step="512"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceDiskGb')"
              field="disk_gb"
            >
              <a-input-number
                v-model="form.agent_workspace.disk_gb"
                :min="1"
                :max="200"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceIdleStop')"
              field="idle_stop_minutes"
            >
              <a-input-number
                v-model="form.agent_workspace.idle_stop_minutes"
                :min="1"
                :max="1440"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.agentWorkspaceDormantDestroy')"
              field="dormant_destroy_days"
            >
              <a-input-number
                v-model="form.agent_workspace.dormant_destroy_days"
                :min="1"
                :max="365"
                :precision="0"
                class="w-full"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.agentWorkspaceHint') }}</p>
        </section>

        <!-- 实时语音：串联管线（pipeline）或豆包端到端实时语音（doubao_s2s） -->
        <section
        v-show="isSectionVisible('realtimeVoice')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.realtimeVoice.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.realtimeVoice.description') }}</p>
          </div>
          <a-form :model="form.realtime_voice" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.voiceEnabled')" field="enabled">
              <a-switch v-model="form.realtime_voice.enabled" />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.voiceProvider')" field="provider">
              <a-radio-group v-model="form.realtime_voice.provider">
                <a-radio value="pipeline">
                  {{ t('admin.globalControlConfig.fields.voiceProviderPipeline') }}
                </a-radio>
                <a-radio value="doubao_s2s">
                  {{ t('admin.globalControlConfig.fields.voiceProviderDoubao') }}
                </a-radio>
              </a-radio-group>
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.voiceApiKey')" field="api_key">
              <a-input-password
                v-model="voiceApiKey"
                :placeholder="
                  form.realtime_voice.api_key_configured
                    ? t('admin.globalControlConfig.fields.voiceApiKeyConfigured')
                    : t('admin.globalControlConfig.fields.voiceApiKeyPlaceholder')
                "
                allow-clear
              />
            </a-form-item>
            <a-checkbox v-model="voiceApiKeyClear">
              {{ t('admin.globalControlConfig.fields.voiceApiKeyClear') }}
            </a-checkbox>
            <a-form-item :label="t('admin.globalControlConfig.fields.voiceSpeaker')" field="speaker">
              <a-input v-model="form.realtime_voice.speaker" allow-clear />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.voiceModelVersion')"
              field="model_version"
            >
              <a-select v-model="form.realtime_voice.model_version">
                <a-option value="2.2.0.0">
                  {{ t('admin.globalControlConfig.fields.voiceModelScV2') }}
                </a-option>
                <a-option value="1.2.1.1">
                  {{ t('admin.globalControlConfig.fields.voiceModelOV2') }}
                </a-option>
              </a-select>
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.voiceBotName')" field="bot_name">
              <a-input v-model="form.realtime_voice.bot_name" allow-clear />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.voiceSystemRole')"
              field="system_role"
            >
              <a-textarea
                v-model="form.realtime_voice.system_role"
                :auto-size="{ minRows: 3, maxRows: 6 }"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.voiceSpeakingStyle')"
              field="speaking_style"
            >
              <a-textarea
                v-model="form.realtime_voice.speaking_style"
                :auto-size="{ minRows: 2, maxRows: 4 }"
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.voiceStrictAudit')"
              field="strict_audit"
            >
              <a-switch v-model="form.realtime_voice.strict_audit" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.voiceHint') }}</p>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.voicePersonaHint') }}</p>
          <div class="mt-2 flex items-center gap-2">
            <a-button type="primary" size="small" :loading="savingVoice" @click="saveRealtimeVoice">
              {{ t('admin.globalControlConfig.fields.voiceSave') }}
            </a-button>
            <a-button size="small" :loading="voicePreviewLoading" @click="previewVoice">
              {{ t('admin.globalControlConfig.fields.voicePreview') }}
            </a-button>
          </div>
        </section>

        <!-- 站点备案：用户端页脚（ICP 备案 / 公网安备） -->
        <section v-show="isSectionVisible('siteFiling')" class="config-card">
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.siteFiling.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.siteFiling.description') }}</p>
          </div>
          <a-form :model="form.site_filing" layout="vertical">
            <a-form-item :label="t('admin.globalControlConfig.fields.icpLabel')" field="icp_label">
              <a-input
                v-model="form.site_filing.icp_label"
                :placeholder="t('admin.globalControlConfig.fields.icpLabelPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.icpNumber')" field="icp_number">
              <a-input
                v-model="form.site_filing.icp_number"
                :placeholder="t('admin.globalControlConfig.fields.icpNumberPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.icpSequence')"
              field="icp_sequence"
            >
              <a-input
                v-model="form.site_filing.icp_sequence"
                :placeholder="t('admin.globalControlConfig.fields.icpSequencePlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.icpUrl')" field="icp_url">
              <a-input
                v-model="form.site_filing.icp_url"
                :placeholder="t('admin.globalControlConfig.fields.icpUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.publicSecurityLabel')"
              field="public_security_label"
            >
              <a-input
                v-model="form.site_filing.public_security_label"
                :placeholder="t('admin.globalControlConfig.fields.publicSecurityLabelPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.publicSecurityNumber')"
              field="public_security_number"
            >
              <a-input
                v-model="form.site_filing.public_security_number"
                :placeholder="t('admin.globalControlConfig.fields.publicSecurityNumberPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.publicSecurityUrl')"
              field="public_security_url"
            >
              <a-input
                v-model="form.site_filing.public_security_url"
                :placeholder="t('admin.globalControlConfig.fields.publicSecurityUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.siteFilingHint') }}</p>
        </section>

        <!-- 桌面客户端：连接地址 + 更新推送 -->
        <section
        v-show="isSectionVisible('desktopClient')"
        class="config-card"
        >
          <div class="card-header">
            <h3>{{ t('admin.globalControlConfig.sections.desktopClient.title') }}</h3>
            <p>{{ t('admin.globalControlConfig.sections.desktopClient.description') }}</p>
          </div>
          <a-form
            :model="{ api_origin: apiOrigin, update_feed_url: updateFeedUrl, update_enabled: updateEnabled }"
            layout="vertical"
          >
            <a-form-item :label="t('admin.globalControlConfig.fields.apiOrigin')" field="api_origin">
              <a-input
                v-model="apiOrigin"
                :placeholder="t('admin.globalControlConfig.fields.apiOriginPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.updateFeedUrl')" field="update_feed_url">
              <a-input
                v-model="updateFeedUrl"
                :placeholder="t('admin.globalControlConfig.fields.updateFeedUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item :label="t('admin.globalControlConfig.fields.updateEnabled')" field="update_enabled">
              <a-switch v-model="updateEnabled" />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.updateFeedUrlHint') }}</p>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.updateEnabledHint') }}</p>

          <div class="my-4 border-t border-border-c"></div>
          <div class="mb-2 text-sm font-medium">
            {{ t('admin.globalControlConfig.fields.downloadSectionTitle') }}
          </div>
          <a-form
            :model="{ download_enabled: downloadEnabled, desktop_download_url: desktopDownloadUrl, android_download_url: androidDownloadUrl }"
            layout="vertical"
          >
            <a-form-item :label="t('admin.globalControlConfig.fields.downloadEnabled')" field="download_enabled">
              <a-switch v-model="downloadEnabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.desktopDownloadUrl')"
              field="desktop_download_url"
            >
              <a-input
                v-model="desktopDownloadUrl"
                :placeholder="t('admin.globalControlConfig.fields.desktopDownloadUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.desktopVersion')"
              field="desktop_version"
            >
              <a-input
                v-model="desktopVersion"
                :placeholder="t('admin.globalControlConfig.fields.versionPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.androidDownloadUrl')"
              field="android_download_url"
            >
              <a-input
                v-model="androidDownloadUrl"
                :placeholder="t('admin.globalControlConfig.fields.androidDownloadUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.androidVersion')"
              field="android_version"
            >
              <a-input
                v-model="androidVersion"
                :placeholder="t('admin.globalControlConfig.fields.versionPlaceholder')"
                allow-clear
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.downloadHint') }}</p>

          <div class="my-4 border-t border-border-c"></div>
          <div class="mb-2 text-sm font-medium">
            {{ t('admin.globalControlConfig.fields.appUpdateSectionTitle') }}
          </div>
          <a-form
            :model="{ app_update_enabled: appUpdateEnabled, app_update_feed_url: appUpdateFeedUrl }"
            layout="vertical"
          >
            <a-form-item
              :label="t('admin.globalControlConfig.fields.appUpdateEnabled')"
              field="app_update_enabled"
            >
              <a-switch v-model="appUpdateEnabled" data-test="app-update-enabled" />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.appUpdateFeedUrl')"
              field="app_update_feed_url"
            >
              <a-input
                v-model="appUpdateFeedUrl"
                :placeholder="t('admin.globalControlConfig.fields.appUpdateFeedUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.releaseNotes')"
              field="release_notes"
            >
              <a-textarea
                v-model="releaseNotes"
                :placeholder="t('admin.globalControlConfig.fields.releaseNotesPlaceholder')"
                :auto-size="{ minRows: 2, maxRows: 4 }"
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.appUpdateHint') }}</p>

          <div class="my-4 border-t border-border-c"></div>
          <div class="mb-2 text-sm font-medium">
            {{ t('admin.globalControlConfig.fields.iconSectionTitle') }}
          </div>
          <a-form
            :model="{ desktop_icon_url: desktopIconUrl, app_icon_url: appIconUrl }"
            layout="vertical"
          >
            <a-form-item
              :label="t('admin.globalControlConfig.fields.desktopIconUrl')"
              field="desktop_icon_url"
            >
              <a-input
                v-model="desktopIconUrl"
                :placeholder="t('admin.globalControlConfig.fields.iconUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
            <a-form-item
              :label="t('admin.globalControlConfig.fields.appIconUrl')"
              field="app_icon_url"
            >
              <a-input
                v-model="appIconUrl"
                :placeholder="t('admin.globalControlConfig.fields.iconUrlPlaceholder')"
                allow-clear
              />
            </a-form-item>
          </a-form>
          <p class="hint-text">{{ t('admin.globalControlConfig.fields.iconHint') }}</p>
          <div v-if="desktopIconUrl || appIconUrl" class="mt-2 flex items-center gap-4">
            <div v-if="desktopIconUrl" class="flex flex-col items-center gap-1">
              <img :src="desktopIconUrl" class="h-10 w-10 rounded" alt="" />
              <span class="text-xs text-gray-500">
                {{ t('admin.globalControlConfig.fields.desktopIconUrl') }}
              </span>
            </div>
            <div v-if="appIconUrl" class="flex flex-col items-center gap-1">
              <img :src="appIconUrl" class="h-10 w-10 rounded" alt="" />
              <span class="text-xs text-gray-500">
                {{ t('admin.globalControlConfig.fields.appIconUrl') }}
              </span>
            </div>
          </div>

          <div class="mt-2 flex items-center gap-2">
            <a-button size="small" :loading="checkingUpdate" @click="handleCheckUpdate">
              {{ t('admin.globalControlConfig.fields.checkUpdate') }}
            </a-button>
            <span
              v-if="updateCheckResult && updateCheckResult.ok && updateCheckResult.latest_version"
              class="text-xs text-gray-500"
            >
              {{
                t('admin.globalControlConfig.fields.updateLatestVersion', {
                  version: updateCheckResult.latest_version,
                })
              }}
            </span>
            <span v-else-if="updateCheckResult && updateCheckResult.ok" class="text-xs text-amber-500">
              {{ t('admin.globalControlConfig.fields.updateNoVersion') }}
            </span>
            <span v-else-if="updateCheckResult && !updateCheckResult.ok" class="text-xs text-red-500">
              {{ updateCheckResult.detail || t('admin.globalControlConfig.fields.updateCheckFailed') }}
            </span>
          </div>

          <div
            v-if="updateCheckResult && updateCheckResult.ok"
            class="mt-2 rounded border px-2 py-1.5 text-xs"
          >
            <div v-if="updateCheckResult.release_date" class="text-gray-500">
              {{
                t('admin.globalControlConfig.fields.updatePublishedAt', {
                  date: updateCheckResult.release_date,
                })
              }}
            </div>
            <div class="mt-1 font-medium">{{ t('admin.globalControlConfig.fields.updateNotes') }}</div>
            <div v-if="updateCheckResult.release_notes" class="mt-1 whitespace-pre-wrap leading-relaxed">
              {{ updateCheckResult.release_notes }}
            </div>
            <div v-else class="mt-1 text-gray-400">
              {{ t('admin.globalControlConfig.fields.updateNotesEmpty') }}
            </div>
          </div>
        </section>
      </div>
      <div class="action-row">
        <a-button type="primary" :loading="saving" @click="handleSave">
          {{ t('admin.globalControlConfig.save') }}
        </a-button>
      </div>
    </a-spin>
  </AdminGroupedShell>
</template>

<style scoped>
/* 两栏：左侧分区导航（sticky）+ 右侧内容。全部走主题 token，暗色主题不刺眼。 */
.gcfg-kicker {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 11px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
}

.gcfg-desc {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 12.5px;
}

.config-card {
  padding: 16px;
  border: 1px solid var(--aicss-border);
  border-radius: 14px;
  background: var(--aicss-surface);
}

.config-card--wide {
  grid-column: 1 / -1;
}

.config-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 12px;
}

.card-header h3 {
  margin: 0;
  color: var(--aicss-text);
  font-size: 14px;
}

.card-header p {
  margin-top: 4px;
  color: var(--aicss-muted);
  font-size: 12px;
  line-height: 1.65;
}

.config-card :deep(.arco-form) {
  margin-top: 10px;
}

.config-card :deep(.arco-form-item) {
  margin-bottom: 8px;
}

.hint-text {
  margin-top: 6px;
  color: var(--aicss-muted);
  font-size: 12px;
}

.action-row {
  display: flex;
  align-items: center;
  gap: 12px;
  justify-content: flex-end;
}
</style>
