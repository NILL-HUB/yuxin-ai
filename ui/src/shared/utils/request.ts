import { apiPrefix, httpCode, getStableDeviceId } from '@/shared/config'
import { getActivePinia } from 'pinia'
import router from '@/router'
import { useCredentialStore } from '@/shared/stores/credential'
import {
  clearStoredCredential,
  getCredentialAccessToken,
  getStoredCredential,
  type CredentialLike,
} from '@/shared/utils/auth'
import {
  clearStoredAdminCredential,
  getAdminCredentialAccessToken,
  getStoredAdminCredential,
} from '@/shared/utils/admin-auth'
import { createRequestError, getErrorMessage, isRequestError } from '@/shared/utils/error'
import { isNativeApp } from '@/shared/utils/native-bridge'
import { i18n } from '@/shared/i18n'

const t = i18n.global.t

// 1.超时时间为100s
const TIME_OUT = 100000

type QueryValue = string | number | boolean | null | undefined
type RequestParams = object
type RequestBody = BodyInit | Record<string, unknown> | null

type FetchOptionType = Omit<RequestInit, 'body' | 'headers'> & {
  params?: RequestParams
  headers?: HeadersInit
  body?: RequestBody
}

type ApiResponse<T = unknown> = {
  code: string
  message: string
  data: T
}

type StreamEventPayload<TData = unknown> = {
  event: string
  data: TData
}

type UploadOptions = {
  method?: string
  url?: string
  headers?: Record<string, string>
  data?: Document | XMLHttpRequestBodyInit | null
  onprogress?: NonNullable<XMLHttpRequestUpload['onprogress']>
}

type RequestOptions = RequestInit & {
  params?: RequestParams
  body?: RequestBody
  headers: Headers
}

type UnknownRecord = Record<string, unknown>

const isRecord = (value: unknown): value is UnknownRecord => {
  return typeof value === 'object' && value !== null
}

const isApiResponse = (value: unknown): value is ApiResponse => {
  if (!isRecord(value)) return false
  return (
    typeof value.code === 'string' &&
    typeof value.message === 'string' &&
    Object.prototype.hasOwnProperty.call(value, 'data')
  )
}

const isJsonBodyRecord = (body: unknown): body is Record<string, unknown> => {
  if (!isRecord(body)) return false
  return (
    !(body instanceof FormData) &&
    !(body instanceof Blob) &&
    !(body instanceof URLSearchParams) &&
    !(body instanceof ArrayBuffer) &&
    !ArrayBuffer.isView(body)
  )
}

const createDefaultHeaders = () => {
  return new Headers({
    'Content-Type': 'application/json',
  })
}

const mergeHeaders = (customHeaders?: HeadersInit) => {
  const headers = createDefaultHeaders()
  if (!customHeaders) return headers

  const nextHeaders = new Headers(customHeaders)
  nextHeaders.forEach((value, key) => headers.set(key, value))
  return headers
}

const createBaseFetchOptions = (): RequestOptions => {
  return {
    method: 'GET',
    mode: 'cors',
    credentials: 'include',
    headers: createDefaultHeaders(),
    redirect: 'follow',
  }
}

const appendParamsToUrl = (url: string, params?: RequestParams): string => {
  if (!params) return url
  const query = new URLSearchParams()

  Object.entries(params as Record<string, unknown>).forEach(([key, value]) => {
    if (value === null || value === undefined) return
    if (typeof value === 'object') {
      query.append(key, JSON.stringify(value))
      return
    }
    const scalarValue = value as QueryValue
    query.append(key, String(scalarValue))
  })

  const queryString = query.toString()
  if (!queryString) return url

  return url.includes('?') ? `${url}&${queryString}` : `${url}?${queryString}`
}

const normalizeRequestBody = (body: RequestBody | undefined): BodyInit | null | undefined => {
  if (body === undefined || body === null) return body
  if (isJsonBodyRecord(body)) return JSON.stringify(body)
  return body
}

const normalizeUnknownError = (error: unknown, fallback: string) => {
  if (isRequestError(error)) return error
  return createRequestError({
    message: getErrorMessage(error, fallback),
    cause: error,
  })
}

