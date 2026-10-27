<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { codeAssistantChat } from '@/shared/services/ai'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import { getErrorMessage } from '@/shared/utils/error'
import 'highlight.js/styles/github.css'
import { useI18n } from 'vue-i18n'

const props = defineProps({
  visible: {
    type: Boolean,
    default: false,
  },
  currentCode: {
    type: String,
    default: '',
  },
})

const emits = defineEmits(['update:visible', 'insert-code'])
const { locale } = useI18n()
const isEnglish = computed(() => locale.value === 'en-US')

const localVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emits('update:visible', value),
})

const userQuestion = ref('')
const aiResponse = ref('')
/** 实际交给 Markdown 渲染的文本：按帧合并 SSE 增量，避免每个 token 全量重渲染 */
const renderedResponse = ref('')
const isLoading = ref(false)
let renderRafId: number | null = null

const scheduleRender = () => {
  if (renderRafId !== null) return
  renderRafId = requestAnimationFrame(() => {
    renderRafId = null
    renderedResponse.value = aiResponse.value
  })
}

watch(aiResponse, scheduleRender)

onBeforeUnmount(() => {
  if (renderRafId !== null) {
    cancelAnimationFrame(renderRafId)
    renderRafId = null
  }
})

watch(
  () => props.visible,
  (newVisible) => {
    if (newVisible) {
      userQuestion.value = ''
      aiResponse.value = ''
      renderedResponse.value = ''
    }
  },
)

const extractPythonCode = (content: string): string => {
  const pythonFence = content.match(/```python\s*([\s\S]*?)```/i)
  if (pythonFence?.[1]) {
    return pythonFence[1].trim()
  }

  const genericFence = content.match(/```[\w-]*\s*([\s\S]*?)```/)
  if (genericFence?.[1]) {
    return genericFence[1].trim()
  }

  return ''
}

const generatedCode = computed(() => extractPythonCode(aiResponse.value))
const canUseCode = computed(() => generatedCode.value.trim() !== '')

const handleClose = () => {
  localVisible.value = false
}

const handleSubmit = async () => {
  const question = userQuestion.value.trim()
  if (!question) {
    Message.warning(isEnglish.value ? 'Please describe your request' : '请输入需求描述')
    return
  }

  isLoading.value = true
  aiResponse.value = ''

  try {
    const response = await codeAssistantChat(question, (eventResponse) => {
      const content = String((eventResponse?.data as { content?: string } | undefined)?.content ?? '')
      if (!content) return
      aiResponse.value += content
    })

    if (response && typeof response === 'object' && 'code' in response) {
      throw new Error(String((response as { message?: string }).message || (isEnglish.value ? 'AI request failed' : 'AI 请求失败')))
    }

    if (!aiResponse.value.trim()) {
      Message.warning(isEnglish.value ? 'AI returned no content. Please try again.' : 'AI 未返回内容，请重试')
    }
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, isEnglish.value ? 'AI request failed. Please try again later.' : 'AI 请求失败，请稍后重试'))
  } finally {
    isLoading.value = false
  }
}

const handleInsertCode = () => {
  if (!canUseCode.value) {
    Message.warning(isEnglish.value ? 'No insertable code block detected' : '未检测到可插入的代码块')
    return
  }

  emits('insert-code', generatedCode.value)
  Message.success(isEnglish.value ? 'Code inserted' : '代码已插入')
  handleClose()
}
</script>

<template>
  <teleport to="body">
    <div
      v-if="localVisible"
      class="fixed inset-0 z-[1200] flex items-center justify-center bg-black/40 p-4"
      @click.self="handleClose"
    >
      <div class="w-full max-w-[760px] rounded-xl border border-gray-200 bg-white shadow-2xl" @click.stop>
        <div class="flex h-12 items-center justify-between border-b border-gray-200 px-4">
          <div class="flex items-center gap-2">
            <icon-robot class="text-blue-600" :size="18" />
            <span class="text-sm font-semibold text-gray-800">{{ isEnglish ? 'Python Code Generation AI Assistant' : 'Python代码生成AI助手' }}</span>
          </div>
          <a-button type="text" size="mini" class="!text-gray-500" @click="handleClose">
            <template #icon>
              <icon-close />
            </template>
          </a-button>
        </div>

        <div class="flex flex-col gap-3 p-4">
          <div v-if="aiResponse || isLoading" class="max-h-[360px] overflow-y-auto rounded-lg border border-gray-200 bg-gray-50 p-3">
            <div v-if="isLoading" class="mb-2 flex items-center gap-2 text-xs text-gray-500">
              <a-spin :size="14" />
              <span>{{ isEnglish ? 'AI is generating code...' : 'AI 正在生成代码...' }}</span>
            </div>

            <MarkdownContent
              v-if="renderedResponse"
              :content="renderedResponse"
              class="assistant-markdown"
            />

            <div class="mt-3 flex items-center gap-2">
              <a-button type="primary" size="small" :disabled="!canUseCode" @click="handleInsertCode">
                <template #icon>
                  <icon-plus />
                </template>
                {{ isEnglish ? 'Insert into editor' : '插入编辑器' }}
              </a-button>
            </div>
          </div>

          <div class="flex h-[50px] items-center gap-2 rounded-full border border-gray-200 px-4">
            <input
              v-model="userQuestion"
              type="text"
              class="flex-1 bg-transparent text-sm outline-0"
              :disabled="isLoading"
              :placeholder="isEnglish ? 'Describe the Python code you want, for example: parse parameters and return statistics' : '描述你想要的 Python 代码，例如：解析参数并返回统计结果'"
              @keydown.enter.prevent="handleSubmit"
            />
            <a-button
              type="text"
              shape="circle"
              :loading="isLoading"
              :disabled="isLoading"
              @click="handleSubmit"
            >
              <template #icon>
                <icon-send :size="16" class="!text-blue-700" />
              </template>
            </a-button>
          </div>
        </div>
      </div>
    </div>
  </teleport>
</template>

<style scoped>
@reference "tailwindcss";
:deep(.assistant-markdown) {
  @apply text-sm leading-relaxed;
}

:deep(.assistant-markdown pre) {
  @apply bg-gray-900 text-gray-100 p-3 rounded-lg overflow-x-auto my-2;
  font-family: 'Monaco', 'Menlo', monospace;
  font-size: 13px;
  line-height: 1.6;
}

:deep(.assistant-markdown pre code) {
  @apply bg-transparent text-gray-100 p-0;
}

:deep(.assistant-markdown code) {
  @apply bg-blue-100 text-blue-800 px-1 py-0.5 rounded text-xs;
}

/* 代码块外壳（.md-code-*）统一由全局 markdown.css 提供 */
</style>
