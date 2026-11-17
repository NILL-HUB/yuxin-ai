/**
 * 移动端壳的共享状态（单一权威）。
 *
 * - `place`：当前执行位置（`cloud` 或设备 id）——会话列表与「我的」共用同一状态。
 * - `onboarded`：首次引导是否完成。
 *
 * 2026-11-17 收敛：导航统一为「极简首屏 + 二级页返回」，
 * 不再保留 drawer / tabs 两套导航切换。
 */
import { computed, ref } from 'vue'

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

const place = ref<string>(read(PLACE_KEY) || 'cloud')
const onboarded = ref<boolean>(read(ONBOARD_KEY) === '1')

export const useMobileShell = () => ({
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
 * 1. `?shell=desktop` / `?shell=mobile`：显式强制；
 * 2. Capacitor 原生壳：始终移动端；
 * 3. 手机/平板浏览器 UA：H5 免装直达。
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
