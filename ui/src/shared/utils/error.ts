type UnknownRecord = Record<string, unknown>

export type RequestError = Error & {
  name: 'RequestError'
  isRequestError: true
  code?: string
  status?: number
  response?: unknown
  cause?: unknown
}

export type CreateRequestErrorOptions = {
  message: string
  code?: string
  status?: number
  response?: unknown
  cause?: unknown
}

const isRecord = (value: unknown): value is UnknownRecord => {
  return typeof value === 'object' && value !== null
}

export const createRequestError = (options: CreateRequestErrorOptions): RequestError => {
  const error = new Error(options.message) as RequestError
  error.name = 'RequestError'
  error.isRequestError = true
  error.code = options.code
  error.status = options.status
  error.response = options.response
  error.cause = options.cause
  return error
}

export const isRequestError = (error: unknown): error is RequestError => {
  return isRecord(error) && error.isRequestError === true
}

const getNestedResponseMessage = (error: UnknownRecord): string | null => {
  const response = error.response
  if (!isRecord(response)) return null
  const data = response.data
  if (!isRecord(data)) return null
  if (typeof data.message !== 'string') return null
  return data.message
}

const getNestedResponseData = (error: UnknownRecord): UnknownRecord | null => {
  const response = error.response
  if (!isRecord(response)) return null
  const data = response.data
  if (!isRecord(data)) return null
  return data
}

export const getErrorMessage = (error: unknown, fallback: string): string => {
  if (isRequestError(error)) {
    return error.message || fallback
  }

  if (!isRecord(error)) {
    return fallback
  }

  const responseMessage = getNestedResponseMessage(error)
  if (responseMessage) {
    return responseMessage
  }

  if (typeof error.message === 'string' && error.message.trim() !== '') {
    return error.message
  }

  return fallback
}

export const getErrorResponseData = (error: unknown): UnknownRecord | null => {
  if (isRequestError(error)) {
    const response = error.response
    if (!isRecord(response)) return null
    const data = response.data
    if (!isRecord(data)) return null
    return data
  }

  if (!isRecord(error)) {
    return null
  }

  return getNestedResponseData(error)
}

export const getErrorReasonCode = (error: unknown): string | null => {
  const data = getErrorResponseData(error)
  if (!data) return null
  return typeof data.reason_code === 'string' ? data.reason_code : null
}

export const getErrorCode = (error: unknown): string | null => {
  if (isRequestError(error)) {
    return typeof error.code === 'string' ? error.code : null
  }

  if (!isRecord(error)) {
    return null
  }

  return typeof error.code === 'string' ? error.code : null
}

/**
 * 登录/注册场景的用户可读错误：把网络类失败与技术堆栈折叠成一句中文。
 *
 * 为什么单独一个函数：用户端登录页早就有这层映射，但**管理员登录页（桌面
 * LoginView 与移动 MobileAdminLogin）直接用 getErrorMessage**，于是浏览器
 * 的原始 `TypeError: Failed to fetch`（CORS/断网/域名不可达）原样显示给用户，
 * 看起来既不是密码错误也看不懂（2026-11-29 实测）。
 *
 * @param error 原始异常
 * @param fallback 兜底中文文案（各页面自己的「登录失败」）
 * @param networkMessage 网络错误专用文案（各页面传入已翻译的字符串）
 */
export const getUserFacingErrorMessage = (
  error: unknown,
  fallback: string,
  networkMessage: string,
): string => {
  const rawMessage = getErrorMessage(error, fallback).trim()
  if (!rawMessage) return fallback

  const normalized = rawMessage.toLowerCase()
  if (
    normalized.includes('traceback') ||
    normalized.includes('exception') ||
    normalized.includes('stack')
  ) {
    return fallback
  }

  if (
    normalized.includes('network') ||
    normalized.includes('failed to fetch') ||
    normalized.includes('load failed') ||
    normalized.includes('timeout') ||
    normalized.includes('aborted')
  ) {
    return networkMessage
  }

  return rawMessage
}
