<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { useHitKnowledgeBase } from '@/user/hooks/use-knowledge-base'
import type { HitRequest, HitResponse } from '@/shared/models/knowledge-base'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'

type RetrievalSetting = Pick<HitRequest, 'retrieval_strategy' | 'k' | 'score'>
type HitTestingForm = RetrievalSetting & { query: string }
type HitTestingSegment = HitResponse['data'][number]

// 1.定义组件接收数据以及事件
const props = defineProps({
  visible: { type: Boolean, required: true },
  dataset_id: { type: String, required: true },
})
const emits = defineEmits(['update:visible'])
const { t } = useI18n()
const retrievalSettingModalVisible = ref(false)
const defaultRetrievalSetting: RetrievalSetting = { retrieval_strategy: 'semantic', k: 5, score: 0.5 }
const retrievalSettingForm = ref<RetrievalSetting>({ ...defaultRetrievalSetting })
const hitTestingSegments = ref<HitTestingSegment[]>([])
const hitTestingForm = ref<HitTestingForm>({ query: '', ...defaultRetrievalSetting })
const { loading: hitLoading, hits, handleHit } = useHitKnowledgeBase()

// 2.定义知识库检索设置相关
const hideRetrievalSettingModal = () => {
  // 2.1 复原检索策略
  retrievalSettingForm.value = hitTestingForm.value

  // 2.2 隐藏模态窗
  retrievalSettingModalVisible.value = false
}

// 3.定义保存检索设置处理器
const saveRetrievalSetting = () => {
  // 3.1 重置检索查询片段列表
  hitTestingSegments.value = []

  // 3.2 更新检索策略
  hitTestingForm.value = { query: hitTestingForm.value.query, ...retrievalSettingForm.value }

  // 3.3 隐藏模态窗
  retrievalSettingModalVisible.value = false
}

// 4.定义隐藏召回测试模态窗
const hideHitTestingModal = () => emits('update:visible', false)

// 5.定义召回测试处理器
const handleHitTesting = async () => {
  // 5.1 判断检索的源文本是否为空
  if (hitTestingForm.value.query.trim() === '') {
    Message.error(t('space.datasets.documents.hitTesting.noQuery'))
    return
  }

  // 5.2 调用处理器执行召回测试
  await handleHit(props.dataset_id, hitTestingForm.value as HitRequest)
  hitTestingSegments.value = hits.value as unknown as HitTestingSegment[]
}

// 6.监听数据变化
watch(
  () => props.visible,
  (newValue) => {
    if (!newValue) {
      // 6.1 模态窗关闭，清空召回记录、初始化检索配置
      hitTestingSegments.value = []
      hitTestingForm.value = { query: '', ...defaultRetrievalSetting }
      retrievalSettingForm.value = defaultRetrievalSetting
    }
  },
)
</script>

