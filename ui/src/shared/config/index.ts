type RuntimeLocation = Pick<Location, 'origin'> | undefined

type SocketEndpoint = {
  path: string
  url: string
}

type EndpointResolution = {
  apiBaseUrl: string
  socketEndpoint: SocketEndpoint
}

const LOCAL_API_ORIGIN = 'http://localhost:5001'
const DEFAULT_API_PROXY_PREFIX = '/api'
const DEFAULT_SOCKET_IO_PATH = '/socket.io'
const INVALID_API_PREFIX_MESSAGE = 'VITE_API_PREFIX must be an absolute http(s) URL or start with "/"'

const trimTrailingSlash = (value: string) => {
  return value.replace(/\/+$/, '')
}

const normalizeBasePath = (pathname: string) => {
  const normalized = pathname.trim()
  if (!normalized || normalized === '/') {
    return ''
  }

  const withLeadingSlash = normalized.startsWith('/') ? normalized : `/${normalized}`
  return withLeadingSlash.replace(/\/+$/, '')
}

const resolveLocationOrigin = (loc: RuntimeLocation = globalThis.location) => {
  const origin = loc?.origin?.trim()
  return origin ? trimTrailingSlash(origin) : ''
}

const resolveConfiguredApiUrl = (value: string, loc: RuntimeLocation = globalThis.location) => {
  const normalized = value.trim()
  if (!normalized) {
    return null
  }

  if (/^https?:\/\//iu.test(normalized)) {
    return new URL(normalized)
  }

  if (normalized.startsWith('/')) {
    const origin = resolveLocationOrigin(loc)
    if (!origin) {
      throw new Error('A relative VITE_API_PREFIX requires window.location.origin')
    }
    return new URL(normalized, origin)
  }

  throw new Error(`${INVALID_API_PREFIX_MESSAGE}. Received: ${normalized}`)
}

const buildSocketPath = (apiPathname: string) => {
  const apiBasePath = normalizeBasePath(apiPathname)
  return apiBasePath ? `${apiBasePath}${DEFAULT_SOCKET_IO_PATH}` : DEFAULT_SOCKET_IO_PATH
}

const buildEndpointResolution = (apiUrl: URL): EndpointResolution => {
  const origin = trimTrailingSlash(apiUrl.origin)
  const apiBasePath = normalizeBasePath(apiUrl.pathname)

  return {
    apiBaseUrl: `${origin}${apiBasePath}`,
    socketEndpoint: {
      url: origin,
      path: buildSocketPath(apiUrl.pathname),
    },
  }
}

type DesktopRuntimeConfig = {
  apiBase?: string
  socketUrl?: string
  socketPath?: string
  /** 桌面环境标识 + 本机设备 id（桌面壳注入；web/手机为空） */
  deviceId?: string
}

/** 本机设备 id（桌面端专属）；web/手机返回空串。

**单一权威**：请求头 X-Device-Id（本地知识库=设备私有可见性）、创建本机库、
对话默认绑定本机设备三处都从这里取值——散落读取会让“桌面环境判定”漂移。
*/
/** 是否运行在桌面客户端（Electron 注入 `__DESKTOP_CONFIG__`）。
 *
 * 所有「仅桌面端可见」的本地能力（本机磁盘、本机目录、设备侧导入）统一用
 * 这一个判断，禁止在页面里各自探测 window/bridge，避免 Web 端漏 gate。
 */
export const isDesktopClient = (): boolean => {
  if (typeof window === 'undefined') return false
  return Boolean(
    (window as unknown as { __DESKTOP_CONFIG__?: unknown }).__DESKTOP_CONFIG__,
  )
}

/** 桌面端当前连接的 API 源（如 `https://yjwai.cn` / `http://127.0.0.1`）。
 *
 * 登录页与设置页据此明确展示「连的是云端还是本机」——同机装生产版与 Dev 版时，
 * 用户看到的账号「不存在」往往是登错了客户端（生产版连云端，账号却注册在本机）。
 * 非桌面端返回空串。
 */
