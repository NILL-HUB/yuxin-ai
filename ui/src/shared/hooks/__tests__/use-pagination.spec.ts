import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'

describe('usePagination', () => {
  it('翻页时写入页码并重新加载', async () => {
    const page = ref(1)
    const pageSize = ref(20)
    const total = ref(100)
    const reload = vi.fn().mockResolvedValue(undefined)
    const { onPageChange } = usePagination({ page, pageSize, total, reload })

    await onPageChange(3)

    expect(page.value).toBe(3)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('点击当前页不重复加载', async () => {
    const page = ref(2)
    const pageSize = ref(20)
    const total = ref(100)
    const reload = vi.fn().mockResolvedValue(undefined)
    const { onPageChange } = usePagination({ page, pageSize, total, reload })

    await onPageChange(2)

    expect(reload).not.toHaveBeenCalled()
  })

  it('页码越界时钳制到有效范围', async () => {
    const page = ref(1)
    const pageSize = ref(20)
    const total = ref(45)
    const reload = vi.fn().mockResolvedValue(undefined)
    const { onPageChange, totalPages } = usePagination({ page, pageSize, total, reload })

    expect(totalPages.value).toBe(3)
    await onPageChange(99)
    expect(page.value).toBe(3)
    await onPageChange(0)
    expect(page.value).toBe(1)
  })

  it('修改每页条数时回到第一页', async () => {
    const page = ref(4)
    const pageSize = ref(20)
    const total = ref(200)
    const reload = vi.fn().mockResolvedValue(undefined)
    const { onPageSizeChange } = usePagination({ page, pageSize, total, reload })

    await onPageSizeChange(50)

    expect(pageSize.value).toBe(50)
    expect(page.value).toBe(1)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('本地分页按当前页切片', () => {
    const page = ref(2)
    const pageSize = ref(2)
    const total = ref(5)
    const { paginateLocal } = usePagination({ page, pageSize, total, reload: () => {} })

    expect(paginateLocal([1, 2, 3, 4, 5])).toEqual([3, 4])
    page.value = 3
    expect(paginateLocal([1, 2, 3, 4, 5])).toEqual([5])
  })

  it('paginationFromState 与既有 filters 双向同步', async () => {
    const filters = ref({ current_page: 1, page_size: 20, keyword: '' })
    const { page, pageSize } = paginationFromState(filters)
    const total = ref(100)
    const reload = vi.fn().mockResolvedValue(undefined)
    const { onPageChange, onPageSizeChange } = usePagination({
      page,
      pageSize,
      total,
      reload,
    })

    await onPageChange(2)
    expect(filters.value.current_page).toBe(2)
    expect(filters.value.keyword).toBe('')

    await onPageSizeChange(10)
    expect(filters.value.page_size).toBe(10)
    expect(filters.value.current_page).toBe(1)
  })
})
