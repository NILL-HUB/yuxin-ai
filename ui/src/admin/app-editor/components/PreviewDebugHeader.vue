<script setup lang="ts">
import { useGetDebugConversationSummary, useUpdateDebugConversationSummary } from '@/shared/hooks/use-app'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ConversationVariableDrawer from './ConversationVariableDrawer.vue'
import WorkflowDebugPanel from './WorkflowDebugPanel.vue'
import WorkflowRunHistoryDrawer from './WorkflowRunHistoryDrawer.vue'

// 1.定义自定义组件所需数据
const { t } = useI18n()
const props = defineProps({
  app_id: { type: String, required: true },
  app_type: { type: String, default: '' },
  workflow_id: { type: String, default: '' },
  long_term_memory: {
    type: Object,
    default: () => {
      return { enable: false }
    },
    required: true,
  },
  debug_conversation_id: {
    type: String,
    default: '',
  },
  adminMode: {
    type: Boolean,
    default: false,
  },
})
const { debug_conversation_summary, loadDebugConversationSummary } =
  useGetDebugConversationSummary({ admin: props.adminMode })
const { loading, handleUpdateDebugConversationSummary } = useUpdateDebugConversationSummary({
  admin: props.adminMode,
})
const summaryModalVisible = ref(false)
const variableDrawerVisible = ref(false)
const debugPanelVisible = ref(false)
const runHistoryVisible = ref(false)

// 2.模态窗打开处理器
const openSummaryModal = async () => {
  // 2.1 调用API获取长期记忆
  await loadDebugConversationSummary(props.app_id)

  // 2.2 开启模态窗
  summaryModalVisible.value = true
}
</script>

<template>
  <div class="">
    <!-- 预览与调试头组件 -->
    <div class="flex items-center justify-between border-b border-border-c h-[64px] px-4">
      <div class="text-lg text-text-2">{{ t('appStudio.debug.title') }}</div>
      <div class="flex items-center gap-2">
        <a-button
          :disabled="!props.long_term_memory?.enable"
          size="mini"
          type="text"
          class="rounded-lg px-1 !text-brand-text"
          @click="openSummaryModal"
        >
          <template #icon>
            <icon-save />
          </template>
          {{ t('appStudio.debug.longTermMemory') }}
        </a-button>
        <a-button
          :disabled="!props.debug_conversation_id"
          size="mini"
          type="text"
          class="rounded-lg px-1 !text-brand-text"
          @click="variableDrawerVisible = true"
        >
          <template #icon>
            <icon-storage />
          </template>
          {{ t('appStudio.debug.conversationVariables.button') }}
        </a-button>
        <a-button
          v-if="props.app_type === 'workflow'"
          size="mini"
          type="text"
          class="rounded-lg px-1 !text-brand-text"
          @click="debugPanelVisible = true"
        >
          <template #icon>
            <icon-play-arrow />
          </template>
          {{ t('appStudio.debug.workflowDebug.button') }}
        </a-button>
        <a-button
          v-if="props.app_type === 'workflow'"
          :disabled="!props.workflow_id"
          size="mini"
          type="text"
          class="rounded-lg px-1 !text-brand-text"
          @click="runHistoryVisible = true"
        >
          <template #icon>
            <icon-history />
          </template>
          {{ t('appStudio.debug.executionHistory.button') }}
        </a-button>
      </div>
    </div>
    <!-- 长期记忆模态窗 -->
    <a-modal
      :width="520"
      v-model:visible="summaryModalVisible"
      hide-title
      :footer="false"
      modal-class="rounded-xl"
    >
      <!-- 顶部标题 -->
      <div class="flex items-center justify-between">
        <div class="text-lg font-bold text-text-2">
          {{ t('appStudio.debug.longTermMemory') }}
        </div>
        <a-button
          type="text"
          class="!text-text-2"
          size="small"
          @click="summaryModalVisible = false"
        >
          <template #icon>
            <icon-close />
          </template>
        </a-button>
      </div>
      <!-- 底部表单 -->
      <div class="pt-6">
        <a-textarea
          v-model:model-value="debug_conversation_summary"
          :placeholder="t('appStudio.debug.longTermMemoryPlaceholder')"
          show-word-limit
          :max-length="2000"
          :auto-size="{ minRows: 8, maxRows: 8 }"
        />
        <!-- 底部按钮 -->
        <div class="flex items-center justify-between">
          <div class=""></div>
          <a-space :size="16">
            <a-button class="rounded-lg" @click="summaryModalVisible = false">
              {{ t('common.actions.cancel') }}
            </a-button>
            <a-button
              :loading="loading"
              type="primary"
              class="rounded-lg"
              @click="
                async () => {
                  await handleUpdateDebugConversationSummary(
                    props.app_id,
                    debug_conversation_summary,
                  )
                  summaryModalVisible = false
                }
              "
            >
              {{ t('common.actions.save') }}
            </a-button>
          </a-space>
        </div>
      </div>
    </a-modal>
    <!-- 会话变量抽屉 -->
    <ConversationVariableDrawer
      v-model:visible="variableDrawerVisible"
      :conversation_id="String(props.debug_conversation_id ?? '')"
    />
    <!-- 工作流调试面板 -->
    <WorkflowDebugPanel
      v-model:visible="debugPanelVisible"
      :app_id="props.app_id"
      :admin-mode="props.adminMode"
    />
    <!-- 工作流执行历史抽屉 -->
    <WorkflowRunHistoryDrawer
      v-model:visible="runHistoryVisible"
      :workflow_id="props.workflow_id"
    />
  </div>
</template>

<style scoped></style>
