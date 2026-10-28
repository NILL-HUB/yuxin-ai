import { describe, expect, it } from 'vitest'
import {
  isRelativeUrl,
  isSafeImageUrl,
  isSafeMarkdownLink,
  isSafeResourceUrl,
  isSiteRelativeUrl,
  toSafeResourceHref,
} from '@/shared/utils/safe-url'

describe('safe-url', () => {
  it('allows http/https external urls', () => {
    expect(isSafeMarkdownLink('https://example.com/a')).toBe(true)
    expect(isSafeMarkdownLink('http://example.com/a')).toBe(true)
    expect(isSafeResourceUrl('https://example.com/a.png')).toBe(true)
  })

  it('allows anchors and mailto for markdown links only', () => {
    expect(isSafeMarkdownLink('#section-1')).toBe(true)
    expect(isSafeMarkdownLink('mailto:hi@example.com')).toBe(true)
    expect(isSafeImageUrl('#section-1')).toBe(false)
    expect(isSafeImageUrl('mailto:hi@example.com')).toBe(false)
  })

  it('allows site-relative and plain relative paths for links and images', () => {
    const relative = [
      '/docs/guide',
      './guide/readme.md',
      '../assets/logo.png',
      'images/cover.png',
      'cover.png',
    ]

    for (const url of relative) {
      expect(isRelativeUrl(url)).toBe(true)
      expect(isSafeMarkdownLink(url)).toBe(true)
      expect(isSafeImageUrl(url)).toBe(true)
    }

    expect(isSiteRelativeUrl('/docs/guide')).toBe(true)
    expect(isSiteRelativeUrl('./docs/guide')).toBe(false)
    expect(isSiteRelativeUrl('docs/guide')).toBe(false)
  })

  it('rejects executable and local protocols', () => {
    const dangerous = [
      'javascript:alert(1)',
      'JaVaScRiPt:alert(1)',
      'data:text/html;base64,PHNjcmlwdD4=',
      'vbscript:msgbox(1)',
      'file:///etc/passwd',
      'java\nscript:alert(1)',
      'sandbox:/mnt/data/file.svg',
      'C:\\Users\\a.txt',
    ]

    for (const url of dangerous) {
      expect(isSafeMarkdownLink(url)).toBe(false)
      expect(isSafeResourceUrl(url)).toBe(false)
      expect(toSafeResourceHref(url)).toBe('')
    }
  })

  it('rejects protocol-relative and backslash-prefixed urls', () => {
    for (const url of ['//evil.example.com/a.png', '/\\evil.example.com', '\\\\evil.example.com', '\\/evil.example.com']) {
      expect(isRelativeUrl(url)).toBe(false)
      expect(isSafeMarkdownLink(url)).toBe(false)
      expect(isSafeImageUrl(url)).toBe(false)
    }
  })

  it('rejects control characters and empty values', () => {
    expect(isSafeMarkdownLink('')).toBe(false)
    expect(isSafeMarkdownLink('/docs/\u0000guide')).toBe(false)
    expect(isSafeImageUrl('images/\u0007cover.png')).toBe(false)
  })

  it('returns safe hrefs and empty strings for unsafe values', () => {
    expect(toSafeResourceHref('/api/files/1')).toBe('/api/files/1')
    expect(toSafeResourceHref('images/cover.png')).toBe('images/cover.png')
    expect(toSafeResourceHref('javascript:alert(1)')).toBe('')
  })
})