export const getDesktopApiOrigin = (): string => {
  if (typeof window === 'undefined') return ''
  const cfg = (window as unknown as { __DESKTOP_CONFIG__?: DesktopRuntimeConfig })
    .__DESKTOP_CONFIG__
  return String(cfg?.apiOrigin || '').trim()
}

export const getDesktopDeviceId = (): string => {
  if (typeof window === 'undefined') return ''
  const cfg = (window as unknown as { __DESKTOP_CONFIG__?: DesktopRuntimeConfig })
    .__DESKTOP_CONFIG__
  return String(cfg?.deviceId || '').trim()
}

/**
 * 当前设备的稳定标识（所有端统一入口）。
 *
 * 优先级：
 * 1. 桌面端：Electron 注入的 `__DESKTOP_CONFIG__.deviceId`（与设备注册同一 ID）；
 * 2. 移动端/Web：localStorage 持久化的随机 UUID（首次访问生成一次）。
 *
 * 用途（服务端据此做登录会话隔离）：
 * - 同一台机器开多个标签页 → 同一 device_id → 共用同一 token，**并行任务不受影响**；
 * - 家里电脑 / 公司电脑 → 不同 device_id → 各自独立会话，**互不顶掉**。
 *
 * 为什么不按 IP：同一 NAT 下（公司/家里多台机器）IP 相同，无法区分；IP 变化
 * （手机切网）又会误判为新设备。设备标识必须落在浏览器侧持久化。
 */
const WEB_DEVICE_ID_STORAGE_KEY = 'yujianwo-web-device-id'

export const getStableDeviceId = (): string => {
  // 桌面端优先用 Electron 注入的 ID（与 desktop_device 表一致）
  const desktopId = getDesktopDeviceId()
  if (desktopId) return desktopId
  if (typeof window === 'undefined' || !window.localStorage) return ''
  try {
    const cached = String(
      window.localStorage.getItem(WEB_DEVICE_ID_STORAGE_KEY) || '',
    ).trim()
    if (cached) return cached
    // 生成随机 UUID（crypto.randomUUID 在安全的 https 环境可用；
    // 非 https 的本地调试退化为时间戳+随机串，仍保证同机稳定）
    const generated =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
    window.localStorage.setItem(WEB_DEVICE_ID_STORAGE_KEY, generated)
    return generated
  } catch {
    // localStorage 不可用（隐私模式/被禁用）→ 返回空，服务端退化为按 client_type 隔离
    return ''
  }
}

const resolveDesktopOverride = (): DesktopRuntimeConfig | null => {
  if (typeof window === 'undefined') return null
  const cfg = (window as unknown as { __DESKTOP_CONFIG__?: DesktopRuntimeConfig }).__DESKTOP_CONFIG__
  if (!cfg?.apiBase) return null
  return cfg
}

export function resolveEndpointResolution(
  loc: RuntimeLocation = globalThis.location,
): EndpointResolution {
  const desktop = resolveDesktopOverride()
  if (desktop?.apiBase) {
    let apiUrl: URL
    try {
      apiUrl = new URL(desktop.apiBase)
    } catch {
      apiUrl = new URL(desktop.apiBase, 'https://invalid.invalid')
    }
    const socketPath = desktop.socketPath || '/api/socket.io'
    const socketUrl = desktop.socketUrl || apiUrl.origin
    return {
      apiBaseUrl: desktop.apiBase,
      socketEndpoint: { url: socketUrl, path: socketPath },
    }
  }

  const envPrefix = String(import.meta.env.VITE_API_PREFIX || '').trim()
  const resolvedConfiguredUrl = resolveConfiguredApiUrl(envPrefix, loc)
  if (resolvedConfiguredUrl) {
    return buildEndpointResolution(resolvedConfiguredUrl)
  }

  const origin = resolveLocationOrigin(loc)
  if (origin) {
    return {
      apiBaseUrl: `${origin}${DEFAULT_API_PROXY_PREFIX}`,
      socketEndpoint: {
        url: origin,
        path: `${DEFAULT_API_PROXY_PREFIX}${DEFAULT_SOCKET_IO_PATH}`,
      },
    }
  }

  return {
    apiBaseUrl: LOCAL_API_ORIGIN,
    socketEndpoint: {
      url: LOCAL_API_ORIGIN,
      path: DEFAULT_SOCKET_IO_PATH,
    },
  }
}

