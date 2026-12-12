import { describe, expect, it } from 'vitest'

import { desktopDeviceSummary, platformI18nKey } from '../platform-label'

/**
 * 回归（2026-11-24 用户反馈）：设备列表直接显示 Node 的 process.platform
 * （win32），用户以为是 32 位系统。展示层统一映射为语义标签。
 */
describe('platformI18nKey', () => {
  it('maps win32 to Windows 64-bit label key', () => {
    expect(platformI18nKey('win32')).toBe('common.platform.windows64')
    expect(platformI18nKey('WIN32')).toBe('common.platform.windows64')
  })

  it('maps macOS/Linux/unknown', () => {
    expect(platformI18nKey('darwin')).toBe('common.platform.macos')
    expect(platformI18nKey('linux')).toBe('common.platform.linux')
    expect(platformI18nKey('')).toBe('common.platform.unknown')
    expect(platformI18nKey('freebsd')).toBe('common.platform.unknown')
  })

  it('maps the legacy mobile fallback to a readable label', () => {
    // 旧版手机 App 只上报 platform=mobile、os_name 为空；不能再显示「未知平台」。
    expect(platformI18nKey('mobile')).toBe('common.platform.mobile')
  })
})

describe('desktopDeviceSummary', () => {
  const labels: Record<string, string> = {
    'common.platform.mobile': '移动设备',
    'common.platform.android': 'Android',
    'common.platform.unknown': '未知平台',
  }
  const t = (key: string) => labels[key] || key

  it('shows the reported system details', () => {
    expect(
      desktopDeviceSummary(
        {
          platform: 'android',
          os_name: 'Android',
          os_version: '14',
          arch: 'arm64',
          client_version: '0.1.7',
        },
        t,
      ),
    ).toBe('Android 14 · arm64 · v0.1.7')
  })

  it('falls back to a readable mobile label for legacy rows', () => {
    expect(desktopDeviceSummary({ platform: 'mobile' }, t)).toBe('移动设备')
  })
})
