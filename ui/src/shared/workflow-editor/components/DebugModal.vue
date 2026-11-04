<script setup lang="ts">
import { useVueFlow } from '@vue-flow/core'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { formatDuration } from '@/shared/utils/duration'
import { useDebugWorkflow } from '@/shared/hooks/use-workflow'
import type { ValidatedError } from '@arco-design/web-vue'
import {
  findWorkflowOutputs,
  isTerminalNodeEvent,
  sumWorkflowLatency,
  sumWorkflowToolLatency,
  type DebugNodeResult,
} from '@/shared/workflow-editor/utils/debug-metrics'

type WorkflowInput = {
  name: string
  type: string
  required?: boolean
}

// 1.定义自定义组件所需数据
const props = defineProps({
  visible: { type: Boolean, required: true, default: false },
  workflow_id: { type: String, required: true, default: '' },
  admin: { type: Boolean, default: false },
})
const emits = defineEmits(['update:visible', 'debug-success'])
const { t } = useI18n()
const { nodes } = useVueFlow()
const form = ref<Record<string, unknown>>({})
const nodeResults = ref<DebugNodeResult[]>([])
const activatedTab = ref('input')
const {
  error: debugWorkflowError,
  loading: debugWorkflowLoading,
  handleDebugWorkflow,
} = useDebugWorkflow(props.admin)

// 2.输入变量列表动态计算函数
const inputs = computed<WorkflowInput[]>(() => {
  // 2.1 获取节点数据中的开始节点
  const startNode = nodes.value.find((item) => item.type === 'start')

  // 2.2 检查节点数据并返回
  return (startNode?.data?.inputs ?? []) as WorkflowInput[]
})

// 3.定义输出结果动态计算函数
const outputs = computed(() => {
  return findWorkflowOutputs(nodeResults.value)
})

// 3.1 判断是否存在可展示的输出（0 / 空字符串同样是合法输出，不能用真值判断）
const hasOutputs = computed(() => outputs.value !== null && outputs.value !== undefined)

// 3.2 将输出渲染为可读文本：对象/数组按 JSON 展示，避免直接插值成 `[object Object]`
const outputText = computed(() => {
  const value = outputs.value
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
})

// 4.定义整个工作流的响应耗时
const latency = computed(() => {
  return sumWorkflowLatency(nodeResults.value)
})

// 5.定义工具/插件响应耗时
const toolLatency = computed(() => {
  return sumWorkflowToolLatency(nodeResults.value)
})

// 6.定义表单提交函数
const onSubmit = async ({ errors }: { errors: Record<string, ValidatedError> | undefined }) => {
  // 6.1 运行前先将历史运行清空
  nodeResults.value = []
  debugWorkflowError.value = ''

  // 6.2 检查表单是否出错，如果出错则直接结束
  if (errors) return

  // 6.3 将tab选项切换到输出选项卡
  activatedTab.value = 'output'

  // 6.4 调用hooks发起请求：只收集节点终态事件（node_finished/node_failed），
  //     workflow_started/workflow_finished 不携带节点结果，混入会污染输出计算
  await handleDebugWorkflow(
    props.workflow_id,
    form.value,
    (event_response: Record<string, unknown>) => {
      const eventName = String(event_response?.event ?? '')
      const data = event_response?.data as Record<string, unknown> | undefined
      if (!data) return

      if (isTerminalNodeEvent(eventName)) {
        const nodeResult = data as unknown as DebugNodeResult
        nodeResults.value.push(nodeResult)
        if (eventName === 'node_failed' && !debugWorkflowError.value) {
          const title = String(nodeResult.title || '')
          const reason = String(nodeResult.error || t('workflowEditor.runFailed'))
          debugWorkflowError.value = title ? `${title}：${reason}` : reason
        }
        return
      }

      // 工作流整体失败但没有节点终态错误时，也要让用户看到失败原因
      if (eventName === 'workflow_finished') {
        const status = String(data.status ?? '')
        if (status !== 'succeeded' && !debugWorkflowError.value) {
          debugWorkflowError.value = String(data.error || t('workflowEditor.runFailed'))
        }
      }
    },
  )

  // 6.5 如果调试成功（没有错误且有输出结果），触发 debug-success 事件
  if (!debugWorkflowError.value && hasOutputs.value) {
    emits('debug-success')
  }
}

// 7.监听调试模态窗的显示或隐藏
watch(
  () => props.visible,
  (newValue) => {
    if (newValue) {
      debugWorkflowError.value = ''
      nodeResults.value = []
      activatedTab.value = 'input'
      form.value = {}
    }
  },
)
</script>

