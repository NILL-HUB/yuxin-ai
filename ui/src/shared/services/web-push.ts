/**
 * Web Push 订阅服务（浏览器 / PWA）。
 *
 * 支持范围：
 * - iOS 16.4+ Safari：必须"添加到主屏幕"后可用（普通标签页不触发 push）；
 * - Chrome/Edge：走各自推送服务（国内 Chrome 的 FCM 通常不可达）；
 * - Firefox：Mozilla autopush。
 *
 * 说明：项目没有引入 PWA 插件，这里只注册一个极简 SW（`/push-sw.js`，只做通知展示），
 * 不做资源缓存，避免改变现有构建与缓存策略。
 */
import { get, post, del } from '@/shared/utils/request'

const SW_URL = '/push-sw.js'
const SW_SCOPE = '/'

export interface WebPushStatus {
  enabled: boolean
  subscriptions: Array<{
    id: string
    platform: string
    active: boolean
    failure_count: number
    last_success_at: number | null
    created_at: number | null
  }>
}

export function isWebPushSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    'serviceWorker' in navigator &&
    'PushManager' in window &&
    'Notification' in window
  )
}

export function isIos(): boolean {
  const ua = navigator.userAgent || ''
  return /iphone|ipad|ipod/i.test(ua) || (ua.includes('Macintosh') && 'ontouchend' in document)
}

/** iOS 上只有"添加到主屏幕"（standalone）模式才允许 push */
export function isStandalone(): boolean {
  return (
    window.matchMedia?.('(display-mode: standalone)').matches ||
    (navigator as unknown as { standalone?: boolean }).standalone === true
  )
}

export function pushBlockedReason(): string {
  if (!isWebPushSupported()) return 'unsupported'
  if (isIos() && !isStandalone()) return 'ios_requires_standalone'
  if (Notification.permission === 'denied') return 'permission_denied'
  return ''
}

export function base64UrlToUint8Array(value: string): ArrayBuffer {
  const padding = '='.repeat((4 - (value.length % 4)) % 4)
  const base64 = (value + padding).replace(/-/g, '+').replace(/_/g, '/')
  const raw = window.atob(base64)
  const output = new Uint8Array(raw.length)
  for (let index = 0; index < raw.length; index += 1) {
    output[index] = raw.charCodeAt(index)
  }
  // 返回 ArrayBuffer：PushManager.subscribe 的 applicationServerKey 只接受 BufferSource
  return output.buffer as ArrayBuffer
}

async function getRegistration(): Promise<ServiceWorkerRegistration> {
  const existing = await navigator.serviceWorker.getRegistration(SW_SCOPE)
  if (existing) return existing
  await navigator.serviceWorker.register(SW_URL, { scope: SW_SCOPE })
  return navigator.serviceWorker.ready
}

export async function getVapidPublicKey(): Promise<{ public_key: string; enabled: boolean }> {
  const response = await get<{ data: { public_key: string; enabled: boolean } }>(
    '/push/vapid-public-key',
  )
  return response.data
}

export async function getStatus(): Promise<WebPushStatus> {
  const response = await get<{ data: WebPushStatus }>('/push/web-status')
  return response.data
}

/** 请求权限并订阅；成功后把订阅上报到服务端。返回是否成功。 */
export async function enableWebPush(): Promise<boolean> {
  const blocked = pushBlockedReason()
  if (blocked) {
    throw new Error(blocked)
  }
  const permission = await Notification.requestPermission()
  if (permission !== 'granted') {
    throw new Error('permission_denied')
  }
  const { public_key: publicKey, enabled } = await getVapidPublicKey()
  if (!enabled) {
    throw new Error('server_disabled')
  }
  if (!publicKey) {
    throw new Error('vapid_missing')
  }
  // 已存在订阅时先解绑，确保 applicationServerKey 与服务端一致
  const registration = await getRegistration()
  const current = await registration.pushManager.getSubscription()
  if (current) {
    await current.unsubscribe()
  }
  const subscription = await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: base64UrlToUint8Array(publicKey),
  })
  await post('/push/web-subscribe', {
    body: subscription.toJSON() as unknown as Record<string, unknown>,
  })
  return true
}

/** 关闭：退订浏览器订阅并通知服务端。 */
export async function disableWebPush(): Promise<void> {
  try {
    const registration = await navigator.serviceWorker.getRegistration(SW_SCOPE)
    const subscription = await registration?.pushManager.getSubscription()
    if (subscription) {
      await del('/push/web-unsubscribe', {
        body: subscription.toJSON() as unknown as Record<string, unknown>,
      })
      await subscription.unsubscribe()
      return
    }
  } catch (error) {
    // 浏览器侧退订失败时仍然清理服务端记录（避免"开关关不掉"）
  }
  await del('/push/web-unsubscribe', { body: {} })
}

/** 当前浏览器是否已订阅（用于开关初始状态）。 */
export async function isWebPushSubscribed(): Promise<boolean> {
  if (!isWebPushSupported()) return false
  try {
    const registration = await navigator.serviceWorker.getRegistration(SW_SCOPE)
    const subscription = await registration?.pushManager.getSubscription()
    return Boolean(subscription)
  } catch (error) {
    return false
  }
}

/** 向当前账号发一条测试推送（需已订阅）。 */
export async function sendWebPushTest(): Promise<{ ok: boolean; skipped?: boolean; reason?: string }> {
  const response = await post<{ data: { ok: boolean; skipped?: boolean; reason?: string } }>(
    '/push/web-test',
  )
  return response.data
}
