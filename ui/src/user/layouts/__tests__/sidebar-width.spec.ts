import { describe, expect, it } from 'vitest'

import {
  SIDEBAR_DEFAULT_WIDTH,
  SIDEBAR_MAX_WIDTH,
  SIDEBAR_MIN_WIDTH,
  SIDEBAR_WIDTH_STORAGE_KEY,
  clampSidebarWidth,
  persistSidebarWidth,
  readStoredSidebarWidth,
} from '@/user/layouts/sidebar-width'

const createStorage = (initial: Record<string, string> = {}) => {
  const data = new Map(Object.entries(initial))
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value)
    },
    removeItem: (key: string) => {
      data.delete(key)
    },
    clear: () => data.clear(),
    key: (index: number) => [...data.keys()][index] ?? null,
    get length() {
      return data.size
    },
    dump: () => Object.fromEntries(data),
  } as Storage & { dump: () => Record<string, string> }
}

describe('sidebar width', () => {
  it('clamps to the allowed range and rounds fractional values', () => {
    expect(clampSidebarWidth(SIDEBAR_MIN_WIDTH - 100)).toBe(SIDEBAR_MIN_WIDTH)
    expect(clampSidebarWidth(SIDEBAR_MAX_WIDTH + 100)).toBe(SIDEBAR_MAX_WIDTH)
    expect(clampSidebarWidth(280.6)).toBe(281)
  })

  it('falls back to the default width for invalid values', () => {
    expect(clampSidebarWidth(Number.NaN)).toBe(SIDEBAR_DEFAULT_WIDTH)
    expect(clampSidebarWidth(Number.POSITIVE_INFINITY)).toBe(SIDEBAR_DEFAULT_WIDTH)
  })

  it('restores a stored width and ignores corrupt storage', () => {
    expect(readStoredSidebarWidth(createStorage({ [SIDEBAR_WIDTH_STORAGE_KEY]: '320' }))).toBe(320)
    expect(readStoredSidebarWidth(createStorage({ [SIDEBAR_WIDTH_STORAGE_KEY]: 'NaN' }))).toBe(
      SIDEBAR_DEFAULT_WIDTH,
    )
    expect(readStoredSidebarWidth(createStorage({ [SIDEBAR_WIDTH_STORAGE_KEY]: '0' }))).toBe(
      SIDEBAR_DEFAULT_WIDTH,
    )
    expect(readStoredSidebarWidth(null)).toBe(SIDEBAR_DEFAULT_WIDTH)
  })

  it('persists the clamped width', () => {
    const storage = createStorage()
    persistSidebarWidth(9999, storage)
    expect(storage.dump()[SIDEBAR_WIDTH_STORAGE_KEY]).toBe(String(SIDEBAR_MAX_WIDTH))
  })
})
