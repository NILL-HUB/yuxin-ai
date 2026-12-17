import { QueueEvent } from '@/shared/config'
import type { BillingUsageEvent } from '@/shared/models/billing-metering'
import type { RoutingDecision } from '@/shared/models/orchestration'
import type { ToolConfirmationPrompt } from '@/shared/models/tool-confirmation'
export type { ToolConfirmationPrompt }
import type { MemoryConfirmationPrompt } from '@/shared/models/memory-confirmation'
export type { MemoryConfirmationPrompt }
import { normalizeMemoryClarifyPrompt, type MemoryClarifyPrompt } from '@/shared/models/memory-clarify'
import { normalizeMemoryConfirmationPrompt } from '@/shared/models/memory-confirmation'
import {
  buildChatOutputParts,
  extractArtifactsFromToolObservation,
  extractInlineImageUrls,
  mergeChatArtifacts,
} from './chat-output'
import { consumeWorkbenchDeclaration } from './workbench'

/**
 * 工具产物 → 图片标签。
 *
 * 历史缺陷：任何 tool observation 里的图片 URL 都会被当成「生成图片」，
 * 导致 execute_code 返回的网页 HTML 里 og:image 被误挂成 AI 生成图。
 * 只有真正产出图片的工具才扫描 observation：
 * - computer_action：屏幕截图；
 * - 图片生成/编辑工具：生成图片。
 * 其他工具（浏览器抓取、沙箱代码、终端）不扫描，避免把网页素材当产物。
 */
const imageLabelForTool = (toolName: string): string => {
  const name = String(toolName || '').split('__').pop()?.trim().toLowerCase() || ''
  if (!name) return ''
  if (name === 'computer_action') return '屏幕截图'
  if (
    name.includes('text_to_image')
    || name.includes('image_edit')
    || name.includes('gpt_image')
    || name.includes('kolors')
    || (name.includes('image') && (name.includes('generate') || name.includes('generation')))
  ) {
    return '生成图片'
  }
  return ''
}

type StreamEventData = {
  id?: string
  /** 错误帧的说明文本（部分事件用 error，历史数据也有 errors） */
  error?: string
  message_id?: string
  task_id?: string
  conversation_id?: string
  event?: string
  thought?: string
  answer?: string
  observation?: string
  tool?: string
  tool_input?: unknown
  latency?: number
  total_token_count?: number
  aggregate_latency?: number
  aggregate_total_token_count?: number
  reason?: string
  message?: string
  estimated_steps?: number
  risk_level?: string
  spent_credits?: number
  target_system?: string
  target_environment?: string
  impact_scope?: string
  rollback_strategy?: string
  audit_hint?: string
  confirmation_id?: string
  confirmation_status?: string
  execution_summary?: string
  grantable?: boolean
  candidate_id?: string
  content?: string
  confidence?: number
  occurrences?: number
  status?: string
  // 子任务协议事件（subtask_*）：仅协议面保留，用户面进度由 tool_input.progress 承载
  agent_id?: string
  answer_preview?: string
  errors?: string[]
  // 结果合成元数据（agent_message 事件附加）
  summary?: string
  visible_sources?: unknown[]
  user_warnings?: string[]
}

export type StreamEventResponse = {
  event?: string
  data?: StreamEventData
}

export type ChatThought = {
  id: string
  position: number
  event: string
  thought: string
  observation: string
  tool: string
  tool_input: Record<string, unknown>
  latency: number
  created_at: number
}

/** 用户面任务进度载荷（agent_progress 事件的 tool_input.progress）。
 *
 * 由后端 `internal/core/agent/user_progress.py` 单点构造：口语化步骤清单、
 * 智能体卡片 roster 与实时明细、工具中文名与状态，均走这一份契约。 */
