<script setup lang="ts">
/**
 * 提供商图标：加载失败时退化为首字兜底，避免裂图。
 *
 * 为什么需要：内置工具/模型的图标可能是外链（favicon）或后端兜底资源，
 * 外链在离线、被墙或对方站点故障时必然失败；直接 `<img>` 会显示浏览器裂图。
 * 这里统一处理 error 事件，调用方只传 src/label。
 */
import { ref, watch } from 'vue'

const props = defineProps<{
  src: string
  label?: string
  alt?: string
}>()

const failed = ref(false)
watch(
  () => props.src,
  () => {
    failed.value = false
  },
)
</script>

<template>
  <img
    v-if="!failed && src"
    :src="src"
    :alt="alt || label || ''"
    class="h-full w-full object-contain"
    @error="failed = true"
  />
  <span
    v-else
    class="flex h-full w-full items-center justify-center text-sm font-semibold text-gray-500"
  >
    {{ (label || '?').trim().charAt(0).toUpperCase() }}
  </span>
</template>
