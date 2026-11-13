import { describe, expect, it } from 'vitest'
import {
  formatFileCenterShort,
  parseFileCenterTime,
} from '../file-time'

describe('file center time', () => {
  it('把无时区的后端 ISO 时间按 UTC 解析', () => {
    const date = parseFileCenterTime('2026-11-13T03:47:00')
    expect(date?.toISOString()).toBe('2026-11-13T03:47:00.000Z')
  })

  it('已带时区的时间不做二次偏移', () => {
    const utc = parseFileCenterTime('2026-11-13T03:47:00Z')
    const shanghai = parseFileCenterTime('2026-11-13T11:47:00+08:00')
    expect(utc?.getTime()).toBe(Date.UTC(2026, 10, 13, 3, 47))
    expect(shanghai?.getTime()).toBe(utc?.getTime())
  })

  it('本机文件 mtime（epoch 毫秒）直接按时间戳解析', () => {
    const epoch = Date.UTC(2026, 10, 13, 3, 47)
    expect(parseFileCenterTime(epoch)?.getTime()).toBe(epoch)
  })

  it('空值与非法值返回 null/空串', () => {
    expect(parseFileCenterTime(null)).toBeNull()
    expect(parseFileCenterTime('')).toBeNull()
    expect(formatFileCenterShort(undefined)).toBe('')
  })

  it('短格式输出本地时区的 MM-DD HH:mm', () => {
    const date = new Date(2026, 10, 13, 11, 47)
    expect(formatFileCenterShort(date.toISOString())).toBe('11-13 11:47')
  })
})