<template>
  <div
    v-if="props.visible"
    class="absolute right-0 top-0 bottom-0 w-[400px] bg-white z-50 border-l overflow-scroll scrollbar-w-none p-4"
  >
    <!-- 调试面板标题 -->
    <div class="flex items-center justify-between mb-2">
      <!-- 左侧标题 -->
      <div class="text-base font-bold text-gray-700">{{ t('workflowEditor.debugTitle') }}</div>
      <!-- 右侧关闭按钮 -->
      <a-button
        size="mini"
        type="text"
        class="!text-gray-700"
        @click="() => emits('update:visible', false)"
      >
        <template #icon>
          <icon-close />
        </template>
      </a-button>
    </div>
    <!-- tab面板 -->
    <a-tabs v-model:active-key="activatedTab">
      <a-tab-pane key="input" :title="t('workflowEditor.input')">
        <!-- 无输入数据样式 -->
        <a-empty v-if="inputs.length <= 0" class="my-4">{{ t('workflowEditor.noInputData') }}</a-empty>
        <!-- 有数据的UI -->
        <a-form :model="form" layout="vertical" @submit="onSubmit">
          <!-- 输入数据表单列表 -->
          <a-form-item
            v-for="(input, idx) in inputs"
            :key="idx"
            :field="input.name"
            :required="input.required"
            hide-asterisk
          >
            <template #label>
              <div class="flex items-center gap-2">
                <div class="">{{ input.name }}</div>
                <div v-if="input.required" class="text-red-700">*</div>
                <div class="text-xs text-gray-500 bg-gray-200 px-1 py-0.5 rounded shrink-0">
                  {{ input.type }}
                </div>
              </div>
            </template>
            <a-input
              v-if="input.type === 'string'"
              :model-value="String(form[input.name] ?? '')"
              @update:model-value="(value) => (form[input.name] = value)"
              :placeholder="t('workflowEditor.parameterValue')"
              class="!rounded-lg"
            />
            <a-input-number
              v-else-if="['int', 'float'].includes(input.type)"
              :model-value="typeof form[input.name] === 'number' ? (form[input.name] as number) : undefined"
              @update:model-value="(value) => (form[input.name] = value)"
              :placeholder="t('workflowEditor.parameterValue')"
              class="!rounded-lg"
            />
            <a-radio-group
              v-else-if="input.type === 'boolean'"
              :model-value="typeof form[input.name] === 'string' || typeof form[input.name] === 'number' || typeof form[input.name] === 'boolean' ? (form[input.name] as string | number | boolean) : undefined"
              @update:model-value="(value) => (form[input.name] = value)"
            >
              <a-radio :value="true">{{ t('common.status.active') }}</a-radio>
              <a-radio :value="false">{{ t('common.status.revoked') }}</a-radio>
            </a-radio-group>
          </a-form-item>
          <a-button
            :loading="debugWorkflowLoading"
            type="primary"
            html-type="submit"
            long
            class="rounded-lg"
          >
            <template #icon>
              <icon-play-arrow />
            </template>
            {{ t('workflowEditor.startRun') }}
          </a-button>
        </a-form>
      </a-tab-pane>
      <a-tab-pane key="output" :title="t('workflowEditor.output')">
        <!-- 运行中的状态 -->
        <div
          v-if="debugWorkflowLoading"
          class="flex flex-col gap-2 bg-green-100 rounded-lg border border-green-500 p-3 mb-2"
        >
          <!-- 加载状态 -->
          <div class="flex items-center gap-2">
            <icon-loading class="text-green-500" />
            <div class="text-green-500">{{ t('workflowEditor.running') }}</div>
          </div>
          <!-- 当前执行完成的节点 -->
          <div class="text-gray-500 text-xs">
            {{ t('workflowEditor.previewNodeSuccess', { name: nodeResults.slice(-1)[0]?.title ?? '-' }) }}
          </div>
        </div>
        <!-- 非运行时状态 -->
        <div v-else class="flex flex-col gap-2">
          <!-- 运行失败UI -->
          <div
            v-if="debugWorkflowError"
            class="flex flex-col gap-2 bg-red-100 p-3 rounded-lg border border-red-700"
          >
            <div class="flex items-center gap-2 text-red-500">
              <icon-exclamation-circle-fill />
              <div>{{ t('workflowEditor.runFailed') }}</div>
            </div>
            <div class="text-xs text-gray-500">{{ debugWorkflowError }}</div>
          </div>
          <!-- 运行成功UI -->
          <div
            v-if="hasOutputs && !debugWorkflowError"
            class="flex flex-col gap-2 bg-green-100 p-3 rounded-lg border border-green-500"
          >
            <!-- 状态统计 -->
            <div class="flex items-center gap-2 text-green-500">
              <icon-check-circle-fill />
              <div class="">{{ t('workflowEditor.runSuccess') }}</div>
            </div>
            <!-- 数据统计（后端事件不含 token 用量，不展示臆造数字） -->
            <div class="flex items-center gap-2 text-xs">
              <div class="flex-1 flex flex-col gap-2">
                <div class="text-gray-500">{{ t('workflowEditor.totalTime') }}</div>
                <div class="text-gray-700">{{ formatDuration(latency, t) }}</div>
              </div>
              <div class="flex-1 flex flex-col gap-2">
                <div class="text-gray-500">{{ t('workflowEditor.toolTime') }}</div>
                <div class="text-gray-700">{{ formatDuration(toolLatency, t) }}</div>
              </div>
            </div>
          </div>
          <!-- 运行结果 -->
          <pre
            v-if="hasOutputs"
            class="bg-gray-700 rounded-lg p-3 text-white text-xs whitespace-pre-wrap break-all font-mono"
          >{{ outputText }}</pre>
        </div>
        <!-- 空数据状态 -->
        <a-empty v-if="!debugWorkflowLoading && !hasOutputs && !debugWorkflowError" class="my-4">
          {{ t('workflowEditor.noRunResults') }}
        </a-empty>
      </a-tab-pane>
    </a-tabs>
  </div>
</template>

<style scoped></style>
