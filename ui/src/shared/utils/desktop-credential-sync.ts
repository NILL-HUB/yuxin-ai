import { CREDENTIAL_STORAGE_KEY } from '@/shared/utils/auth'
import storage from '@/shared/utils/storage'
import type { CredentialLike } from '@/shared/utils/auth'

type DesktopCredentialBridge = {
  getCredential: () => Promise<string | null>
  setCredential: (token: string) => Promise<unknown>
  clearCredential: () => Promise<unknown>
  registerDevice?: () => Promise<unknown>
}

const resolveDesktopBridge = (): DesktopCredentialBridge | null => {
  if (typeof window === 'undefined') return null
  const bridge = (window as unknown as { yujianwoDesktop?: DesktopCredentialBridge }).yujianwoDesktop
  if (!bridge?.getCredential || !bridge?.setCredential || !bridge?.clearCredential) return null
  return bridge
}

// 桌面端凭证回填：**主进程 safeStorage 里的 token 是桌面端的权威**（设备注册与本机能力都用它）。
// 回填直接写 localStorage，不走 store.update，避免把过期语义不完整的 token 再次同步回主进程造成幂等回环。
//
// 三种情形（2026-10-13 实测补全第三种）：
//   1. 本地无 token → 回填；
//   2. 本地 token 与主进程一致 → 不动作（幂等）；
//   3. 本地 token 与主进程**不一致** → 以主进程为准覆盖。否则 UI 会一直拿旧 token 发请求，
//      而旧 token 往往已被吊销 → 401 → 反过来把主进程里**有效的新凭证**清掉并吊销本机设备，
//      用户表现为「桌面端反复未登录、本机能力不可用」（实测死循环，localStorage 残留旧 token 触发）。
export const restoreCredentialFromDesktop = async (): Promise<void> => {
  const bridge = resolveDesktopBridge()
  if (!bridge) return

  let token: string | null = null
  try {
    token = await bridge.getCredential()
  } catch {
    return
  }
  const accessToken = String(token || '').trim()
  if (!accessToken) return

  const current = storage.get(CREDENTIAL_STORAGE_KEY, null) as CredentialLike | null
  const currentToken = String(current?.access_token || '').trim()
  if (currentToken === accessToken) return

  const expireAt = Number(current?.expire_at || 0)
  storage.set(CREDENTIAL_STORAGE_KEY, {
    access_token: accessToken,
    expire_at: expireAt > 0 ? expireAt : Math.floor(Date.now() / 1000) + 365 * 24 * 60 * 60,
  })
}

export const syncCredentialToDesktop = (credential: CredentialLike | null): Promise<unknown> => {
  const bridge = resolveDesktopBridge()
  if (!bridge) return Promise.resolve()

  const accessToken = String(credential?.access_token || '').trim()
  if (!accessToken) {
    return bridge.clearCredential().catch(() => undefined)
  }
  // 登录成功即注册本机设备：setCredential 落盘后主动触发一次设备注册，
  // 使服务端能按账号动态解析本机 bridge（避免启动时无凭证导致漏注册）。
  return bridge
    .setCredential(accessToken)
    .then(() => (bridge.registerDevice ? bridge.registerDevice() : undefined))
    .catch(() => undefined)
}