export const AUTH_REQUIRED_EVENT = 'llmops:auth-required'

type AuthRealm = 'admin' | 'user'

const emitAuthRequired = (redirect: string, realm: AuthRealm) => {
  if (typeof window === 'undefined') return
  window.dispatchEvent(
    new CustomEvent(AUTH_REQUIRED_EVENT, {
      detail: { redirect, realm },
    }),
  )
}

const handleUnauthorized = (
  clearCredential: () => void,
  hadToken = true,
  realm: AuthRealm = 'user',
) => {
  // 只有**确实带了 token** 的请求收到 401 才说明凭证失效；无 token 的 401 只是
  // 「尚未登录」，此时清凭证会把桌面端主进程 safeStorage 里的**有效**凭证一并
  // 删掉并吊销本机设备（2026-10-13 实测冷启动竞态：UI 首批请求早于凭证回填）。
  if (hadToken) {
    clearCredential()
  }
  const currentRoute = router.currentRoute.value
  emitAuthRequired(currentRoute.fullPath, realm)
}

const NO_PROMPT_PUBLIC_GET_ROUTE_NAMES = new Set([
  'store-public-apps-list',
  'store-public-apps-preview',
  'openapi-index',
])

const shouldPromptLoginForMethod = (
  method: string | undefined,
  routeName: string,
) => {
  const normalizedMethod = String(method || '').toUpperCase()
  if (normalizedMethod !== 'GET') return true
  return !NO_PROMPT_PUBLIC_GET_ROUTE_NAMES.has(routeName)
}

const buildRequestOptions = (
  fetchOptions: FetchOptionType,
  forceMethod?: string,
): RequestOptions => {
  const headers = mergeHeaders(fetchOptions.headers)
  // 设备标识与 App 类型必须**所有请求**都带（含登录这类还没有 token 的请求）：
  // 服务端创建 account_session 时据此记录 device_id / client_type。只在带 token 的
  // 请求上带会让会话的 device_id 永久为空 → 登录退化为「同类型单会话」，多设备互顶
  // （2026-12-13 实测：桌面端 CORS 预检也不允许该头，两处叠加导致 device_id 恒空）。
  const deviceId = getStableDeviceId()
  if (deviceId) headers.set('X-Device-Id', deviceId)
  // 仅 App（Capacitor 原生壳）显式声明 mobile；Web/桌面不设——
  // 桌面由主进程统一注入 desktop，浏览器由服务端 UA 兜底归 web。
  if (isNativeApp()) headers.set('X-Client-Type', 'mobile')
  const options = Object.assign({}, createBaseFetchOptions(), fetchOptions, {
    headers,
  }) as RequestOptions

  if (forceMethod) {
    options.method = forceMethod
  }

  return options
}

/**
 * 统一 fetch 出口：连接层失败上报给健康探针（单一入口）。
 *
 * 为什么在这里而不是各调用点：HTTP 与 SSE 的失败形态完全一致（`TypeError`），
 * 分散上报会漏掉某条链路；探针本身幂等，重复上报只启动一轮探测。
 */
const fetchWithConnectionReport = async (
  url: string,
  init: RequestInit,
): Promise<Response> => {
  try {
    return await globalThis.fetch(url, init)
  } catch (error) {
    // 动态导入避免 request ↔ watchdog 的循环依赖（watchdog 只依赖 config）
    const { reportIfConnectionError } = await import('@/shared/services/connection-watchdog')
    reportIfConnectionError(error, 'http')
    throw error
  }
}

const resolveApiUrl = (url: string) => {
  return `${apiPrefix}${url.startsWith('/') ? url : `/${url}`}`
}

// 与后端 support.py _USER_API_BLOCKED_PREFIXES 中"仅管理员可用"的 AI 辅助端点保持一致：
// 这些端点仅由 admin 端编排界面调用，需携带 admin JWT 才能放行（用户 JWT 会被 403）。
const ADMIN_AI_API_PATHS = [
  '/ai/optimize-prompt',
  '/ai/chat',
  '/ai/openapi-schema-chat',
  '/ai/mcp-schema-chat',
]

