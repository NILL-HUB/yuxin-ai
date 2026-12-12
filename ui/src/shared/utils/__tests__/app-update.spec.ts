import { describe, expect, it } from 'vitest'

import {
  buildAppUpdateContent,
  compareVersion,
  type AppUpdateDecision,
  type AppUpdateManifest,
} from '@/shared/utils/app-update'

const labels = {
  version: (to: string, from: string) => `新版本 ${to}（当前 ${from}）`,
  size: (size: string) => `下载约 ${size}`,
  unknownVersion: '未知版本',
}

const decision = (currentVersion: string): AppUpdateDecision => ({
  hasUpdate: true,
  currentVersion,
  manifest: null,
})

const manifest = (overrides: Partial<AppUpdateManifest> = {}): AppUpdateManifest =>
  ({
    enabled: true,
    feed_url: '',
    version: '0.1.7',
    url: 'https://example.com/app.apk',
    size: 10 * 1024 * 1024,
    sha256: '',
    notes: '- 新功能',
    mandatory: false,
    latest_version: '0.1.7',
    ...overrides,
  }) as AppUpdateManifest

describe('compareVersion', () => {
  it('compares semver-like versions numerically', () => {
    expect(compareVersion('0.2.0', '0.1.0')).toBe(1)
    expect(compareVersion('0.1.0', '0.2.0')).toBe(-1)
    expect(compareVersion('0.1.0', '0.1.0')).toBe(0)
  })

  it('handles missing segments and a v prefix', () => {
    expect(compareVersion('1.0', '1.0.0')).toBe(0)
    expect(compareVersion('v1.2.3', '1.2.2')).toBe(1)
    expect(compareVersion('1.10.0', '1.9.9')).toBe(1)
  })

  it('handles empty input gracefully', () => {
    expect(compareVersion('', '')).toBe(0)
    expect(compareVersion('0.1.0', '')).toBe(1)
    expect(compareVersion('', '0.1.0')).toBe(-1)
  })
})

describe('buildAppUpdateContent', () => {
  it('shows the new version, download size and release notes', () => {
    const content = buildAppUpdateContent(decision('0.1.6'), manifest(), labels)
    expect(content).toContain('新版本 0.1.7（当前 0.1.6）')
    expect(content).toContain('下载约 10.0 MB')
    expect(content).toContain('- 新功能')
  })

  it('omits the size line when the manifest has no size', () => {
    const content = buildAppUpdateContent(
      decision('0.1.6'),
      manifest({ size: 0 }),
      labels,
    )
    expect(content).not.toContain('下载约')
  })

  it('falls back to the unknown-version label', () => {
    const content = buildAppUpdateContent(decision(''), manifest(), labels)
    expect(content).toContain('当前 未知版本')
  })

  it('truncates very long release notes', () => {
    const content = buildAppUpdateContent(
      decision('0.1.6'),
      manifest({ notes: '长'.repeat(1000) }),
      labels,
    )
    expect(content).toContain('…')
    expect(content.length).toBeLessThan(1000)
  })
})
