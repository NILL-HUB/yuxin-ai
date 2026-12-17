/**
 * 横向滚动检测（AppTableScroll 的纯 DOM 探测逻辑）。
 *
 * 宽表格的横向滚动容器有两类：
 * - 页面手写的原生 `overflow-x: auto/scroll` 包装（普通 table 外层的滚动 div）；
 * - Arco Table 自带的横向滚动层（`.arco-table-content-scroll-x`）。
 * 这里统一按「实际可横向滚动且溢出最大」的元素识别，调用方无需写死选择器。
 */
export function isHorizontallyScrollableElement(el: HTMLElement): boolean {
  if (el.scrollWidth <= el.clientWidth + 2) return false
  const style = window.getComputedStyle(el)
  return style.overflowX === 'auto' || style.overflowX === 'scroll'
}

export function findHorizontalScroller(root: HTMLElement, selector?: string): HTMLElement | null {
  if (selector) {
    return root.querySelector<HTMLElement>(selector)
  }
  let best: HTMLElement | null = null
  let bestOverflow = 0
  for (const node of Array.from(root.querySelectorAll<HTMLElement>('*'))) {
    if (node.closest('.app-table-scroll__bar')) continue
    if (!isHorizontallyScrollableElement(node)) continue
    const overflow = node.scrollWidth - node.clientWidth
    if (overflow > bestOverflow) {
      best = node
      bestOverflow = overflow
    }
  }
  return best
}
