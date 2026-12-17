import { afterEach, describe, expect, it, vi } from 'vitest'
import { findHorizontalScroller, isHorizontallyScrollableElement } from '@/shared/utils/horizontal-scroll'

function makeEl(className: string, scrollWidth: number, clientWidth: number, overflowX: string): HTMLElement {
  const el = document.createElement('div')
  el.className = className
  Object.defineProperty(el, 'scrollWidth', { configurable: true, value: scrollWidth })
  Object.defineProperty(el, 'clientWidth', { configurable: true, value: clientWidth })
  el.style.overflowX = overflowX
  return el
}

describe('horizontal-scroll', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('detects only overflowing auto/scroll containers', () => {
    const native = document.createElement('div')
    const auto = makeEl('auto', 500, 300, 'auto')
    const scroll = makeEl('scroll', 500, 300, 'scroll')
    const hidden = makeEl('hidden', 500, 300, 'hidden')
    const noOverflow = makeEl('fit', 300, 300, 'auto')
    document.body.append(native, auto, scroll, hidden, noOverflow)

    expect(isHorizontallyScrollableElement(auto)).toBe(true)
    expect(isHorizontallyScrollableElement(scroll)).toBe(true)
    expect(isHorizontallyScrollableElement(hidden)).toBe(false)
    expect(isHorizontallyScrollableElement(noOverflow)).toBe(false)
    document.body.innerHTML = ''
  })

  it('picks the scroller with the largest horizontal overflow', () => {
    const root = document.createElement('div')
    const small = makeEl('small', 400, 300, 'auto')
    const big = makeEl('big', 900, 300, 'auto')
    root.append(small, big)
    document.body.append(root)

    expect(findHorizontalScroller(root)).toBe(big)
    document.body.innerHTML = ''
  })

  it('ignores elements inside the sticky scrollbar itself', () => {
    const root = document.createElement('div')
    const bar = document.createElement('div')
    bar.className = 'app-table-scroll__bar'
    const fake = makeEl('fake', 900, 300, 'auto')
    bar.append(fake)
    root.append(bar)
    document.body.append(root)

    expect(findHorizontalScroller(root)).toBeNull()
    document.body.innerHTML = ''
  })

  it('uses an explicit selector when provided', () => {
    const root = document.createElement('div')
    const first = makeEl('first', 800, 300, 'auto')
    const second = makeEl('second', 400, 300, 'auto')
    root.append(first, second)
    document.body.append(root)

    expect(findHorizontalScroller(root, '.second')).toBe(second)
    document.body.innerHTML = ''
  })
})
