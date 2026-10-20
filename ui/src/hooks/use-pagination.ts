import { computed, unref, type ComputedRef, type Ref } from 'vue'

/** 分页状态的最小结构：admin 端既有 filters / paginator 都满足。 */
export interface PaginationPageState {
  current_page: number
  page_size: number
}

export interface UsePaginationOptions {
  /** 当前页（可写 ref） */
  page: Ref<number>
  /** 每页条数（可写 ref） */
  pageSize: Ref<number>
  /** 总条数（只读 ref / computed） */
  total: Ref<number> | ComputedRef<number>
  /** 翻页或修改每页条数后的重新加载函数 */
  reload: () => unknown | Promise<unknown>
}

const normalizePositiveInt = (value: unknown, fallback: number) => {
  const parsed = Math.trunc(Number(value))
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback
}

/**
 * 把既有 `filters` / `paginator`（含 current_page / page_size）适配为可写的
 * page / pageSize ref，迁移期无需改动页面既有请求参数结构。
 */
export function paginationFromState<T extends PaginationPageState>(state: Ref<T>) {
  const page = computed({
    get: () => state.value.current_page,
    set: (value: number) => {
      state.value.current_page = normalizePositiveInt(value, 1)
    },
  })
  const pageSize = computed({
    get: () => state.value.page_size,
    set: (value: number) => {
      state.value.page_size = normalizePositiveInt(value, 20)
    },
  })
  return { page, pageSize }
}

/**
 * 列表分页的唯一状态机：翻页、修改每页条数（自动回第 1 页）、越界钳制，
 * 以及无后端分页接口的本地切片。
 *
 * 列表页禁止再手写 onPageChange / onPageSizeChange —— 一律经由本 hook。
 */
export function usePagination(options: UsePaginationOptions) {
  const { page, pageSize, total, reload } = options

  const totalPages = computed(() => {
    const size = normalizePositiveInt(unref(pageSize), 1)
    return Math.max(1, Math.ceil((Number(unref(total)) || 0) / size))
  })

  const clampPage = (next: number) => Math.min(Math.max(1, Math.trunc(Number(next)) || 1), totalPages.value)

  const onPageChange = async (next: number) => {
    const target = clampPage(next)
    if (target === page.value) return
    page.value = target
    await reload()
  }

  const onPageSizeChange = async (size: number) => {
    const nextSize = normalizePositiveInt(size, pageSize.value)
    if (nextSize === pageSize.value) return
    pageSize.value = nextSize
    page.value = 1
    await reload()
  }

  /** 搜索 / 筛选条件变化时重置到第一页（不触发加载，由调用方接着调 load）。 */
  const resetPage = () => {
    page.value = 1
  }

  /** 后端一次性返回全量时的本地分页切片（审批、我的应用、搜索结果等）。 */
  const paginateLocal = <Item>(items: readonly Item[] | null | undefined): Item[] => {
    const list = items ? Array.from(items) : []
    const start = (page.value - 1) * pageSize.value
    return list.slice(start, start + pageSize.value)
  }

  return { totalPages, onPageChange, onPageSizeChange, resetPage, paginateLocal }
}
