<script setup lang="ts">
import { useGetDraftAppConfig } from '@/admin/hooks/use-app'
import { isAdminRoute } from '@/shared/utils/realm'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import {
  getAdminApp,
  getAdminAppDraftConfig,
  regenerateAdminAppIcon,
} from '@/admin/services/admin-apps'
import type { AdminAppRecord } from '@/admin/services/admin-apps'
import type { DraftAppConfigForm } from '@/shared/models/app'
import { getErrorMessage } from '@/shared/utils/error'
import AgentAppAbility from '@/admin/app-editor/components/AgentAppAbility.vue'
import ModelConfig from '@/admin/app-editor/components/ModelConfig.vue'
import PresetPromptTextarea from '@/admin/app-editor/components/PresetPromptTextarea.vue'
import PreviewDebugChat from '@/admin/app-editor/components/PreviewDebugChat.vue'
import PreviewDebugHeader from '@/admin/app-editor/components/PreviewDebugHeader.vue'

// 1.页面基础数据定义
const route = useRoute()
const props = defineProps({
  app: {
    type: Object,
    default: () => {
      return {}
    },
    required: true,
  },
})
const { t } = useI18n()
const { draftAppConfigForm, loadDraftAppConfig } = useGetDraftAppConfig()
const isDraftAppConfigRefreshing = ref(false)

// admin 上下文检测：route.path 以 /admin/ 开头或 route.meta.realm === 'admin'
const isAdminContext = computed(
  () => isAdminRoute(route.path, route.meta),
)

// admin 上下文下没有 AppLayoutView 父级注入 props.app，需要本地加载应用信息
const localApp = ref<AdminAppRecord>({} as AdminAppRecord)
// 当前生效的应用对象：admin 上下文用 localApp，space 上下文用 props.app
const currentApp = computed(() =>
  isAdminContext.value ? localApp.value : props.app,
)

// 包装：加载应用基础信息（admin 上下文调用 getAdminApp，space 上下文由父级注入）
const loadApp = async (appId: string) => {
  if (!isAdminContext.value) return
  try {
    localApp.value = await getAdminApp(appId)
  } catch {
    localApp.value = {} as AdminAppRecord
  }
}

// 包装：加载应用草稿配置（admin/space 上下文自动切换）
const loadDraftAppConfigDetail = async (appId: string) => {
  if (isAdminContext.value) {
    const data = await getAdminAppDraftConfig(appId)
    draftAppConfigForm.value = {
      dialog_round: data.dialog_round,
      model_config: data.model_config,
      capabilities: data.capabilities || {},
      preset_prompt: data.preset_prompt,
      long_term_memory: data.long_term_memory,
      opening_statement: data.opening_statement,
      opening_questions: data.opening_questions,
      suggested_after_answer: data.suggested_after_answer,
      review_config: data.review_config,
      knowledge_base_ids: data.knowledge_base_ids || [],
      retrieval_config: data.retrieval_config,
      tools: data.tools,
      mcp_bindings: data.mcp_bindings || [],
      mcp_tool_snapshots: data.mcp_tool_snapshots || [],
      agent_bindings: data.agent_bindings || [],
      skills: data.skills,
      workflows: data.workflows,
      speech_to_text: data.speech_to_text,
      text_to_speech: data.text_to_speech,
    } as DraftAppConfigForm
  } else {
    await loadDraftAppConfig(appId)
  }
}

const refreshDraftAppConfig = async () => {
  const appId = String(route.params?.app_id ?? '')
  if (!appId) return

  try {
    isDraftAppConfigRefreshing.value = true
    await loadDraftAppConfigDetail(appId)
  } finally {
    isDraftAppConfigRefreshing.value = false
  }
}

// 2.页面DOM加载完毕时执行函数
onMounted(async () => {
  const appId = String(route.params?.app_id ?? '')
  // admin 上下文：先加载应用基础信息（含 app_type / debug_conversation_id）
  if (isAdminContext.value && appId) {
    await loadApp(appId)
  }
  await refreshDraftAppConfig()
})

// 图标重生成（管理端唯一入口）：用户端 /apps/<id>/regenerate-icon 对两种 JWT 都不可达
const iconRegenerating = ref(false)
const handleRegenerateIcon = async () => {
  const appId = String(route.params?.app_id ?? '')
  if (!appId) return
  iconRegenerating.value = true
  try {
    const resp = await regenerateAdminAppIcon(appId)
    const icon = resp.data?.icon
    if (icon) {
      localApp.value = { ...(localApp.value as AdminAppRecord), icon }
      Message.success(t('admin.apps.regenerateIconSuccess'))
    } else {
      // 生成器返回空串表示"未能生成"（图标生成是可选能力，不算失败）
      Message.warning(t('admin.apps.regenerateIconEmpty'))
    }
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('admin.apps.regenerateIconFailed')))
  } finally {
    iconRegenerating.value = false
  }
}