/**
 * 智能获取 API 前缀
 * 优先级:
 * 1. 环境变量 VITE_API_PREFIX (如果配置了)
 * 2. 当前域名 + /api (通过 Nginx / Vite 代理)
 * 3. 兜底 localhost (开发环境)
 */
export function resolveApiPrefix(loc: RuntimeLocation = globalThis.location): string {
  return resolveEndpointResolution(loc).apiBaseUrl
}

export function resolveSocketEndpoint(loc: RuntimeLocation = globalThis.location): SocketEndpoint {
  return resolveEndpointResolution(loc).socketEndpoint
}

// api请求接口前缀
export const apiPrefix: string = resolveApiPrefix()
export const socketEndpoint: SocketEndpoint = resolveSocketEndpoint()
export const socketConnectionUrl = socketEndpoint.url
export const socketPath = socketEndpoint.path


// 业务状态码
export const httpCode = {
  success: 'success',
  fail: 'fail',
  notFound: 'not_found',
  unauthorized: 'unauthorized',
  forbidden: 'forbidden',
  validateError: 'validate_error',
}

// 类型字符串与中文映射
export const typeMap: { [key: string]: string } = {
  str: '字符串',
  int: '整型',
  float: '浮点型',
  bool: '布尔值',
}

// 智能体事件类型
export const QueueEvent = {
  longTermMemoryRecall: 'long_term_memory_recall',
  agentThought: 'agent_thought',
  agentMessage: 'agent_message',
  agentAction: 'agent_action',
  // 流开始帧：只下发停止句柄（task_id/message_id/conversation_id），前端静默消费
  agentStart: 'agent_start',
  // 用户面任务进度（口语化步骤 / 智能体卡片实时明细）；载荷在 tool_input.progress
  agentProgress: 'agent_progress',
  datasetRetrieval: 'dataset_retrieval',
  deepThinking: 'deep_thinking',       // 深度思考规划事件
  deepStep: 'deep_step',
  deepComplete: 'deep_complete',
  deepArtifactCreated: 'deep_artifact_created',
  agentEnd: 'agent_end',
  stop: 'stop',
  error: 'error',
  timeout: 'timeout',
  ping: 'ping',
  billingStarted: 'billing_started',
  billingDelta: 'billing_delta',
  billingSummary: 'billing_summary',
  billingCancelled: 'billing_cancelled',
  billingFinal: 'billing_final',
  orchestratorRouting: 'orchestrator_routing',
  orchestratorReject: 'orchestrator_reject',
  subtaskStarted: 'subtask_started',
  subtaskRunning: 'subtask_running',
  subtaskCompleted: 'subtask_completed',
  toolConfirmationRequired: 'tool_confirmation_required',
  memoryConfirmationRequired: 'memory_confirmation_required',
  memoryClarifyRequired: 'memory_clarify_required',
  scheduleSuggestion: 'schedule_suggestion',
  // 附件处理说明（2026-12-05 补）：后端 `assistant_agent_service` 在附件被
  // 分层摘要 / 部分页识别失败 / 解析整体失败时下发 `{notes: string[]}`。
  // 此前前端**零消费** → 用户看不到任何降级说明，正是文档
  // `docs/api/conversation-attachments-api.md` 明令禁止的「静默跳过」。
  attachmentNotes: 'attachment_notes',
}