export type TaskProgressPayload = {
  stage: string
  status: string
  event_id?: string
  /** Work Log 行契约：稳定行 id / 所属轮次 / 行类型（后端统一补齐） */
  row_id?: string
  turn_id?: string
  row_kind?: string
  tool_label?: string
  agent_id?: string
  agent_name?: string
  steps?: Array<{ text?: string, status?: string }>
  agents?: Array<{ id?: string, name?: string, order?: number }>
  reason?: string
  text?: string
  duration_ms?: number
  /** 一句用户可读的结果摘要（如「命令执行完成」「找到 3 条结果」） */
  summary?: string
  /** 补充说明（长文本，默认折叠/技术面） */
  detail?: string
  /** 工具类别：terminal | sandbox | search | file | tool（决定用哪张卡片渲染） */
  tool_kind?: string
  /** 终端命令 / 沙箱代码（有界预览，敏感片段已打码） */
  command?: string
  /** 命令工作目录 */
  cwd?: string
  /** 终端 Shell（gitbash / cmd） */
  shell?: string
  /** 进程退出码（0 表示成功） */
  exit_code?: number
  /** stdout/stderr 末尾预览（有界：最多 20 行 / 2000 字符） */
  output_preview?: string
  /** 合并输出总行数（预览被截断时用于提示） */
  output_lines?: number
  /** 输出是否被截断（仅显示末尾预览） */
  output_truncated?: boolean
  /** 设备长任务已超出软预算（只提示，不终止） */
  over_budget?: boolean
  /** 同一批工具（同一个 AI 消息里的多个 tool_calls）的稳定分组键 */
  parallel_group?: string
  /** 本工具在该批中的序号（从 1 开始） */
  parallel_index?: number
  /** 该批工具总数（>1 时前端显示「同批 i/N」） */
  parallel_total?: number
  /** 增量帧（长命令 stdout/stderr 中间态）：只服务实时展示，不落库 */
  partial?: boolean
  /** 后台任务（background=true 启动）：卡片显示徽标，运行中可停止 */
  background?: boolean
  /** 后台任务 id（查询/终止用） */
  task_id?: string
  /** 工具声明的「需要用户当场做的动作」（如平台登录扫码）→ 对话内渲染成可点击卡片 */
  user_action?: {
    type?: string
    platform?: string
    platform_name?: string
    question?: string
    options?: string[]
    allow_free_text?: boolean
  }
  /** 工具声明的「可视化作业面」（如出片草稿）→ 打开右侧工作台对应作业面 */
  workbench?: {
    type?: string
    id?: string
    title?: string
    url?: string
    name?: string
    extension?: string
    document_id?: string
    /** 浏览器作业面：会话绑定的桌面设备 */
    device_id?: string
  }
  /** 工具声明的「磁盘作业面板」（清理 / 软件搬家 / 磁盘整理）→ 对话内渲染现状 + 操作卡 */
  disk_card?: DiskCardPayload
  /** 用户面「活人感」叙述：思考/记忆/计划/执行/汇报 的结构化事实，前端按语言模板口语化 */
  narration?: {
    kind?: string
    status?: string
    tool_label?: string
    summary?: string
    steps?: string[]
    memory_items?: string[]
    agent_name?: string
    agent_count?: number
    agent_names?: string[]
    text?: string
    /** ask 叙述的来源：tool=高风险工具确认；memory=机密记忆读取确认 */
    ask_kind?: string
    count?: number
    /** 异步摘要的单调版本号：只接受更高版本，避免旧摘要覆盖新摘要 */
    revision?: number
    /** 叙述来源：model / template / async_summary */
    source?: string
    /** ask_kind=clarify 时的提问与选项 */
    question?: string
    options?: string[]
  }
}

/** 磁盘卡的一行（清理分类 / 搬家候选程序 / 卷 / 记录，按 kind 取用不同字段）。 */
export type DiskCardItem = {
  id?: string
  label?: string
  description?: string
  risk?: string
  report_only?: boolean
  size_bytes?: number
  files?: number
  selected?: boolean
  // mover 专用
  name?: string
  install_dir?: string
  link_state?: string
  running?: number
  movable?: boolean
  reason?: string
}

export type DiskCardDrive = {
  drive?: string
  free_bytes?: number
  total_bytes?: number
  is_system_drive?: boolean
  filesystem?: string
}

export type DiskCardRun = {
  drive?: string
  mode?: string
  started_at?: number
  duration_seconds?: number
  ok?: boolean
  fragmentation_percent?: number | null
}

export type DiskCardMove = {
  id?: string
  name?: string
  src?: string
  dst?: string
  size_bytes?: number
  status?: string
  link_state?: string
}

