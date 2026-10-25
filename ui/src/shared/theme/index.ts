import { computed, ref, watchEffect, type Ref } from 'vue'
import storage from '@/shared/utils/storage'

/**
 * 模块化主题系统（user / admin 双作用域 × 四套皮肤）
 *
 * 为什么分作用域：
 *   用户端与 admin 端共享同一个 document/DOM 属性，但两者是**不同账号体系**。
 *   此前共用一个 ref + 一个 localStorage 键，用户端切暗色会把 admin 端 Arco
 *   组件一起带暗。现在两套主题分别持久化、分别应用：
 *     - user  ：localStorage `yujianwo-theme`，并随账号同步（跨设备）
 *     - admin ：localStorage `yujianwo-admin-theme`，只存本机，不写用户账号
 *
 * 皮肤（scheme）与明暗是两个维度：
 *   - barbie   : 芭比粉（浅）/ barbie-dark（暗）
 *   - business : 商务经典蓝白黑（浅）/ business-dark（暗）
 *   `toggleTheme` 只在**同一 scheme 内**切换明暗，不会把商务蓝切成粉色。
 *
 * 切换机制（每个作用域独立，但同一时刻只有当前 realm 的主题生效）：
 *   - document.documentElement[data-theme] = 当前作用域主题
 *   - document.body[arco-theme] = 当前作用域主题是否为暗色（按主题元数据判断）
 *   - localStorage 按作用域分键持久化
 */

export type ThemeScheme = 'barbie' | 'business'
export type ThemeId = 'barbie' | 'barbie-dark' | 'business' | 'business-dark'
export type ThemeScope = 'user' | 'admin'

export interface ThemeOption {
  id: ThemeId
  /** 同一 scheme 的浅/暗成对切换 */
  scheme: ThemeScheme
  dark: boolean
  /** i18n 键：settings.appearance.themes.* / themeHints.* */
  labelKey: string
  hintKey: string
  /** 选择器缩略色板（与 theme.css 同源，仅用于预览，不参与运行时） */
  preview: { bg: string; surface: string; brand: string; text: string }
}

export const THEME_OPTIONS: ThemeOption[] = [
  {
    id: 'barbie',
    scheme: 'barbie',
    dark: false,
    labelKey: 'settings.appearance.themes.barbie',
    hintKey: 'settings.appearance.themeHints.barbie',
    preview: { bg: '#fff5f9', surface: '#fffafc', brand: '#e91e63', text: '#310015' },
  },
  {
    id: 'barbie-dark',
    scheme: 'barbie',
    dark: true,
    labelKey: 'settings.appearance.themes.barbie-dark',
    hintKey: 'settings.appearance.themeHints.barbie-dark',
    preview: { bg: '#1a000e', surface: '#2d001a', brand: '#ff007f', text: '#ffd1e8' },
  },
  {
    id: 'business',
    scheme: 'business',
    dark: false,
    labelKey: 'settings.appearance.themes.business',
    hintKey: 'settings.appearance.themeHints.business',
    preview: { bg: '#f4f6fa', surface: '#ffffff', brand: '#2d6bff', text: '#0f172a' },
  },
  {
    id: 'business-dark',
    scheme: 'business',
    dark: true,
    labelKey: 'settings.appearance.themes.business-dark',
    hintKey: 'settings.appearance.themeHints.business-dark',
    preview: { bg: '#0b1220', surface: '#121a2b', brand: '#4c8dff', text: '#e2e8f0' },
  },
]

const THEME_MAP = new Map<ThemeId, ThemeOption>(THEME_OPTIONS.map((option) => [option.id, option]))

/** 色系维度（与明暗维度正交）：主题选择器拆成「色系 + 明暗」两个开关。 */
export interface ThemeSchemeOption {
  id: ThemeScheme
  labelKey: string
  preview: { bg: string; surface: string; brand: string; text: string }
}

export const THEME_SCHEMES: ThemeSchemeOption[] = [
  {
    id: 'barbie',
    labelKey: 'settings.appearance.schemes.barbie',
    preview: { bg: '#fff5f9', surface: '#fffafc', brand: '#e91e63', text: '#310015' },
  },
  {
    id: 'business',
    labelKey: 'settings.appearance.schemes.business',
    preview: { bg: '#f4f6fa', surface: '#ffffff', brand: '#2d6bff', text: '#0f172a' },
  },
]

