import { computed, ref, watchEffect, type Ref } from 'vue'
import storage from '@/shared/utils/storage'

/**
 * 模块化主题系统（user / admin 双作用域）
 *
 * 为什么要分作用域：
 *   用户端与 admin 端共享同一个 document/DOM 属性，但两者是**不同账号体系**。
 *   此前共用一个 ref + 一个 localStorage 键，用户端切暗色会把 admin 端 Arco
 *   组件一起带暗。现在两套主题分别持久化、分别应用：
 *     - user  ：localStorage `yujianwo-theme`，并随账号同步（跨设备）
 *     - admin ：localStorage `yujianwo-admin-theme`，只存本机，不写用户账号
 *
 * 切换机制（每个作用域独立，但同一时刻只有当前 realm 的主题生效）：
 *   - document.documentElement[data-theme] = 当前作用域主题
 *   - document.body[arco-theme] = 当前作用域主题是否为暗色
 *   - localStorage 按作用域分键持久化
 */

export type ThemeId = 'barbie' | 'barbie-dark'
export type ThemeScope = 'user' | 'admin'

export interface ThemeOption {
  id: ThemeId
  label: string
}

export const THEME_OPTIONS: ThemeOption[] = [
  { id: 'barbie', label: '芭比粉' },
  { id: 'barbie-dark', label: '芭比暗夜' },
]

const THEME_STORAGE_KEYS: Record<ThemeScope, string> = {
  user: 'yujianwo-theme',
  admin: 'yujianwo-admin-theme',
}

function isThemeId(value: unknown): value is ThemeId {
  return typeof value === 'string' && THEME_OPTIONS.some((option) => option.id === value)
}

function getInitialTheme(scope: ThemeScope): ThemeId {
  const stored = storage.get<string | null>(THEME_STORAGE_KEYS[scope], null)
  if (isThemeId(stored)) return stored
  return 'barbie'
}

/**
 * 两套主题的独立内存态。
 * - user 主题由账号同步（syncThemeFromAccount / setTheme 远程写入）驱动；
 * - admin 主题纯本机，不允许调用用户账号主题接口。
 */
const themeRefs: Record<ThemeScope, Ref<ThemeId>> = {
  user: ref<ThemeId>(getInitialTheme('user')),
  admin: ref<ThemeId>(getInitialTheme('admin')),
}

function getThemeRef(scope: ThemeScope): Ref<ThemeId> {
  return themeRefs[scope]
}

/** 当前作用域主题 id */
export function useThemeId(scope: ThemeScope = 'user') {
  return computed(() => getThemeRef(scope).value)
}

/** 当前作用域主题是否为暗色（驱动 Arco 属性） */
export function useIsDarkTheme(scope: ThemeScope = 'user') {
  return computed(() => getThemeRef(scope).value === 'barbie-dark')
}

/** 切换指定作用域的主题并持久化（仅 user 作用域同步到账号） */
export function setThemeForScope(
  scope: ThemeScope,
  next: ThemeId,
  options: { syncRemote?: boolean } = {},
) {
  if (!isThemeId(next)) return
  getThemeRef(scope).value = next
  storage.set(THEME_STORAGE_KEYS[scope], next)
  if (
    scope === 'user' &&
    options.syncRemote !== false &&
    typeof window !== 'undefined'
  ) {
    // 动态导入避免 theme → services → request → stores 的静态循环依赖。
    void import('@/shared/services/account')
      .then(({ updateTheme }) => updateTheme(next))
      .catch(() => {
        // 离线/未登录：本地已生效，服务端下次登录时再由 syncThemeFromAccount 补齐
      })
  }
}

/** 切换用户端主题并持久化（兼容既有调用点；登录态下同步到账号） */
export function setTheme(next: ThemeId, options: { syncRemote?: boolean } = {}) {
  setThemeForScope('user', next, options)
}

/**
 * 登录后把服务端主题同步到用户端本地；服务端为 NULL 时把本地值上行。
 *
 * 只影响 user 作用域，绝不触碰 admin 主题。
 *
 * 为什么要区分 NULL：老账号从未在服务端选过主题，若把默认值 `barbie` 当成
 * 用户选择，会把本机已经选好的暗色覆盖回浅色。`/account` 对“无设置行/未选过”
 * 返回 null，对“显式选过”返回 barbie | barbie-dark。
 */
export function syncThemeFromAccount(remoteTheme?: string | null) {
  const userTheme = getThemeRef('user')
  if (isThemeId(remoteTheme)) {
    userTheme.value = remoteTheme
    storage.set(THEME_STORAGE_KEYS.user, remoteTheme)
    return
  }
  if (typeof window === 'undefined') return
  void import('@/shared/services/account')
    .then(({ updateTheme }) => updateTheme(userTheme.value))
    .catch(() => {
      // 未登录/网络失败：保留本地主题
    })
}

/** 小钰代改主题后：本轮回复结束时从服务端拉一次，立即应用到当前页面。 */
export async function refreshThemeFromServer() {
  try {
    const { getCurrentUser } = await import('@/shared/services/account')
    const resp = await getCurrentUser()
    syncThemeFromAccount(resp.data.theme)
  } catch {
    // 拉取失败不影响对话
  }
}

/** 切换指定作用域主题（便捷方法，供切换按钮使用） */
export function toggleTheme(scope: ThemeScope = 'user') {
  const current = getThemeRef(scope).value
  setThemeForScope(scope, current === 'barbie' ? 'barbie-dark' : 'barbie')
}

/** 应用指定作用域主题到 DOM */
export function applyThemeToDom(scope: ThemeScope = 'user') {
  if (typeof document === 'undefined') return
  const current = getThemeRef(scope).value
  document.documentElement.setAttribute('data-theme', current)
  document.body.setAttribute('arco-theme', current === 'barbie-dark' ? 'dark' : 'light')
  document.documentElement.style.colorScheme = current === 'barbie-dark' ? 'dark' : 'light'
}

/**
 * 根据当前 realm 应用对应主题。
 * watchEffect 会同时跟踪 realm 和当前作用域主题 ref；切换 realm 或切主题都会重跑。
 */
export function useActiveTheme(getScope: () => ThemeScope) {
  watchEffect(() => {
    applyThemeToDom(getScope())
  })
}

/** 组合式入口：挂载时应用指定作用域主题并响应切换 */
export function useTheme(scope: ThemeScope = 'user') {
  watchEffect(() => {
    applyThemeToDom(scope)
  })
  return {
    themeId: getThemeRef(scope),
    isDark: useIsDarkTheme(scope),
    options: THEME_OPTIONS,
    setTheme: (next: ThemeId, options: { syncRemote?: boolean } = {}) =>
      setThemeForScope(scope, next, options),
    toggleTheme: () => toggleTheme(scope),
  }
}
