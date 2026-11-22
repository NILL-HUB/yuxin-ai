<script setup lang="ts">
/**
 * 工具步骤卡选择器：终端/沙箱走 `ChatTerminalCard`（命令 + 输出预览），
 * 其余工具走通用 `ChatToolCallCard`。主智能体步骤与子代理明细共用本组件，
 * 保证同一份进度载荷在两个位置渲染一致。
 */
import { computed } from 'vue'
import ChatTerminalCard from './ChatTerminalCard.vue'
import ChatToolCallCard from './ChatToolCallCard.vue'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

const props = withDefaults(
  defineProps<{
    payload: TaskProgressPayload
    technical?: boolean
    /** 是否允许在终端卡内停止后台任务（仅主进度流提供 send 通道） */
    showStop?: boolean
    /** 连续同类步骤的重复次数（>1 时卡片显示 ×N，避免刷屏） */
    repeat?: number
  }>(),
  { technical: false, showStop: false, repeat: 1 },
)

const emit = defineEmits<{ (e: 'send', text: string): void }>()

const isTerminalLike = computed(() =>
  ['terminal', 'sandbox'].includes(String(props.payload.tool_kind || '')),
)
</script>

<template>
  <ChatTerminalCard
    v-if="isTerminalLike"
    :payload="payload"
    :technical="technical"
    :show-stop="showStop"
    :repeat="repeat"
    @send="(text: string) => emit('send', text)"
  />
  <ChatToolCallCard
    v-else
    :payload="payload"
    :technical="technical"
    :repeat="repeat"
    @send="(text: string) => emit('send', text)"
  />
</template>