export const getThemeOption = (id: ThemeId): ThemeOption | undefined => THEME_MAP.get(id)
export const isDarkThemeId = (id: ThemeId): boolean => Boolean(THEME_MAP.get(id)?.dark)

const THEME_STORAGE_KEYS: Record<ThemeScope, string> = {
  user: 'yujianwo-theme',
  admin: 'yujianwo-admin-theme',
}

function isThemeId(value: unknown): value is ThemeId {
  return typeof value === 'string' && THEME_MAP.has(value as ThemeId)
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

/** 当前作用域主题是否为暗色（按主题元数据判断，新增皮肤无需改这里） */
export function useIsDarkTheme(scope: ThemeScope = 'user') {
  return computed(() => isDarkThemeId(getThemeRef(scope).value))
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
  if (scope === 'admin' && options.syncRemote !== false && typeof window !== 'undefined') {
    // 管理端主题也跟随管理员账号；动态导入避免 theme → services → request → stores 循环
    void import('@/shared/services/admin-auth')
      .then(({ updateAdminTheme }) => updateAdminTheme(next))
      .catch(() => {
        // 离线：本地已生效，下次登录由 syncAdminThemeFromServer 补齐
      })
  }
  if (scope === 'user' && options.syncRemote !== false && typeof window !== 'undefined') {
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
 * 返回 null，对“显式选过”返回 barbie | barbie-dark | business | business-dark。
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

/** 管理员登录/刷新后把服务端主题回填到本地（只写本地，不反向写服务端）。 */
export function syncAdminThemeFromServer(remoteTheme?: string | null) {
  if (!isThemeId(remoteTheme)) return
  themeRefs.admin.value = remoteTheme
  storage.set(THEME_STORAGE_KEYS.admin, remoteTheme)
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

/** 在同一 scheme 内切换明暗（barbie ⇄ barbie-dark，business ⇄ business-dark） */
export function toggleTheme(scope: ThemeScope = 'user') {
  const current = getThemeRef(scope).value
  const option = THEME_MAP.get(current)
  if (!option) return
  const target: ThemeId = option.dark ? option.scheme : (`${option.scheme}-dark` as ThemeId)
  setThemeForScope(scope, target)
}

/** 切换色系，保留当前明暗（barbie+dark → business+dark）。 */
export function setSchemeForScope(scope: ThemeScope, scheme: ThemeScheme) {
  const dark = isDarkThemeId(getThemeRef(scope).value)
  const next = (dark ? `${scheme}-dark` : scheme) as ThemeId
  setThemeForScope(scope, next)
}

/** 切换明暗，保留当前色系（business+light → business+dark）。 */
export function setDarkForScope(scope: ThemeScope, dark: boolean) {
  const scheme = THEME_MAP.get(getThemeRef(scope).value)?.scheme || 'barbie'
  const next = (dark ? `${scheme}-dark` : scheme) as ThemeId
  setThemeForScope(scope, next)
}

/** 应用指定作用域主题到 DOM */
export function applyThemeToDom(scope: ThemeScope = 'user') {
  if (typeof document === 'undefined') return
  const current = getThemeRef(scope).value
  const dark = isDarkThemeId(current)
  document.documentElement.setAttribute('data-theme', current)
  document.body.setAttribute('arco-theme', dark ? 'dark' : 'light')
  document.documentElement.style.colorScheme = dark ? 'dark' : 'light'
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
    current: computed(() => THEME_MAP.get(getThemeRef(scope).value)),
    isDark: useIsDarkTheme(scope),
    options: THEME_OPTIONS,
    setTheme: (next: ThemeId, options: { syncRemote?: boolean } = {}) =>
      setThemeForScope(scope, next, options),
    toggleTheme: () => toggleTheme(scope),
    schemes: THEME_SCHEMES,
    setScheme: (scheme: ThemeScheme) => setSchemeForScope(scope, scheme),
    setDark: (dark: boolean) => setDarkForScope(scope, dark),
  }
}