const isAdminApiRequest = (url: string) => {
  return (
    url === '/admin' ||
    url.startsWith('/admin/') ||
    url.startsWith('admin/') ||
    ADMIN_AI_API_PATHS.includes(url)
  )
}

const resolveCredentialContext = (
  url: string,
): {
  accessToken: string
  clearCredential: () => void
} => {
  if (isAdminApiRequest(url)) {
    return {
      accessToken: getAdminCredentialAccessToken(getStoredAdminCredential()),
      clearCredential: clearStoredAdminCredential,
    }
  }

  const activePinia = getActivePinia()
  if (!activePinia) {
    return {
      accessToken: getCredentialAccessToken(getStoredCredential()),
      clearCredential: clearStoredCredential,
    }
  }

  const credentialStore = useCredentialStore(activePinia)
  return {
    accessToken: getCredentialAccessToken(credentialStore.credential as CredentialLike | null),
    clearCredential: () => credentialStore.clear(),
  }
}

// 4.封装基础的fetch请求
const baseFetch = async <T>(url: string, fetchOptions: FetchOptionType): Promise<T> => {
  const options = buildRequestOptions(fetchOptions)
  const { accessToken, clearCredential } = resolveCredentialContext(url)

  if (accessToken) {
    options.headers.set('Authorization', `Bearer ${accessToken}`)
  }

  const method = String(options.method || 'GET').toUpperCase()
  const requestUrl = appendParamsToUrl(resolveApiUrl(url), method === 'GET' ? options.params : undefined)
  const normalizedBody = method === 'GET' ? undefined : normalizeRequestBody(options.body)

  const { params, body, signal: externalSignal, ...rawRequestInit } = options
  void params
  void body

  let isTimeoutAbort = false
  const controller = new AbortController()
  const timeoutId = globalThis.setTimeout(() => {
    isTimeoutAbort = true
    controller.abort()
  }, TIME_OUT)

  const abortListener = () => controller.abort()
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort()
    } else {
      externalSignal.addEventListener('abort', abortListener, { once: true })
    }
  }

  const requestInit: RequestInit = {
    ...rawRequestInit,
    method,
    signal: controller.signal,
  }

  if (normalizedBody !== undefined) {
    requestInit.body = normalizedBody
    if (normalizedBody instanceof FormData) {
      const headers = new Headers(requestInit.headers)
      headers.delete('Content-Type')
      requestInit.headers = headers
    }
  }

  try {
    const response = await fetchWithConnectionReport(requestUrl, requestInit)

    // 优先按文本读取，避免后端返回 HTML（如未注册路由/网关 502 页面）时
    // response.json() 抛出 "Unexpected token '<'" 之类难以排查的底层错误。
    const rawText = await response.text()
    let json: unknown
    try {
      json = rawText ? JSON.parse(rawText) : null
    } catch {
      throw createRequestError({
        message:
          t('common.request.responseNotJson', {
            status: response.status,
            contentType: response.headers.get('Content-Type') || '',
          }) || t('common.request.responseFormatError'),
        status: response.status,
        response: { body: rawText.slice(0, 500) },
        cause: new SyntaxError(rawText.slice(0, 200)),
      })
    }

    if (!isApiResponse(json)) {
      throw createRequestError({
        message: t('common.request.responseFormatError'),
        status: response.status,
        response: json,
      })
    }

    if (json.code === httpCode.success) {
      return json as T
    }

    if (json.code === httpCode.unauthorized) {
      const routeName = String(router.currentRoute.value.name || '')
      if (shouldPromptLoginForMethod(method, routeName)) {
        handleUnauthorized(
          clearCredential,
          Boolean(accessToken),
          isAdminApiRequest(url) ? 'admin' : 'user',
        )
      } else if (accessToken) {
        clearCredential()
      }
      throw createRequestError({
        message: 'unauthorized',
        code: json.code,
        status: response.status,
        response: json,
      })
    }

    if (json.code === httpCode.notFound) {
      // 不自动跳转到 404 页面：API 级 404（如模型不可用、资源不存在）应由调用方处理。
      // 页面级 404（路由不匹配）由 Vue Router catch-all 处理。
      // 自动跳转会导致首页加载时某个 API 404 就把用户踢到错误页，严重影响体验。
      throw createRequestError({
        message: json.message || t('common.request.resourceNotFound'),
        code: json.code,
        status: response.status,
        response: json,
      })
    }

    if (json.code === httpCode.forbidden) {
      throw createRequestError({
        message: json.message || t('common.request.unauthorized'),
        code: json.code,
        status: response.status,
        response: json,
      })
    }

    throw createRequestError({
      message: json.message || t('common.request.requestFailed'),
      code: json.code,
      status: response.status,
      response: json,
    })
  } catch (error: unknown) {
    if (isRequestError(error)) {
      throw error
    }

    if (error instanceof DOMException && error.name === 'AbortError') {
      throw createRequestError({
        message: isTimeoutAbort ? t('common.request.timeout') : t('common.request.requestCancelled'),
        cause: error,
      })
    }

    throw normalizeUnknownError(error, t('common.request.requestFailed'))
  } finally {
    globalThis.clearTimeout(timeoutId)
    externalSignal?.removeEventListener('abort', abortListener)
  }
}

