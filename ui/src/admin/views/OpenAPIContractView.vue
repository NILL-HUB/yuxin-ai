<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { getErrorMessage } from '@/shared/utils/error'
import {
  getAdminOpenAPIContract,
  type OpenAPIDocument,
  type OpenAPIParameter,
} from '@/admin/services/openapi-contract'
import {
  authLabel,
  buildContractRows,
  contractStats,
  filterContractRows,
  methodVariant,
  paramSummary,
  type ContractRow,
} from '@/admin/views/openapi-contract/helpers'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

const { t } = useI18n()

const loading = ref(false)
const spec = ref<OpenAPIDocument | null>(null)
const keyword = ref('')
const moduleFilter = ref('')
const authFilter = ref('')
const detailVisible = ref(false)
const selected = ref<ContractRow | null>(null)

const rows = computed(() => buildContractRows(spec.value))
const stats = computed(() => contractStats(spec.value))
const modules = computed(() => [...new Set(rows.value.map((row) => row.module))].sort())
const auths = computed(() => [...new Set(rows.value.map((row) => row.auth))].sort())
const moduleOptions = computed(() => modules.value.map((value) => ({ label: value, value })))
const authOptions = computed(() => auths.value.map((value) => ({ label: value, value })))
const filtered = computed(() =>
  filterContractRows(rows.value, {
    keyword: keyword.value,
    module: moduleFilter.value,
    auth: authFilter.value,
  }),
)

const loadContract = async () => {
  loading.value = true
  try {
    spec.value = await getAdminOpenAPIContract()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.openapiContract.loadFailed')))
  } finally {
    loading.value = false
  }
}

const openDetail = (row: unknown) => {
  selected.value = row as ContractRow
  detailVisible.value = true
}

const pretty = (value: unknown) => JSON.stringify(value ?? {}, null, 2)

const paramType = (param: OpenAPIParameter) => {
  const schema = param.schema || {}
  return String(schema.type || schema['x-type'] || 'unknown')
}

const requiredLabel = (param: OpenAPIParameter) => {
  if (param.required === true) return t('admin.openapiContract.detail.requiredYes')
  if (param['x-required'] === 'unknown') return t('admin.openapiContract.detail.requiredUnknown')
  return t('admin.openapiContract.detail.requiredNo')
}

const detailParams = computed(() =>
  (selected.value?.operation.parameters || []).map((param) => ({
    ...param,
    _key: `${param.in}:${param.name}`,
  })),
)

