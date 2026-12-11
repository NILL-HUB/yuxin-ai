/**
 * 附件类型分流（2026-12-04 一个 `+` 号支持所有文件）。
 *
 * 守三件事：
 * 1. **MIME 为空时靠扩展名兜底**：浏览器对 .md / .csv / .mkv 常给空 type，
 *    只看 MIME 会把能处理的文档判成不支持。
 * 2. **每类上限与后端一致**：图片 5 / 音频 3 / 视频 2 / 文档 5。
 * 3. 不支持的扩展名要能报出扩展名（便于提示用户），不能静默丢弃。
 */
import { describe, expect, it } from 'vitest'

import {
  ATTACHMENT_LIMITS,
  attachmentExtension,
  checkAttachment,
  classifyAttachment,
  classifyFiles,
} from '../use-chat-attachment-upload'

const makeFile = (name: string, type = '', size = 1024) =>
  new File([new Uint8Array(Math.min(size, 1024))], name, { type })

describe('attachmentExtension', () => {
  it('取出小写扩展名', () => {
    expect(attachmentExtension('Report.PDF')).toBe('pdf')
    expect(attachmentExtension('a.b.pptx')).toBe('pptx')
    expect(attachmentExtension('noext')).toBe('')
  })
})

describe('classifyAttachment', () => {
  it('按 MIME 识别图片/音频/视频', () => {
    expect(classifyAttachment(makeFile('x.bin', 'image/png'))).toBe('image')
    expect(classifyAttachment(makeFile('x.bin', 'audio/mpeg'))).toBe('audio')
    expect(classifyAttachment(makeFile('x.bin', 'video/mp4'))).toBe('video')
  })

  it('MIME 为空时按扩展名兜底（浏览器常见）', () => {
    expect(classifyAttachment(makeFile('notes.md'))).toBe('document')
    expect(classifyAttachment(makeFile('data.csv'))).toBe('document')
    expect(classifyAttachment(makeFile('movie.mkv'))).toBe('video')
    expect(classifyAttachment(makeFile('voice.m4a'))).toBe('audio')
    expect(classifyAttachment(makeFile('chart.png'))).toBe('image')
  })

  it('PDF 即使 MIME 为 application/pdf 也归文档', () => {
    expect(classifyAttachment(makeFile('doc.pdf', 'application/pdf'))).toBe('document')
  })

  it('未知类型返回 unsupported', () => {
    expect(classifyAttachment(makeFile('setup.exe', 'application/x-msdownload'))).toBe(
      'unsupported',
    )
    expect(classifyAttachment(makeFile('noext'))).toBe('unsupported')
  })
})

describe('classifyFiles', () => {
  it('多文件一次分组，保持顺序', () => {
    const grouped = classifyFiles([
      makeFile('a.png', 'image/png'),
      makeFile('b.pdf'),
      makeFile('c.mp4', 'video/mp4'),
      makeFile('d.exe'),
      makeFile('e.txt'),
    ])
    expect(grouped.image.map((f) => f.name)).toEqual(['a.png'])
    expect(grouped.document.map((f) => f.name)).toEqual(['b.pdf', 'e.txt'])
    expect(grouped.video.map((f) => f.name)).toEqual(['c.mp4'])
    expect(grouped.unsupported.map((f) => f.name)).toEqual(['d.exe'])
  })
})

describe('checkAttachment', () => {
  it('超过该类数量上限时拒绝', () => {
    const file = makeFile('a.png', 'image/png')
    expect(checkAttachment(file, ATTACHMENT_LIMITS.image - 1)).toBeNull()
    const reason = checkAttachment(file, ATTACHMENT_LIMITS.image)
    expect(reason).toEqual({ code: 'too_many', kind: 'image', limit: ATTACHMENT_LIMITS.image })
  })

  it('超过体积上限时拒绝并给出 MB', () => {
    const big = makeFile('a.mp4', 'video/mp4')
    Object.defineProperty(big, 'size', { value: 60 * 1024 * 1024 })
    const reason = checkAttachment(big, 0)
    expect(reason).toEqual({ code: 'too_large', kind: 'video', limitMb: 50 })
  })

  it('不支持的类型报出扩展名', () => {
    const reason = checkAttachment(makeFile('x.exe'), 0)
    expect(reason).toEqual({ code: 'unsupported', extension: 'exe' })
  })

  it('正常文件通过', () => {
    expect(checkAttachment(makeFile('a.pdf'), 0)).toBeNull()
  })
})
