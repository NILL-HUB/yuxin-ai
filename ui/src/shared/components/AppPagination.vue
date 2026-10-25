<script setup lang="ts">
/**
 * 统一分页条：全站列表分页的唯一入口。
 *
 * 统一了 total / 页码 / 每页条数、页大小选项、跳页与对齐方式；
 * 交互状态由 `usePagination` 提供，页面不再手写 <a-pagination>。
 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    total: number
    current: number
    pageSize: number
    /** 是否展示每页条数切换 */
    showPageSize?: boolean
    /** 是否展示总条数 */
    showTotal?: boolean
    /** 是否展示跳页 */
    showJumper?: boolean
    pageSizeOptions?: number[]
    size?: 'mini' | 'small' | 'medium' | 'large'
    align?: 'start' | 'center' | 'end'
    disabled?: boolean
    /** 只有一页时隐藏（紧凑面板使用） */
    hideOnSinglePage?: boolean
  }>(),
  {
    showPageSize: true,
    showTotal: true,
    showJumper: false,
    pageSizeOptions: () => [10, 20, 50],
    size: 'small',
    align: 'end',
    disabled: false,
    hideOnSinglePage: false,
  },
)

const emit = defineEmits<{
  (e: 'change', page: number): void
  (e: 'page-size-change', size: number): void
}>()

const visible = computed(() => {
  if (!props.hideOnSinglePage) return true
  return props.total > props.pageSize
})
</script>

<template>
  <div v-if="visible" class="app-pagination" :class="`app-pagination--${align}`">
    <a-pagination
      :total="total"
      :current="current"
      :page-size="pageSize"
      :page-size-options="pageSizeOptions"
      :size="size"
      :disabled="disabled"
      :show-total="showTotal"
      :show-page-size="showPageSize"
      :show-jumper="showJumper"
      @change="(page: number) => emit('change', page)"
      @page-size-change="(size: number) => emit('page-size-change', size)"
    />
  </div>
</template>

<style scoped>
.app-pagination {
  display: flex;
  width: 100%;
  margin-top: 4px;
}

.app-pagination--start {
  justify-content: flex-start;
}

.app-pagination--center {
  justify-content: center;
}

.app-pagination--end {
  justify-content: flex-end;
}
</style>