/** 磁盘作业卡载荷（后端工具声明 → 进度载荷 → 本类型 → ChatDiskToolCard 渲染）。 */
export type DiskCardPayload = {
  kind?: 'cleanup' | 'mover' | 'defrag' | string
  op?: string
  items?: DiskCardItem[]
  rejected?: Array<{ name?: string; reason?: string }>
  moves?: DiskCardMove[]
  drives?: DiskCardDrive[]
  volumes?: DiskCardDrive[]
  runs?: DiskCardRun[]
  total_bytes?: number
  total_files?: number
  free_bytes_before?: number
  free_bytes_after?: number
  result?: Record<string, unknown>
  source_drive?: string
  drive?: string
  mode?: string
  media_type?: string
  recommendation?: string
  fragmentation_percent?: number | null
  duration_seconds?: number
  volume?: { total_bytes?: number; free_bytes?: number; filesystem?: string }
  is_admin?: boolean
  needs_admin?: boolean
}

/** 从 thought 中解析用户面进度载荷（非进度事件返回 null）。 */
export const parseTaskProgressPayload = (
  thought: { event?: unknown, tool_input?: unknown },
): TaskProgressPayload | null => {
  if (String(thought.event ?? '') !== QueueEvent.agentProgress) {
    return null
  }
  const toolInput = (
    thought.tool_input && typeof thought.tool_input === 'object'
      ? thought.tool_input
      : {}
  ) as Record<string, unknown>
  const progress = toolInput.progress
  if (!progress || typeof progress !== 'object' || Array.isArray(progress)) {
    return null
  }
  return progress as TaskProgressPayload
}

// 多智能体结果合成元数据（agent_message 事件附加字段）
export type SynthesisMeta = {
  summary: string
  confidence: number
  visible_sources: unknown[]
  user_warnings: string[]
}

export type StreamMessage = {
  id: string
  conversation_id: string
  answer: string
  answer_parts: unknown[]
  artifacts: unknown[]
  latency: number
  total_token_count: number
  agent_thoughts: ChatThought[]
  /** 消息终态：normal / stop / timeout / error（历史消息用于还原进度卡终态） */
  status?: string
  stopped?: boolean
}

export type MessageFeedbackEcho = {
  score?: number | null
  rating?: string
  reason?: string
  comment?: string
}

export type RenderableStreamMessage = StreamMessage & {
  render_id: string
  query?: string
  // 当前账号对该条消息的评价（历史消息回显评价卡片）
  feedback?: MessageFeedbackEcho | null
}

export type StreamState = {
  position: number
  message_id: string
  task_id: string
  conversation_id: string
  billingEvents: BillingUsageEvent[]
  routingDecision?: RoutingDecision | null
  orchestratorReject?: { reason: string; message: string } | null
  toolConfirmationPrompt?: ToolConfirmationPrompt | null
  // 机密记忆读取确认（memory_confirmation_required 事件，随流开始时到达）
  memoryConfirmationPrompt?: MemoryConfirmationPrompt | null
  // 模糊提问澄清（memory_clarify_required 事件）：A/B 候选 + 自定义入口
  clarifyPrompt?: MemoryClarifyPrompt | null
  // 结果合成元数据（agent_message 事件附加）
  synthesisMeta?: SynthesisMeta | null
  // error 事件的兜底文案：不直接写 message.answer（后端在余额拦截等场景会紧接着补发
  // agent_message 正文，直接写会与正文叠加成两遍）；流结束时若正文仍为空才回填。
  errorFallback?: string
  // 附件处理说明（attachment_notes 事件）：后端说明附件被怎样处理
  // （分层摘要 / 部分页识别失败 / 解析整体失败）。2026-12-05 补——
  // 此前前端零消费，用户看不到任何降级说明（文档明令禁止「静默跳过」）。
  attachmentNotes?: string[]
  // 定时任务建议（schedule_suggestion 事件）：后端在重复任务检测命中时下发。
  // 2026-12-05 补——此前只有 PC 在自己的 onStreamEvent 里拦截，其他端落入
  // 兜底 thought 但无渲染白名单，用户看不到。
  scheduleSuggestion?: Record<string, unknown> | null
}

