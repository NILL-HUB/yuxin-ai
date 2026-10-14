/**
 * 移动端壳的共享状态（单一权威）。
 *
 * - `nav`：导航形态（drawer 抽屉 / tabs 底部标签）——新手引导首选，
 *   之后可在「我的 → 主题与外观」修改；两套导航都已实现，只切换形态。
 * - `place`：当前位置（`cloud` 或设备 id）——会话列表与「我的」会话板块
 *   共用同一状态，切一处两端一致（与桌面端「执行位置」语义同源）。
 * - `onboarded`：首次进入引导是否完成。
 *
 * 三者都持久化到 localStorage；`shouldUseMobileShell()` 供 Capacitor
 * 原生壳启动时判定是否重定向到 `/m/sessions`。
 */
import { computed, ref } from 'vue'
import type { InjectionKey } from 'vue'

export type MobileNav = 'drawer' | 'tabs'

/** 子页面经该 key 取壳能力（drawer 形态下由页面顶栏的 ☰ 唤起抽屉）。 */
export const MOBILE_SHELL_CONTEXT: InjectionKey<{ openDrawer: () => void }> = Symbol(
  'mobile-shell-context',
)

const NAV_KEY = 'yujianwo-mobile-nav'
const PLACE_KEY = 'yujianwo-mobile-place'
const ONBOARD_KEY = 'yujianwo-mobile-onboarded'

function read(key: string): string {
  try {
    return window.localStorage.getItem(key) || ''
  } catch {
    return ''
  }
}

function write(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    /* 隐私模式：静默忽略，仅本次会话内生效 */
  }
}

const nav = ref<MobileNav>(read(NAV_KEY) === 'tabs' ? 'tabs' : 'drawer')
const place = ref<string>(read(PLACE_KEY) || 'cloud')
const onboarded = ref<boolean>(read(ONBOARD_KEY) === '1')

export const useMobileShell = () => ({
  nav: computed(() => nav.value),
  setNav(next: MobileNav) {
    nav.value = next
    write(NAV_KEY, next)
  },
  place: computed(() => place.value),
  setPlace(next: string) {
    place.value = next || 'cloud'
    write(PLACE_KEY, place.value)
  },
  onboarded: computed(() => onboarded.value),
  completeOnboarding() {
    onboarded.value = true
    write(ONBOARD_KEY, '1')
  },
})

/** Capacitor 原生壳（或显式 `?shell=mobile`）时应进入移动端界面。 */
/** 移动端浏览器判定（H5 免装直达用；含 iPadOS 13+ 的 Macintosh 伪装）。 */
export const isMobileUserAgent = (): boolean => {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  if (/Android|iPhone|iPod|Windows Phone|HarmonyOS|Mobile/i.test(ua)) return true
  // iPadOS 13+ 桌面模式会伪装成 Macintosh：以触摸点数区分
  return /Macintosh/.test(ua) && (navigator.maxTouchPoints || 0) > 1
}

/**
 * 是否进入移动端界面。
 *
 * 优先级（先命中先返回）：
 * 1. `?shell=desktop` / `?shell=mobile`：显式强制（桌面用户想在手机上用
 *    桌面版、或想手动进移动版时使用）；
 * 2. Capacitor 原生壳：始终移动端；
 * 3. **手机/平板浏览器 UA：H5 免装直达**——用户不用装 App，安卓/iOS 打开
 *    网址即用同一套移动端界面与功能。
 */
export const shouldUseMobileShell = (): boolean => {
  let shell = ''
  try {
    shell = new URLSearchParams(window.location.search).get('shell') || ''
  } catch {
    shell = ''
  }
  if (shell === 'mobile') return true
  if (shell === 'desktop') return false

  const capacitor = (window as unknown as { Capacitor?: { isNativePlatform?: () => boolean } })
    .Capacitor
  if (capacitor?.isNativePlatform?.()) return true

  return isMobileUserAgent()
}