watch(
  () => [draftAppConfigForm.value.model_config?.provider, draftAppConfigForm.value.model_config?.model],
  async (newValue, oldValue) => {
    if (isDraftAppConfigRefreshing.value) return
    if (newValue[0] === oldValue?.[0] && newValue[1] === oldValue?.[1]) return
    await refreshDraftAppConfig()
  },
)
</script>

<template>
  <div class="flex flex-1 min-h-0 w-full flex-col bg-white">
    <div class="app-detail-grid grid flex-1 min-h-0 grid-cols-[minmax(0,26fr)_minmax(0,14fr)] w-full overflow-hidden">
      <!-- 左侧应用编排 -->
      <div class="app-detail-left bg-gray-50 flex min-h-0 flex-col min-w-0 overflow-hidden">
        <!-- 顶部标题 -->
        <div class="app-detail-left-header flex items-center h-16 border-b p-4 gap-4">
          <div class="text-lg text-gray-700">{{ t('appStudio.detail.title') }}</div>
          <!-- 图标重生成：管理端唯一入口（用户端同名端点对两种 JWT 都不可达） -->
          <a-tooltip v-if="isAdminContext" :content="t('admin.apps.regenerateIconHint')">
            <a-button
              size="small"
              type="text"
              :loading="iconRegenerating"
              @click="handleRegenerateIcon"
            >
              <template #icon><icon-refresh /></template>
              {{ t('admin.apps.regenerateIcon') }}
            </a-button>
          </a-tooltip>
          <!-- LLM模型配置 -->
          <model-config :dialog_round="draftAppConfigForm.dialog_round"
            v-model:model_config="draftAppConfigForm.model_config" :app_id="String(route.params?.app_id)" />
        </div>
        <!-- 底部编排区域 -->
        <div class="app-detail-main-grid grid flex-1 min-h-0 grid-cols-[minmax(0,13fr)_minmax(0,12fr)] overflow-hidden">
          <!-- 左侧人设与回复逻辑 -->
          <div class="app-detail-prompt border-r py-4 min-w-0 overflow-hidden">
            <preset-prompt-textarea
              class="min-w-0"
              v-model:preset_prompt="draftAppConfigForm.preset_prompt"
              :app_id="String(route.params?.app_id)" />
          </div>
          <!-- 右侧应用能力 -->
          <agent-app-ability
            class="app-detail-ability"
            v-model:draft_app_config="draftAppConfigForm"
            :app_id="String(route.params?.app_id)"
            @reload-draft-app-config="refreshDraftAppConfig"
          />
        </div>
      </div>
      <!-- 右侧调试与会话 -->
      <div class="app-detail-debug flex min-h-0 flex-col overflow-hidden">
        <!-- 头部信息 -->
        <preview-debug-header :app_id="String(route.params?.app_id)"
          :long_term_memory="draftAppConfigForm.long_term_memory"
          :debug_conversation_id="String(currentApp?.debug_conversation_id ?? '')"
          :admin-mode="isAdminContext" />
        <!-- 对话窗口 -->
        <preview-debug-chat
          class="flex-1 min-h-0"
          :suggested_after_answer="draftAppConfigForm.suggested_after_answer"
          :opening_questions="draftAppConfigForm.opening_questions"
          :opening_statement="draftAppConfigForm.opening_statement" 
          :capabilities="draftAppConfigForm.capabilities"
          :text_to_speech="draftAppConfigForm.text_to_speech"
          :app="currentApp" 
          :app_id="currentApp?.id"
          :admin-mode="isAdminContext" />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 顶栏内容（标题 / 图标重生成 / 模型配置）在窄屏允许换行 */
.app-detail-left-header {
  flex-wrap: wrap;
  height: auto;
  min-height: 4rem;
}

/* 右侧调试栏在宽屏下保底宽度（404 -> 360，给左侧编排留出更多空间） */
.app-detail-debug {
  min-width: 360px;
}

/* 窄屏：左右两栏改为上下堆叠并可滚动，
   每块保留独立高度，避免三栏平分后把提示词/能力面板挤成一条 */
@media (max-width: 1180px) {
  .app-detail-grid {
    grid-template-columns: minmax(0, 1fr);
    overflow-y: auto;
    gap: 8px;
  }
  .app-detail-left {
    height: 70vh;
    min-height: 420px;
  }
  .app-detail-main-grid {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
    overflow-y: auto;
  }
  .app-detail-prompt {
    border-right: none;
    border-bottom: 1px solid var(--color-neutral-3);
  }
  .app-detail-debug {
    min-width: 0;
    height: 70vh;
    min-height: 420px;
    flex: 0 0 auto;
    border-top: 1px solid var(--color-neutral-3);
  }
}
</style>
