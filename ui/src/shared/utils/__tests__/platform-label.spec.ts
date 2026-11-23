import { describe, expect, it } from 'vitest'

import { platformI18nKey } from '../platform-label'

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
})