const parseStreamPayload = <TData>(payload: string): TData => {
  return JSON.parse(payload) as TData
}

const handleStream = <TData>(
  response: Response,
  onData: (data: StreamEventPayload<TData>) => void,
): Promise<void> => {
  return new Promise((resolve, reject) => {
    if (!response.ok) {
      reject(
        createRequestError({
          message: t('common.request.networkRequestError'),
          status: response.status,
        }),
      )
      return
    }

    const reader = response.body?.getReader()
    if (!reader) {
      reject(
        createRequestError({
          message: t('common.request.streamNotReadable'),
          status: response.status,
        }),
      )
      return
    }

    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    let event = ''
    let data = ''

    const emitEvent = () => {
      if (event === '' || data === '') return
      const parsedData = parseStreamPayload<TData>(data)
      onData({ event, data: parsedData })
      event = ''
      data = ''
    }

    const read = () => {
      reader
        .read()
        .then(async (result: ReadableStreamReadResult<Uint8Array>) => {
          if (result.done) {
            try {
              emitEvent()
              resolve()
            } catch (error: unknown) {
              reject(normalizeUnknownError(error, t('common.request.streamParseFailed')))
            }
            return
          }

          buffer += decoder.decode(result.value, { stream: true })
          const lines = buffer.split('\n')
          buffer = lines.pop() || ''

          try {
            // 使用 for...of 而非 forEach，以便在每个完整事件后让出执行权
            // 让 Vue 响应式系统有机会更新 DOM，实现真正的逐字流式渲染
            for (const rawLine of lines) {
              const line = rawLine.trim()
              if (line.startsWith('event:')) {
                event = line.slice(6).trim()
              } else if (line.startsWith('data:')) {
                const payload = line.slice(5).trim()
                data = data ? `${data}\n${payload}` : payload
              }

              // 每个事件以空行结束，只有event和data同时存在才视为完整事件
              if (line === '') {
                emitEvent()
                // 让出执行权，让 Vue 更新 DOM
                await new Promise((r) => setTimeout(r, 0))
              }
            }
          } catch (error: unknown) {
            reject(normalizeUnknownError(error, t('common.request.streamParseFailed')))
            return
          }

          read()
        })
        .catch((error: unknown) => {
          reject(normalizeUnknownError(error, t('common.request.streamReadFailed')))
        })
    }

    read()
  })
}

// 5.封装基于post的sse(流式事件响应)请求
export const ssePost = async <TData = unknown, TResponse = unknown>(
  url: string,
  fetchOptions: FetchOptionType,
  onData: (data: StreamEventPayload<TData>) => void,
  timeoutMs = 0,
): Promise<TResponse | void> => {
  const options = buildRequestOptions(fetchOptions, 'POST')
  const { accessToken, clearCredential } = resolveCredentialContext(url)
  if (accessToken) {
    options.headers.set('Authorization', `Bearer ${accessToken}`)
  }

  const requestUrl = resolveApiUrl(url)
  const normalizedBody = normalizeRequestBody(options.body)
  const { params, body, ...rawRequestInit } = options
  void params
  void body

  const requestInit: RequestInit = {
    ...rawRequestInit,
    method: 'POST',
  }

  if (timeoutMs > 0) {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), timeoutMs)
    requestInit.signal = controller.signal
    try {
      return await doSseFetch<TData, TResponse>(
        requestUrl,
        requestInit,
        normalizedBody,
        onData,
        clearCredential,
        accessToken,
        isAdminApiRequest(url) ? 'admin' : 'user',
      )
    } finally {
      clearTimeout(timer)
    }
  }

  return await doSseFetch<TData, TResponse>(
    requestUrl,
    requestInit,
    normalizedBody,
    onData,
    clearCredential,
    accessToken,
    isAdminApiRequest(url) ? 'admin' : 'user',
  )
}

