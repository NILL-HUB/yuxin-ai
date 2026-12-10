import { beforeEach, describe, expect, it, vi } from 'vitest'

import { resolveArtifactFilename, saveArtifact } from '@/shared/utils/download-artifact'

// 2026-12-10 用户反馈：下载得到「一串字符串」文件名；桌面端点下载会弹浏览器。
// 这里锁住两件事：文件名必须可读（含扩展名补全）；桌面端必须走 saveFile。

describe('resolveArtifactFilename', () => {
  it('uses the provided name as-is when it has an extension', () => {
    expect(resolveArtifactFilename('https://cdn/x/abc123', '小红书爆款脚本.docx')).toBe(
      '小红书爆款脚本.docx',
    )
  })

  it('appends the URL extension when the provided name has none', () => {
    expect(resolveArtifactFilename('https://cdn/x/abc.mp4?sig=1', '成片')).toBe('成片.mp4')
  })

  it('falls back to the URL basename when name is empty', () => {
    expect(resolveArtifactFilename('https://cdn/x/report.pdf?sig=abc', '')).toBe('report.pdf')
  })

  it('strips path separators and illegal characters', () => {
    expect(resolveArtifactFilename('https://cdn/x/a.pdf', '../a:b*c?.pdf')).toBe('a_b_c_.pdf')
  })

  it('never returns an empty filename', () => {
    expect(resolveArtifactFilename('https://cdn/', '')).toBe('download')
  })
})

describe('saveArtifact', () => {
  const createObjectURL = vi.fn(() => 'blob:mock')
  const revokeObjectURL = vi.fn()

  beforeEach(() => {
    vi.restoreAllMocks()
    Object.defineProperty(window, 'yujianwoDesktop', { configurable: true, value: undefined })
    delete (window as unknown as { showSaveFilePicker?: unknown }).showSaveFilePicker
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL })
  })

  it('prefers the desktop saveFile bridge (save-as dialog, no browser download)', async () => {
    const saveFile = vi.fn().mockResolvedValue({ ok: true, path: 'D:/Downloads/成片.mp4' })
    Object.defineProperty(window, 'yujianwoDesktop', {
      configurable: true,
      value: { saveFile },
    })

    const result = await saveArtifact('https://cdn/x/abc.mp4', '成片')

    expect(saveFile).toHaveBeenCalledWith({
      url: 'https://cdn/x/abc.mp4',
      name: '成片.mp4',
    })
    expect(result).toMatchObject({ ok: true, path: 'D:/Downloads/成片.mp4' })
  })

  it('reports user cancellation from the desktop dialog', async () => {
    const saveFile = vi.fn().mockResolvedValue({ ok: true, cancelled: true })
    Object.defineProperty(window, 'yujianwoDesktop', { configurable: true, value: { saveFile } })

    const result = await saveArtifact('https://cdn/x/a.pdf', 'a.pdf')
    expect(result).toMatchObject({ ok: true, cancelled: true })
  })

  it('fetches a blob on web so the download keeps the readable filename', async () => {
    const blob = new Blob(['x'], { type: 'application/pdf' })
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      headers: { get: () => '1024' },
      blob: async () => blob,
    })
    vi.stubGlobal('fetch', fetchMock)
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const result = await saveArtifact('https://cdn/x/abc.pdf', '报告.pdf')

    expect(fetchMock).toHaveBeenCalled()
    expect(createObjectURL).toHaveBeenCalledWith(blob)
    expect(clickSpy).toHaveBeenCalled()
    expect(result).toMatchObject({ ok: true, method: 'browser' })
  })

  it('falls back to a direct link when fetch fails', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('cors')))
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const result = await saveArtifact('https://cdn/x/abc.pdf', '报告.pdf')
    expect(clickSpy).toHaveBeenCalled()
    expect(result).toMatchObject({ ok: true, method: 'browser' })
  })
})

  it('uses showSaveFilePicker on Chromium web to let the user choose the location', async () => {
    const writes: unknown[] = []
    const handle = {
      createWritable: vi.fn().mockResolvedValue({
        write: vi.fn(async (chunk: unknown) => {
          writes.push(chunk)
        }),
        close: vi.fn().mockResolvedValue(undefined),
      }),
    }
    const showSaveFilePicker = vi.fn().mockResolvedValue(handle)
    Object.defineProperty(window, 'showSaveFilePicker', {
      configurable: true,
      value: showSaveFilePicker,
    })
    const chunk = new Uint8Array([1, 2, 3])
    const reader = {
      read: vi
        .fn()
        .mockResolvedValueOnce({ done: false, value: chunk })
        .mockResolvedValueOnce({ done: true, value: undefined }),
    }
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({ ok: true, body: { getReader: () => reader } }),
    )

    const result = await saveArtifact('https://cdn/x/abc.mp4', '成片')

    expect(showSaveFilePicker).toHaveBeenCalledWith(
      expect.objectContaining({ suggestedName: '成片.mp4' }),
    )
    expect(writes).toEqual([chunk])
    expect(result).toMatchObject({ ok: true, method: 'picker' })
  })

  it('treats picker cancellation as a normal cancel', async () => {
    Object.defineProperty(window, 'showSaveFilePicker', {
      configurable: true,
      value: vi.fn().mockRejectedValue({ name: 'AbortError' }),
    })

    const result = await saveArtifact('https://cdn/x/abc.pdf', '报告.pdf')
    expect(result).toMatchObject({ ok: true, cancelled: true, method: 'picker' })
  })
