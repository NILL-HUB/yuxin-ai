import { afterEach, describe, expect, it } from 'vitest'
import { isMobileUserAgent, shouldUseMobileShell } from '@/mobile/use-mobile-shell'

/** 设置 UA 与触摸点数（iPadOS 伪装场景用触摸点数区分）。 */
const setUA = (ua: string, touchPoints = 0) => {
  Object.defineProperty(window.navigator, 'userAgent', { value: ua, configurable: true })
  Object.defineProperty(window.navigator, 'maxTouchPoints', {
    value: touchPoints,
    configurable: true,
  })
}

/** 覆盖当前 URL 的 query（jsdom 下 location.search 随 history 同步）。 */
const setSearch = (search: string) => {
  window.history.replaceState({}, '', search ? `/?${search}` : '/')
}

const IPHONE_UA =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1'
const ANDROID_UA =
  'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36'
const DESKTOP_UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36'

afterEach(() => {
  window.history.replaceState({}, '', '/')
})

describe('isMobileUserAgent（H5 免装直达的判定）', () => {
  it('Android 浏览器判定为移动端', () => {
    setUA(ANDROID_UA)
    expect(isMobileUserAgent()).toBe(true)
  })

  it('iPhone Safari 判定为移动端', () => {
    setUA(IPHONE_UA)
    expect(isMobileUserAgent()).toBe(true)
  })

  it('iPadOS 13+ 伪装 Macintosh 时凭触摸点数判定为移动端', () => {
    setUA(
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15',
      5,
    )
    expect(isMobileUserAgent()).toBe(true)
  })

  it('桌面 Windows Chrome 判定为非移动端', () => {
    setUA(DESKTOP_UA)
    expect(isMobileUserAgent()).toBe(false)
  })
})

describe('shouldUseMobileShell（入口优先级）', () => {
  it('?shell=desktop 强制留在桌面端（即使手机 UA）', () => {
    setUA(IPHONE_UA)
    setSearch('shell=desktop')
    expect(shouldUseMobileShell()).toBe(false)
  })

  it('?shell=mobile 强制进移动端（桌面 UA 亦生效，便于调试）', () => {
    setUA(DESKTOP_UA)
    setSearch('shell=mobile')
    expect(shouldUseMobileShell()).toBe(true)
  })

  it('手机浏览器免参数直达移动端（H5：不用装 App 即可用同一套界面）', () => {
    setUA(ANDROID_UA)
    setSearch('')
    expect(shouldUseMobileShell()).toBe(true)
  })

  it('桌面浏览器默认留在桌面端', () => {
    setUA(DESKTOP_UA)
    setSearch('')
    expect(shouldUseMobileShell()).toBe(false)
  })
})