/**
 * 基于 GET 的 SSE 订阅（用于 `/assistant-agent/chat/runs/<id>/stream` 这类
 * 只读事件流：外部 run 接管 / 断线重连回放）。
 */
export const sseGet = async <TData = unknown, TResponse = unknown>(
  url: string,
  fetchOptions: FetchOptionType = {},
  onData: (data: StreamEventPayload<TData>) => void,
  timeoutMs = 0,
): Promise<TResponse | void> => {
  const options = buildRequestOptions(fetchOptions, 'GET')
  const { accessToken, clearCredential } = resolveCredentialContext(url)
  if (accessToken) {
    options.headers.set('Authorization', `Bearer ${accessToken}`)
    const deviceId = getStableDeviceId()
    if (deviceId) options.headers.set('X-Device-Id', deviceId)
  }

  const { params, ...rawRequestInit } = options
  let requestUrl = resolveApiUrl(url)
  if (params) {
    const search = new URLSearchParams()
    for (const [key, value] of Object.entries(
      params as Record<string, unknown>,
    )) {
      if (value !== undefined && value !== null) search.set(key, String(value))
    }
    const query = search.toString()
    if (query) requestUrl += `${requestUrl.includes('?') ? '&' : '?'}${query}`
  }

  const requestInit: RequestInit = {
    ...rawRequestInit,
    method: 'GET',
  }

  if (timeoutMs > 0) {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), timeoutMs)
    requestInit.signal = controller.signal
    try {
      return await doSseFetch<TData, TResponse>(
        requestUrl,
        requestInit,
        null,
        onData,
        clearCredential,
        accessToken,
        isAdminApiRequest(url) ? 'admin' : 'user',
      )
    } finally {
      clearTimeout(timer)
    }
  }

  return await doSseFetch<TData, TResponse>(
    requestUrl,
    requestInit,
    null,
    onData,
    clearCredential,
    accessToken,
    isAdminApiRequest(url) ? 'admin' : 'user',
  )
}

const doSseFetch = async <TData, TResponse>(
  requestUrl: string,
  requestInit: RequestInit,
  normalizedBody: BodyInit | null | undefined,
  onData: (data: StreamEventPayload<TData>) => void,
  clearCredential: () => void,
  accessToken: string,
  realm: AuthRealm,
): Promise<TResponse | void> => {
  if (normalizedBody !== undefined) {
    requestInit.body = normalizedBody
    if (normalizedBody instanceof FormData) {
      const headers = new Headers(requestInit.headers)
      headers.delete('Content-Type')
      requestInit.headers = headers
    }
  }

  const response = await fetchWithConnectionReport(requestUrl, requestInit)

  if (response.status === 401) {
    handleUnauthorized(clearCredential, Boolean(accessToken), realm)
    throw createRequestError({
      message: 'unauthorized',
      code: httpCode.unauthorized,
      status: response.status,
    })
  }

  const contentType = response.headers.get('Content-Type')
  if (contentType?.includes('application/json')) {
    const json: unknown = await response.json()
    if (isApiResponse(json) && json.code === httpCode.unauthorized) {
      handleUnauthorized(clearCredential, Boolean(accessToken), realm)
      throw createRequestError({
        message: 'unauthorized',
        code: json.code,
        status: response.status,
        response: json,
      })
    }
    // 业务错误必须抛出（2026-12-05 审计补）：后端对对话主入口的**失败**返回
    // JSON 而非 SSE —— 429 并发超限（带可读排队位次）、503 队列不可用、
    // 400 query 校验失败。此前这里直接 `return json`，而所有调用方
    // （use-assistant-agent / HomeView / MobileChat / widget）都丢弃返回值
    // → 用户只看到一条空消息 + loading 消失，后端特意做的提示没人展示。
    // 口径与 `request()` 一致：code 非 success 即抛 RequestError，
    // 调用方 catch 后按 `message` 展示。
    if (isApiResponse(json) && json.code !== httpCode.success) {
      throw createRequestError({
        message: String(json.message || t('common.request.requestFailed')),
        code: json.code,
        status: response.status,
        response: json,
      })
    }
    return json as TResponse
  }

  return await handleStream(response, onData)
}