<template>
  <div class="">
    <!-- 召回测试模态窗 -->
    <a-modal
      :width="1000"
      :visible="props.visible"
      hide-title
      :footer="false"
      modal-class="rounded-xl h-3/4 overflow-auto scrollbar-w-none"
      @cancel="hideHitTestingModal"
    >
      <!-- 顶部标题 -->
      <div class="flex items-center justify-between">
        <div class="text-lg font-bold text-text-2">{{ t('space.datasets.documents.hitTesting.title') }}</div>
        <a-button type="text" class="!text-text-2" size="small" @click="hideHitTestingModal">
          <template #icon>
            <icon-close />
          </template>
        </a-button>
      </div>
      <!-- 副标题 -->
      <div class="text-muted">{{ t('space.datasets.documents.hitTesting.description') }}</div>
      <!-- 中间内容区 -->
      <div class="pt-6">
        <div class="w-full flex justify-between gap-2">
          <!-- 左侧输入框 -->
          <div class="flex flex-col w-1/2">
            <!-- 顶部输入框 -->
            <div class="border border-border-strong bg-brand-soft rounded-lg flex flex-col mb-6">
              <!-- 输入框标题 -->
              <div class="flex items-center justify-between px-4 py-1.5">
                <div class="font-bold text-text">{{ t('space.datasets.documents.hitTesting.sourceText') }}</div>
                <a-button
                  size="small"
                  class="rounded-lg px-2"
                  @click="retrievalSettingModalVisible = true"
                >
                  <template #icon>
                    <icon-language />
                  </template>
                  <div v-if="hitTestingForm.retrieval_strategy === 'semantic'" class="">
                    {{ t('space.datasets.documents.hitTesting.strategies.semantic') }}
                  </div>
                  <div v-else-if="hitTestingForm.retrieval_strategy === 'full_text'" class="">
                    {{ t('space.datasets.documents.hitTesting.strategies.full_text') }}
                  </div>
                  <div v-else class="">{{ t('space.datasets.documents.hitTesting.strategies.hybrid') }}</div>
                </a-button>
              </div>
              <!-- 输入框容器 -->
              <div class="bg-surface rounded-lg p-2">
                <!-- 输入框 -->
                <a-textarea
                  v-model:model-value="hitTestingForm.query"
                  :placeholder="t('space.datasets.documents.hitTesting.queryPlaceholder')"
                  :max-length="200"
                  :auto-size="{ minRows: 6, maxRows: 6 }"
                  class="!bg-surface !border-0 mb-1"
                />
                <!-- 字符限制以及召回按钮 -->
                <div class="flex items-center justify-between">
                  <a-tag size="small" class="rounded text-text-2">
                    {{ hitTestingForm.query.length }}/200
                  </a-tag>
                  <a-button
                    :loading="hitLoading"
                    type="primary"
                    size="small"
                    class="rounded-lg"
                    @click="handleHitTesting"
                  >
                    {{ t('space.datasets.documents.hitTesting.recall') }}
                  </a-button>
                </div>
              </div>
            </div>
          </div>
          <a-divider direction="vertical" />
          <!-- 右侧召回列表 -->
          <div class="w-1/2">
            <a-spin :loading="hitLoading" class="w-full">
              <!-- 有数据的状态 -->
              <a-row v-if="hitTestingSegments.length > 0" :gutter="[16, 16]">
                <a-col v-for="segment in hitTestingSegments" :key="segment.id" :span="12">
                  <div class="p-4 bg-surface-2 rounded-lg cursor-pointer">
                    <!-- 顶部得分部分 -->
                    <div
                      v-if="hitTestingForm.retrieval_strategy === 'semantic'"
                      class="flex items-center gap-2 mb-1.5"
                    >
                      <icon-pushpin />
                      <a-progress :stroke-width="6" :show-text="false" :percent="segment.score" />
                      <div class="text-text-2 text-xs">{{ segment.score.toFixed(2) }}</div>
                    </div>
                    <!-- 中间内容部分：Markdown 渲染，保留 4 行高度限制 -->
                    <div class="text-muted h-[88px] overflow-hidden break-all">
                      <MarkdownContent :content="segment.content" variant="compact" />
                    </div>
                    <!-- 文档归属信息 -->
                    <a-divider class="my-2" />
                    <div class="flex items-center gap-2 text-muted text-xs">
                      <icon-file class="shrink-0" />
                      <div class="line-clamp-1">{{ segment.document.name }}</div>
                    </div>
                  </div>
                </a-col>
              </a-row>
              <!-- 无数据的状态 -->
              <a-empty v-else />
            </a-spin>
          </div>
        </div>
      </div>
    </a-modal>
    <!-- 检索设置模态窗 -->
    <a-modal
      :visible="retrievalSettingModalVisible"
      hide-title
      :footer="false"
      modal-class="rounded-xl"
    >
      <!-- 顶部标题 -->
      <div class="flex items-center justify-between">
        <div class="text-lg font-bold text-text-2">{{ t('space.datasets.documents.hitTesting.retrievalSettings') }}</div>
        <a-button
          type="text"
          class="!text-text-2"
          size="small"
          @click="hideRetrievalSettingModal"
        >
          <template #icon>
            <icon-close />
          </template>
        </a-button>
      </div>
      <!-- 中间表单内容 -->
      <a-form :model="retrievalSettingForm" @submit="saveRetrievalSetting" class="pt-6">
        <a-form-item field="retrieval_strategy" :label="t('space.datasets.documents.hitTesting.retrievalStrategy')" label-align="left">
          <a-radio-group
            v-model:model-value="retrievalSettingForm.retrieval_strategy"
            default-value="semantic"
            :options="[
              { label: t('space.datasets.documents.hitTesting.strategies.hybrid'), value: 'hybrid' },
              { label: t('space.datasets.documents.hitTesting.strategies.full_text'), value: 'full_text' },
              { label: t('space.datasets.documents.hitTesting.strategies.semantic'), value: 'semantic' },
            ]"
          />
        </a-form-item>
        <a-form-item field="k" :label="t('space.datasets.documents.hitTesting.maxRecall')">
          <div class="flex items-center gap-4 w-full pl-3">
            <a-slider v-model:model-value="retrievalSettingForm.k" :step="1" :min="1" :max="10" />
            <a-input-number
              v-model:model-value="retrievalSettingForm.k"
              class="w-[80px]"
              :default-value="4"
            />
          </div>
        </a-form-item>
        <a-form-item field="score" :label="t('space.datasets.documents.hitTesting.minScore')">
          <div class="flex items-center gap-4 w-full pl-3">
            <a-slider
              v-model:model-value="retrievalSettingForm.score"
              :step="0.01"
              :min="0"
              :max="0.99"
            />
            <a-input-number
              v-model:model-value="retrievalSettingForm.score"
              class="w-[80px]"
              :min="0"
              :max="0.99"
              :step="0.01"
              :precision="2"
              :default-value="0.5"
            />
          </div>
        </a-form-item>
        <!-- 底部按钮 -->
        <div class="flex items-center justify-between">
          <div class=""></div>
          <a-space :size="16">
            <a-button class="rounded-lg" @click="hideRetrievalSettingModal">{{ t('space.datasets.documents.hitTesting.cancel') }}</a-button>
            <a-button type="primary" html-type="submit" class="rounded-lg">{{ t('space.datasets.documents.hitTesting.save') }}</a-button>
          </a-space>
        </div>
      </a-form>
    </a-modal>
  </div>
</template>

<style scoped></style>