const downloadJson = () => {
  if (!spec.value) return
  const blob = new Blob([JSON.stringify(spec.value, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = t('admin.openapiContract.downloadName')
  anchor.click()
  URL.revokeObjectURL(url)
}

onMounted(loadContract)
</script>

<template>
  <div class="p-6">
    <div class="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-2xl font-bold text-gray-900">{{ t('admin.openapiContract.title') }}</h1>
        <p class="mt-1 text-sm text-gray-600">{{ t('admin.openapiContract.description') }}</p>
      </div>
      <div class="flex items-center gap-2">
        <AppButton variant="outline" :loading="loading" @click="loadContract">
          {{ t('admin.openapiContract.actions.refresh') }}
        </AppButton>
        <AppButton variant="secondary" :disabled="!spec" @click="downloadJson">
          {{ t('admin.openapiContract.actions.download') }}
        </AppButton>
      </div>
    </div>

    <div class="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
      <AppCard variant="outline" padding="small">
        <p class="text-xs text-gray-500">{{ t('admin.openapiContract.stats.routes') }}</p>
        <p class="mt-1 text-xl font-semibold text-gray-900">{{ stats.routes }}</p>
      </AppCard>
      <AppCard variant="outline" padding="small">
        <p class="text-xs text-gray-500">{{ t('admin.openapiContract.stats.paths') }}</p>
        <p class="mt-1 text-xl font-semibold text-gray-900">{{ stats.paths }}</p>
      </AppCard>
      <AppCard variant="outline" padding="small">
        <p class="text-xs text-gray-500">{{ t('admin.openapiContract.stats.schemas') }}</p>
        <p class="mt-1 text-xl font-semibold text-gray-900">{{ stats.schemas }}</p>
      </AppCard>
      <AppCard variant="outline" padding="small">
        <p class="text-xs text-gray-500">{{ t('admin.openapiContract.stats.sse') }}</p>
        <p class="mt-1 text-xl font-semibold text-gray-900">{{ stats.sse }}</p>
      </AppCard>
    </div>

    <div class="mb-3 flex flex-wrap items-center gap-2">
      <a-input
        v-model="keyword"
        allow-clear
        class="w-72"
        :placeholder="t('admin.openapiContract.filters.searchPlaceholder')"
      />
      <a-select
        v-model="moduleFilter"
        allow-clear
        class="w-52"
        :placeholder="t('admin.openapiContract.filters.moduleAll')"
        :options="moduleOptions"
      />
      <a-select
        v-model="authFilter"
        allow-clear
        class="w-40"
        :placeholder="t('admin.openapiContract.filters.authAll')"
        :options="authOptions"
      />
      <span class="text-xs text-gray-500">
        {{ t('admin.openapiContract.filters.total', { count: filtered.length }) }}
      </span>
    </div>

    <AppEmpty v-if="!loading && !filtered.length" :title="t('admin.openapiContract.empty')" variant="inline" />

    <AppTableScroll v-else>
    <a-table
      :data="filtered"
      :loading="loading"
      :pagination="{ pageSize: 20, showTotal: true }"
      row-key="key"
      class="overflow-hidden rounded-xl border border-slate-200 bg-white"
      :scroll="{ x: 1080 }"
      @row-click="openDetail"
    >
      <template #columns>
        <a-table-column :title="t('admin.openapiContract.columns.method')" data-index="method" :width="96">
          <template #cell="{ record }">
            <AppTag :variant="methodVariant(record.method)">{{ record.method }}</AppTag>
          </template>
        </a-table-column>
        <a-table-column :title="t('admin.openapiContract.columns.path')" data-index="path" :width="360">
          <template #cell="{ record }">
            <code class="break-all font-mono text-xs text-gray-800">{{ record.path }}</code>
          </template>
        </a-table-column>
        <a-table-column :title="t('admin.openapiContract.columns.auth')" data-index="auth" :width="180">
          <template #cell="{ record }">
            <span class="text-xs text-gray-600">{{ authLabel(record) }}</span>
          </template>
        </a-table-column>
        <a-table-column :title="t('admin.openapiContract.columns.module')" data-index="module" :width="180">
          <template #cell="{ record }">
            <span class="text-xs text-gray-600">{{ record.module }}</span>
          </template>
        </a-table-column>
        <a-table-column :title="t('admin.openapiContract.columns.summary')" data-index="summary">
          <template #cell="{ record }">
            <span class="text-sm text-gray-700">{{ record.summary || '—' }}</span>
          </template>
        </a-table-column>
      </template>
    </a-table>
    </AppTableScroll>

    <a-drawer
      v-model:visible="detailVisible"
      unmount-on-close
      :width="680"
      :title="selected ? `${selected.method} ${selected.path}` : t('admin.openapiContract.detail.title')"
    >
      <template v-if="selected">
        <div class="space-y-4">
          <div>
            <p class="text-xs font-semibold text-gray-500">{{ t('admin.openapiContract.detail.summary') }}</p>
            <p class="mt-1 text-sm text-gray-800">{{ selected.summary || '—' }}</p>
          </div>

          <div class="grid grid-cols-2 gap-3 text-sm">
            <div>
              <p class="text-xs font-semibold text-gray-500">{{ t('admin.openapiContract.detail.auth') }}</p>
              <p class="mt-1 text-gray-800">{{ authLabel(selected) }}</p>
            </div>
            <div>
              <p class="text-xs font-semibold text-gray-500">{{ t('admin.openapiContract.detail.module') }}</p>
              <p class="mt-1 text-gray-800">{{ selected.module }}</p>
            </div>
            <div class="col-span-2">
              <p class="text-xs font-semibold text-gray-500">{{ t('admin.openapiContract.detail.source') }}</p>
              <p class="mt-1 break-all font-mono text-xs text-gray-600">
                {{ selected.operation['x-source'] || '—' }}
              </p>
            </div>
            <div class="col-span-2 flex flex-wrap gap-2">
              <AppTag v-if="selected.sse" variant="info">{{ t('admin.openapiContract.detail.flagSse') }}</AppTag>
              <AppTag v-if="selected.paramsIncomplete" variant="warning">
                {{ t('admin.openapiContract.detail.flagParamsIncomplete') }}
              </AppTag>
              <AppTag v-if="selected.responseIncomplete" variant="warning">
                {{ t('admin.openapiContract.detail.flagResponseIncomplete') }}
              </AppTag>
            </div>
          </div>

          <div>
            <p class="mb-2 text-xs font-semibold text-gray-500">
              {{ t('admin.openapiContract.detail.params') }}
              <span class="ml-1 font-normal text-gray-400">{{ paramSummary(selected.operation) }}</span>
            </p>
            <AppTableScroll>
            <a-table
              :data="detailParams"
              :pagination="false"
              row-key="_key"
              size="small"
              :scroll="{ x: 560 }"
            >
              <template #columns>
                <a-table-column :title="t('admin.openapiContract.detail.paramName')" data-index="name" :width="180">
                  <template #cell="{ record }">
                    <code class="font-mono text-xs">{{ record.name }}</code>
                  </template>
                </a-table-column>
                <a-table-column
                  :title="t('admin.openapiContract.detail.paramLocation')"
                  data-index="in"
                  :width="100"
                />
                <a-table-column :title="t('admin.openapiContract.detail.paramType')" :width="100">
                  <template #cell="{ record }">
                    <span class="text-xs text-gray-600">{{ paramType(record) }}</span>
                  </template>
                </a-table-column>
                <a-table-column :title="t('admin.openapiContract.detail.paramRequired')" :width="90">
                  <template #cell="{ record }">
                    <span class="text-xs text-gray-600">{{ requiredLabel(record) }}</span>
                  </template>
                </a-table-column>
              </template>
            </a-table>
            </AppTableScroll>
            <p v-if="!(selected.operation.parameters || []).length" class="text-xs text-gray-500">
              {{ t('admin.openapiContract.detail.noParams') }}
            </p>
          </div>

          <div>
            <p class="mb-2 text-xs font-semibold text-gray-500">{{ t('admin.openapiContract.detail.requestBody') }}</p>
            <pre class="max-h-64 overflow-auto rounded-lg bg-gray-50 p-3 text-xs text-gray-700">{{
              pretty(selected.operation.requestBody)
            }}</pre>
          </div>

          <div>
            <p class="mb-2 text-xs font-semibold text-gray-500">{{ t('admin.openapiContract.detail.responses') }}</p>
            <pre class="max-h-80 overflow-auto rounded-lg bg-gray-50 p-3 text-xs text-gray-700">{{
              pretty(selected.operation.responses)
            }}</pre>
          </div>
        </div>
      </template>
    </a-drawer>
  </div>
</template>