export const upload = <T>(url: string, options: UploadOptions = {}): Promise<T> => {
  const urlWithPrefix = resolveApiUrl(url)

  const defaultOptions: Required<Pick<UploadOptions, 'method' | 'url' | 'headers'>> & {
    data: Document | XMLHttpRequestBodyInit | null
  } = {
    method: 'POST',
    url: urlWithPrefix,
    headers: {},
    data: null,
  }

  const mergedOptions = {
    ...defaultOptions,
    ...options,
    headers: {
      ...defaultOptions.headers,
      ...(options.headers || {}),
    },
  }

  const { accessToken, clearCredential } = resolveCredentialContext(url)
  if (accessToken) {
    mergedOptions.headers.Authorization = `Bearer ${accessToken}`
  }

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()

    xhr.open(mergedOptions.method, mergedOptions.url)
    Object.entries(mergedOptions.headers).forEach(([key, value]) => {
      xhr.setRequestHeader(key, value)
    })

    xhr.withCredentials = true
    xhr.responseType = 'json'

    xhr.onreadystatechange = () => {
      if (xhr.readyState !== 4) return

      if (xhr.status !== 200) {
        reject(
          createRequestError({
            message: t('common.request.uploadFailed'),
            status: xhr.status,
            response: xhr.response,
          }),
        )
        return
      }

      const response: unknown = xhr.response

      // 添加调试日志
      console.log('[Upload] Response:', response)

      if (!isApiResponse(response)) {
        console.error('[Upload] Invalid response format:', response)
        reject(
          createRequestError({
            message: t('common.request.uploadFormatError'),
            status: xhr.status,
            response,
          }),
        )
        return
      }

      if (response.code === httpCode.success) {
        resolve(response as T)
        return
      }

      if (response.code === httpCode.unauthorized) {
        handleUnauthorized(
          clearCredential,
          true,
          isAdminApiRequest(url) ? 'admin' : 'user',
        )
        reject(
          createRequestError({
            message: 'unauthorized',
            code: response.code,
            status: xhr.status,
            response,
          }),
        )
        return
      }

      reject(
        createRequestError({
          message: response.message || t('common.request.uploadFailed'),
          code: response.code,
          status: xhr.status,
          response,
        }),
      )
    }

    xhr.onerror = () => {
      console.error('[Upload] Network error')
      reject(
        createRequestError({
          message: t('common.request.networkError'),
          status: xhr.status,
        }),
      )
    }

    xhr.upload.onprogress = mergedOptions.onprogress || null
    xhr.send(mergedOptions.data)
  })
}

export const request = <T>(url: string, options: FetchOptionType = {}) => {
  return baseFetch<T>(url, options)
}

export const get = <T>(url: string, options: FetchOptionType = {}) => {
  return request<T>(url, Object.assign({}, options, { method: 'GET' }))
}

export const post = <T>(url: string, options: FetchOptionType = {}) => {
  return request<T>(url, Object.assign({}, options, { method: 'POST' }))
}

export const patch = <T>(url: string, options: FetchOptionType = {}) => {
  return request<T>(url, Object.assign({}, options, { method: 'PATCH' }))
}

export const put = <T>(url: string, options: FetchOptionType = {}) => {
  return request<T>(url, Object.assign({}, options, { method: 'PUT' }))
}

export const del = <T>(url: string, options: FetchOptionType = {}) => {
  return request<T>(url, Object.assign({}, options, { method: 'DELETE' }))
}
