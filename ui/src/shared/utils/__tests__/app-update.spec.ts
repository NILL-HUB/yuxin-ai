import { describe, expect, it } from 'vitest'

import { compareVersion } from '@/shared/utils/app-update'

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