export type StreamApplyResult = {
  state: StreamState
  didUpdate: boolean
}

let streamRenderIdSequence = 0

export const createChatRenderId = (scope: string = 'chat') => {
  streamRenderIdSequence += 1
  return `${scope}-${streamRenderIdSequence}`
}

export const withChatRenderId = <T extends { id?: string; render_id?: string }>(
  message: T,
  scope: string = 'chat',
): T & { render_id: string } => {
  const renderId = String(message.render_id ?? '').trim() || String(message.id ?? '').trim() || createChatRenderId(scope)
  return {
    ...message,
    render_id: renderId,
  }
}

export const withChatRenderIds = <T extends { id?: string; render_id?: string }>(
  messages: T[],
  scope: string = 'chat',
): Array<T & { render_id: string }> => {
  return messages.map((message) => withChatRenderId(message, scope))
}

export const mergeChatHistoryMessages = <T extends { id?: string; render_id?: string }>(
  messages: T[],
  scope: string = 'chat',
): Array<T & { render_id: string }> => {
  const merged: Array<T & { render_id: string }> = []
  const seenKeys = new Set<string>()

  for (const message of messages) {
    const normalizedId = String(message.id ?? '').trim()
    const normalizedRenderId = String(message.render_id ?? '').trim()
    const identityKey = normalizedId || normalizedRenderId
    if (identityKey && seenKeys.has(identityKey)) {
      continue
    }

    if (identityKey) {
      seenKeys.add(identityKey)
    }

    merged.push({
      ...message,
      render_id: normalizedRenderId || normalizedId || createChatRenderId(scope),
    })
  }

  return merged
}

const toPositiveNumber = (value: unknown) => {
  const normalized = Number(value)
  return Number.isFinite(normalized) && normalized > 0 ? normalized : 0
}

const toNonNegativeNumber = (value: unknown) => {
  const normalized = Number(value)
  return Number.isFinite(normalized) && normalized >= 0 ? normalized : 0
}

const normalizeToolInput = (value: unknown): Record<string, unknown> => {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return {}
  }
  return value as Record<string, unknown>
}

const extractConfirmationId = (text: unknown): string => {
  const match = String(text ?? '').match(/确认ID:\s*([0-9a-fA-F-]{36})/)
  return match?.[1] ?? ''
}

// 事件名解析：payload 内 event 优先（历史回放/App 链路自带），否则用 SSE 事件行的名字
// （单/多智能体执行器的 payload 不含 event 字段）。统一在此解析，避免实时流与刷新后
// 行为不一致——按 event 过滤的渲染（深度轨迹 / 产物 / 任务进度）依赖它。
const resolveThoughtEvent = (data: StreamEventData, eventName?: string): string =>
  String(data.event ?? eventName ?? '')

const buildThought = (
  data: StreamEventData,
  position: number,
  eventName?: string,
): ChatThought => {
  return {
    id: String(data.id ?? ''),
    position,
    event: resolveThoughtEvent(data, eventName),
    thought: String(data.thought ?? ''),
    observation: String(data.observation ?? ''),
    tool: String(data.tool ?? ''),
    tool_input: normalizeToolInput(data.tool_input),
    latency: toPositiveNumber(data.latency),
    created_at: 0,
  }
}

const upsertThought = (
  thoughts: ChatThought[],
  data: StreamEventData,
  nextState: StreamState,
  options: { appendThought: boolean, eventName?: string },
) => {
  const { appendThought, eventName } = options
  const eventId = String(data.id ?? '')
  const event = resolveThoughtEvent(data, eventName)

  // 修复 ID 覆盖：如果 id 为空，直接 push 新 thought，避免 findIndex 匹配到空 id 的条目导致覆盖
  if (!eventId) {
    nextState.position += 1
    thoughts.push(buildThought(data, nextState.position, eventName))
    return
  }

  const thoughtIdx = thoughts.findIndex((item) => item.id === eventId && item.event === event)

  if (thoughtIdx === -1) {
    nextState.position += 1
    thoughts.push(buildThought(data, nextState.position, eventName))
    return
  }

  const previous = thoughts[thoughtIdx]
  thoughts[thoughtIdx] = {
    ...previous,
    ...buildThought(data, previous.position, eventName),
    thought: appendThought
      ? `${previous.thought}${String(data.thought ?? '')}`
      : String(data.thought ?? previous.thought ?? ''),
    observation: String(data.observation ?? previous.observation ?? ''),
    tool: String(data.tool ?? previous.tool ?? ''),
    tool_input: normalizeToolInput(data.tool_input ?? previous.tool_input),
    latency: toPositiveNumber(data.latency) || previous.latency,
  }
}

const appendAskNarration = (
  thoughts: ChatThought[],
  nextState: StreamState,
  key: string,
  narration: Record<string, unknown>,
) => {
  const id = `ask:${key}`
  const eventId = id
  const progress = {
    stage: 'ask',
    status: 'pending',
    event_id: eventId,
    row_id: eventId,
    row_kind: 'ask',
    narration: { kind: 'ask', status: 'pending', ...narration },
  }
  const existing = thoughts.find(
    (item) => item.id === id && item.event === QueueEvent.agentProgress,
  )
  if (existing) {
    existing.tool_input = { progress }
    return
  }
  nextState.position += 1
  thoughts.push({
    id,
    position: nextState.position,
    event: QueueEvent.agentProgress,
    thought: '',
    observation: '',
    tool: '',
    tool_input: { progress },
    latency: 0,
    created_at: 0,
  })
}

export const applyChatStreamEvent = (
  message: StreamMessage,
  eventResponse: StreamEventResponse,
  currentState: StreamState,
): StreamApplyResult => {
  const event = String(eventResponse?.event ?? '')
  const data = eventResponse?.data ?? {}
  const nextState: StreamState = { ...currentState }

  if (nextState.message_id === '' && data.message_id) {
    // 停止接口 POST /assistant-agent/chat/<task_id>/stop 的 task_id 即 message.id；
    // 服务端流开始帧显式下发 task_id，这里再做一层防御性回退（不是替代首帧契约）。
    nextState.task_id = String(data.task_id || data.message_id)
    nextState.message_id = String(data.message_id)
    nextState.conversation_id = String(data.conversation_id ?? '')
    message.id = nextState.message_id
    message.conversation_id = nextState.conversation_id
  }

  // 会话 id 早于 message_id 就绪：新会话一创建，服务端就补发合成 ping 带上
  // conversation_id（规划阶段可能持续几十秒）。这里独立采纳，任务胶囊/「工作中」
  // 状态与会话定位立刻有目标，不必等 agent_start。
  if (!nextState.conversation_id && data.conversation_id) {
    nextState.conversation_id = String(data.conversation_id)
    message.conversation_id = nextState.conversation_id
  }

  if (event === '' || event === QueueEvent.ping) {
    return { state: nextState, didUpdate: false }
  }

  if (event === QueueEvent.agentStart) {
    // 流开始帧：只用于把停止句柄（task_id）交给前端，静默消费，
    // 不产生思考条目 / 进度卡片（上面的 id 采纳逻辑已执行）。
    return { state: nextState, didUpdate: false }
  }

  const thoughts = message.agent_thoughts
  let shouldRefreshOutputParts = false

  if (event === QueueEvent.agentMessage) {
    // 只有当 payload 携带 thought 内容时才创建/更新 thought 条目
    // 真流式 token 事件只有 answer 字段，没有 thought，不应创建空 thought
    if (data.thought) {
      upsertThought(thoughts, data, nextState, { appendThought: true, eventName: event })
    }
    // 后端 AGENT_MESSAGE 事件 payload 使用 'answer' 字段（新契约，所有执行器遵循）
    // 旧测试 / 历史数据可能使用 'thought' 字段，两者兼容：优先 answer，回退 thought
    const answerChunk = String(data.answer ?? data.thought ?? '')
    const duplicatedErrorEcho = (
      answerChunk !== ''
      && nextState.errorFallback === answerChunk
      && message.answer === nextState.errorFallback
    )
    if (!duplicatedErrorEcho) {
      message.answer += answerChunk
    }
    // 多智能体合成元数据：summary / confidence / visible_sources / user_warnings
    // 仅 MultiAgentExecutor 在多结果合成时会附加这些字段
    const hasSynthesisMeta = Boolean(
      data.summary || data.user_warnings?.length || data.visible_sources?.length,
    )
    if (hasSynthesisMeta) {
      nextState.synthesisMeta = {
        summary: String(data.summary ?? ''),
        confidence: Number(data.confidence ?? 0) || 0,
        visible_sources: Array.isArray(data.visible_sources) ? data.visible_sources : [],
        user_warnings: Array.isArray(data.user_warnings) ? data.user_warnings : [],
      }
    }
    shouldRefreshOutputParts = true
  } else if (event === QueueEvent.agentAction) {
    upsertThought(thoughts, data, nextState, { appendThought: false, eventName: event })
    // os_file_task 已移出高风险名单（写前快照兜底、免确认），此分支仅为历史确认卡片回填保留
    if (nextState.toolConfirmationPrompt && data.tool === 'os_file_task' && data.observation) {
      nextState.toolConfirmationPrompt.execution_summary = String(data.observation)
    }
    const observation = String(data.observation ?? '')
    const existingUrls = mergeChatArtifacts([], message.artifacts)
      .map(artifact => String(artifact.url || '').trim())
    const inlineImageLabel = imageLabelForTool(String(data.tool || ''))
    const inlineImageUrls = inlineImageLabel
      ? extractInlineImageUrls(observation, existingUrls)
      : []
    if (inlineImageUrls.length > 0) {
      const extractedArtifacts = inlineImageUrls.map((url, index) => ({
        name: inlineImageUrls.length === 1
          ? inlineImageLabel
          : `${inlineImageLabel} ${index + 1}`,
        url,
      }))
      message.artifacts = mergeChatArtifacts(message.artifacts, extractedArtifacts)
      shouldRefreshOutputParts = true
    }
    // 同步就绪的产物：产物地址在工具返回体里（本机渲染的成片、沙箱代码执行
    // 生成的文件等），直接抽出来挂到消息上，用户无需等待回填即可看到。
    const toolArtifacts = extractArtifactsFromToolObservation(observation)
    if (toolArtifacts.length > 0) {
      message.artifacts = mergeChatArtifacts(message.artifacts, toolArtifacts)
      shouldRefreshOutputParts = true
    }
  } else if (event === QueueEvent.agentProgress) {
    // 用户面任务进度：与 agent_action 同 event_id 原地更新（running → success/error），
    // 不追加新条目，避免同一步骤在时间线里出现两行
    upsertThought(thoughts, data, nextState, { appendThought: false, eventName: event })
    // 工具声明的「可视化作业面」（如出片草稿）→ 打开右侧工作台（终态 + 同作业面幂等）
    const progressPayload = parseTaskProgressPayload({ event, tool_input: data.tool_input })
    if (progressPayload?.workbench) {
      // 带上本轮流所属会话：用户流式中切走时，旧会话的作业面不会弹到新会话
      consumeWorkbenchDeclaration(
        progressPayload.workbench,
        progressPayload.status,
        nextState.conversation_id,
      )
    }
  } else if (event === QueueEvent.deepThinking) {
    upsertThought(thoughts, data, nextState, { appendThought: true, eventName: event })
  } else if (
    event === QueueEvent.deepStep ||
    event === QueueEvent.deepComplete
  ) {
    upsertThought(thoughts, data, nextState, { appendThought: false, eventName: event })
  } else if (event === QueueEvent.deepArtifactCreated) {
    upsertThought(thoughts, data, nextState, { appendThought: false, eventName: event })
    const toolInput = (data.tool_input && typeof data.tool_input === 'object')
      ? data.tool_input as Record<string, unknown>
      : {}
    message.artifacts = mergeChatArtifacts(message.artifacts, [toolInput.artifact || null])
    shouldRefreshOutputParts = true
  } else if (event === QueueEvent.agentEnd) {
    // 纯异常轮次（没有任何正文 chunk）时用 error 兜底文案，避免空白气泡。
    if (!message.answer.trim() && nextState.errorFallback) {
      message.answer = nextState.errorFallback
      shouldRefreshOutputParts = true
      return { state: nextState, didUpdate: true }
    }
    return { state: nextState, didUpdate: false }
  } else if (event === QueueEvent.agentThought) {
    upsertThought(thoughts, data, nextState, { appendThought: false, eventName: event })
  } else if (event === QueueEvent.error) {
    // 契约字段是 observation（ChatRunService.error_frame / 余额拦截等）；
    // 兼容历史后端只给 message / error 的帧。错误要覆盖残留的半截答案；
    // 同时记录文案，供 agent_message 去重——余额拦截场景后端会紧接着补发
    // 同文案的 agent_message（为保证刷新后可读），不去重会显示两遍
    // （2026-11-20 新号实测）。
    const errorText = String(data.observation ?? data.message ?? data.error ?? '')
    nextState.errorFallback = errorText
    if (errorText) message.answer = errorText
    shouldRefreshOutputParts = true
  } else if (event === QueueEvent.timeout) {
    // 文案优先取**后端下发**的 observation（与 error 分支同口径，后端权威）；
    // 仅在旧版本后端没带文案时才用前端兜底常量。
    // 2026-12-05 审计：此前无论后端有没有文案都硬编码中文，既与 error 分支
    // 不一致，也让这段文案无法随语言切换（chat-stream 是纯 TS 模块，不走 i18n）。
    const timeoutText = String(data.observation ?? data.message ?? '').trim()
    message.answer = timeoutText || '本次执行等待超时，没能拿到结果。可以重试，或把任务拆小一些再试。'
    shouldRefreshOutputParts = true
  } else if (event === QueueEvent.attachmentNotes) {
    // 附件处理说明（2026-12-05 补）：后端在附件被分层摘要 / 部分页识别失败 /
    // 解析整体失败时下发 `{notes: string[]}`。此前前端**零消费**，用户看不到
    // 任何降级说明——`docs/api/conversation-attachments-api.md` 明确要求
    // 「不允许静默跳过」。
    //
    // 同时做两件事：
    // 1. 写进 `nextState.attachmentNotes`（供各端做即时提示）；
    // 2. **追加一条 `agent_thought`**（event=attachment_notes）——复用既有的
    //    消息时间线渲染链，三端自动生效，且刷新后能从历史消息恢复
    //    （后端把该事件随消息一起落库）。
    const rawNotes = (data as { notes?: unknown }).notes
    const notes = Array.isArray(rawNotes)
      ? rawNotes.map((item) => String(item ?? '').trim()).filter(Boolean)
      : []
    if (notes.length > 0) {
      nextState.attachmentNotes = notes
      const eventId = String((data as { id?: unknown }).id || 'attachment_notes')
      const existing = thoughts.find(
        (item) => String(item.id || '') === eventId
          && item.event === QueueEvent.attachmentNotes,
      )
      if (existing) {
        existing.observation = notes.join('\n')
      }
      else {
        nextState.position += 1
        thoughts.push({
          id: eventId,
          position: nextState.position,
          event: QueueEvent.attachmentNotes,
          thought: '',
          observation: notes.join('\n'),
          tool: '',
          tool_input: {},
          latency: 0,
          created_at: 0,
        } as never)
      }
    }
  } else if (
    event === QueueEvent.billingStarted ||
    event === QueueEvent.billingDelta ||
    event === QueueEvent.billingCancelled ||
    event === QueueEvent.billingFinal ||
    event === QueueEvent.billingSummary
  ) {
    nextState.billingEvents = [...nextState.billingEvents, data as unknown as BillingUsageEvent]
    return { state: nextState, didUpdate: true }
  } else if (event === QueueEvent.orchestratorRouting) {
    nextState.routingDecision = data as unknown as RoutingDecision
    return { state: nextState, didUpdate: true }
  } else if (event === QueueEvent.orchestratorReject) {
    nextState.orchestratorReject = {
      reason: String(data?.reason ?? ''),
      message: String(data?.message ?? ''),
    }
    return { state: nextState, didUpdate: true }
  } else if (
    event === QueueEvent.subtaskStarted ||
    event === QueueEvent.subtaskRunning ||
    event === QueueEvent.subtaskCompleted
  ) {
    // 子任务看板事件：用户面进度已统一由 agent_progress 承载（派发卡片 + 卡片内明细），
    // 这些事件只保留在协议面（服务端 /subtasks 实时状态查询仍读它）。
    // 这里显式识别并忽略，避免落到通用分支污染 agent_thoughts。
    return { state: nextState, didUpdate: false }
  } else if (event === QueueEvent.toolConfirmationRequired) {
    nextState.toolConfirmationPrompt = {
      id: String(data.confirmation_id ?? extractConfirmationId(data.observation) ?? ''),
      tool_name: String(data.tool ?? ''),
      risk_level: (String(data.risk_level ?? 'high') as ToolConfirmationPrompt['risk_level']),
      spent_credits: Number(data.spent_credits ?? 0),
      tool_input: normalizeToolInput(data.tool_input),
      status: (String(data.confirmation_status ?? 'pending') as ToolConfirmationPrompt['status']),
      execution_summary: String(data.execution_summary ?? ''),
      grantable: Boolean(data.grantable),
      target_system: String(data.target_system ?? ''),
      target_environment: String(data.target_environment ?? ''),
      impact_scope: String(data.impact_scope ?? ''),
      rollback_strategy: String(data.rollback_strategy ?? ''),
      audit_hint: String(data.audit_hint ?? ''),
    } as ToolConfirmationPrompt
    appendAskNarration(thoughts, nextState, String(nextState.toolConfirmationPrompt?.id || 'tool'), {
      ask_kind: 'tool',
    })
    return { state: nextState, didUpdate: true }
  } else if (event === QueueEvent.memoryClarifyRequired) {
    // 模糊提问澄清：payload 由后端 clarify_payload() 单点定义（reason + options）。
    // 不做 ask_narration：进度区不该为「反问」加一步，卡片本身就是交互入口。
    nextState.clarifyPrompt = normalizeMemoryClarifyPrompt(
      data as unknown as Record<string, unknown>,
    )
    return { state: nextState, didUpdate: true }
  } else if (event === QueueEvent.memoryConfirmationRequired) {
    // 机密记忆确认卡片：payload 由后端 confirmation_payload() 单点定义，
    // 用户端与管理端同形（confirmation_id / items / count）。
    nextState.memoryConfirmationPrompt = normalizeMemoryConfirmationPrompt(
      data as unknown as Record<string, unknown>,
    )
    appendAskNarration(
      thoughts,
      nextState,
      String(nextState.memoryConfirmationPrompt?.confirmation_id || 'memory'),
      {
        ask_kind: 'memory',
        count: Number(nextState.memoryConfirmationPrompt?.count || 0),
      },
    )
    return { state: nextState, didUpdate: true }
  } else if (event === QueueEvent.scheduleSuggestion) {
    // 定时任务建议（2026-12-05 前端审计补）：后端在 `TaskDedupService` 命中时
    // 无条件下发 `{title, schedule, ...}`。
    //
    // 此前这里没有分支 → 落入兜底 `thoughts.push(...)`（下方 else），
    // 而所有渲染白名单都不含 `schedule_suggestion` → **用户完全看不到**
    // 「要不要建定时任务」的建议。PC 之所以能看到，是它在自己的
    // `onStreamEvent` 里单独拦截（HomeView:1915），属单端补丁。
    //
    // 现收进 state 供各端渲染；**不 push thought**（它不是执行步骤，混进
    // 时间线会污染进度卡）。
    nextState.scheduleSuggestion = (data as unknown as Record<string, unknown>) || null
    return { state: nextState, didUpdate: true }
  } else {
    nextState.position += 1
    thoughts.push(buildThought(data, nextState.position, event))
  }

  const normalizedLatency = toPositiveNumber(
    data.aggregate_latency ?? data.latency,
  )
  if (normalizedLatency > 0) {
    message.latency = normalizedLatency
  }

  const normalizedTokenCount = Math.floor(toNonNegativeNumber(
    data.aggregate_total_token_count ?? data.total_token_count,
  ))
  if (normalizedTokenCount > 0) {
    message.total_token_count = normalizedTokenCount
  }

  message.agent_thoughts = thoughts
  if (shouldRefreshOutputParts) {
    message.answer_parts = buildChatOutputParts(message.answer, message.artifacts)
  }
  return { state: nextState, didUpdate: true }
}
