<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { listAdminApiTools } from '@/shared/services/admin-tools'
import {
  createModelKey,
  deleteModelKey,
  listModelKeys,
  setModelKeyStatus,
} from '@/admin/services/admin-model-pool'
import { getErrorMessage } from '@/shared/utils/error'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

const { t } = useI18n()

type CredentialRow = {
  id: string
  provider: string
  key_alias: string
  credential_fields: string[]
  has_credentials: boolean
  tenant_quota: string
  used_credits: string
  failure_count: number
  status: string
}
type ToolOption = { id: string; name: string }

const loading = ref(false)
const rows = ref<CredentialRow[]>([])
const tools = ref<ToolOption[]>([])
const modalVisible = ref(false)
const saving = ref(false)
const form = ref({
  provider: '',
  tenant_quota: '0.0000',
  credentials: [{ name: 'Authorization', value: '' }],
})

const toolName = (provider: string) => {
  const id = String(provider || '').replace(/^api_tool:/, '')
  return tools.value.find((item) => String(item.id) === id)?.name || provider
}

const load = async () => {
  loading.value = true
  try {
    const [keyResult, toolPage] = (await Promise.all([
      listModelKeys({ resource_kind: 'api_tool', page_size: 50 }),
      listAdminApiTools({ current_page: 1, page_size: 50 }),
    ])) as [
      { data?: { list?: CredentialRow[] } },
      { list?: ToolOption[] },
    ]
    rows.value = keyResult.data?.list || []
    tools.value = toolPage.list || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const openCreate = () => {
  form.value = {
    provider: tools.value[0] ? `api_tool:${tools.value[0].id}` : '',
    tenant_quota: '0.0000',
    credentials: [{ name: 'Authorization', value: '' }],
  }
  modalVisible.value = true
}

const addField = () => form.value.credentials.push({ name: '', value: '' })
const removeField = (index: number) => form.value.credentials.splice(index, 1)

const submit = async () => {
  if (!form.value.provider) {
    Message.error(t('admin.models.apiToolKey.toolRequired'))
    return
  }
  const credentials = form.value.credentials
    .map((item) => ({ name: item.name.trim(), value: item.value.trim() }))
    .filter((item) => item.name && item.value)
  if (!credentials.length) {
    Message.error(t('admin.models.apiToolKey.valueRequired'))
    return
  }
  saving.value = true
  try {
    await createModelKey({
      provider: form.value.provider,
      key_alias: toolName(form.value.provider),
      credentials,
      tenant_quota: form.value.tenant_quota || '0.0000',
    })
    Message.success(t('admin.models.messages.keyCreated'))
    modalVisible.value = false
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.createKeyFailed')))
  } finally {
    saving.value = false
  }
}

const toggle = async (row: CredentialRow) => {
  try {
    await setModelKeyStatus(row.id, row.status !== 'active')
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.updateKeyStatusFailed')))
  }
}

const remove = async (row: CredentialRow) => {
  try {
    await deleteModelKey(row.id)
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.deleteKeyFailed')))
  }
}

onMounted(load)
</script>

<template>
  <div class="min-h-[240px]">
    <div class="mb-3 flex items-center justify-between gap-3">
      <p class="text-xs text-gray-500">{{ t('admin.toolsAdmin.apiCredentialHint') }}</p>
      <div class="flex gap-2">
        <a-button size="small" @click="load">{{ t('admin.models.pricing.refresh') }}</a-button>
        <a-button size="small" type="primary" @click="openCreate">{{ t('admin.models.actions.createKey') }}</a-button>
      </div>
    </div>
    <a-spin :loading="loading" class="block">
      <AppTableScroll>
      <div class="overflow-x-auto rounded-lg border bg-white">
        <table class="w-full min-w-[960px] text-left text-sm">
          <thead class="bg-gray-50 text-gray-500">
            <tr>
              <th class="p-3">{{ t('admin.models.apiToolKey.tool') }}</th>
              <th class="p-3">{{ t('admin.models.apiToolKey.field') }}</th>
              <th class="p-3">{{ t('admin.models.columns.tenantQuota') }}</th>
              <th class="p-3">{{ t('admin.models.columns.usedCredits') }}</th>
              <th class="p-3">{{ t('admin.models.columns.failureCount') }}</th>
              <th class="p-3">{{ t('admin.models.columns.status') }}</th>
              <th class="p-3">{{ t('admin.models.columns.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id" class="border-t">
              <td class="p-3 font-medium">{{ toolName(row.provider) }}</td>
              <td class="p-3 text-xs text-gray-500">{{ (row.credential_fields || []).join(' / ') || '—' }}</td>
              <td class="p-3">{{ row.tenant_quota }}</td>
              <td class="p-3">{{ row.used_credits }}</td>
              <td class="p-3">{{ row.failure_count }}</td>
              <td class="p-3">
                <a-tag :color="row.status === 'active' ? 'green' : 'gray'" size="small">{{ row.status }}</a-tag>
                <a-tag v-if="!row.has_credentials" color="red" size="small">{{ t('admin.models.apiToolKey.unconfigured') }}</a-tag>
              </td>
              <td class="p-3">
                <a-button size="mini" @click="toggle(row)">{{ row.status === 'active' ? t('admin.models.actions.disable') : t('admin.models.actions.enable') }}</a-button>
                <a-popconfirm :content="t('admin.models.messages.deleteKeyConfirm')" @ok="remove(row)">
                  <a-button size="mini" status="danger" class="ml-1">{{ t('admin.models.actions.delete') }}</a-button>
                </a-popconfirm>
              </td>
            </tr>
            <tr v-if="!rows.length">
              <td colspan="7" class="p-6 text-center text-gray-400">{{ t('admin.toolsAdmin.apiCredentialEmpty') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      </AppTableScroll>
    </a-spin>

    <a-modal v-model:visible="modalVisible" :title="t('admin.models.apiToolKey.title')" :ok-loading="saving" :mask-closable="false" @ok="submit">
      <a-form :model="form" layout="vertical">
        <a-form-item :label="t('admin.models.apiToolKey.tool')">
          <a-select v-model="form.provider" allow-search>
            <a-option v-for="tool in tools" :key="String(tool.id)" :value="`api_tool:${String(tool.id)}`">{{ tool.name }}</a-option>
          </a-select>
        </a-form-item>
        <a-form-item v-for="(item, index) in form.credentials" :key="index" :label="t('admin.models.apiToolKey.field')">
          <div class="flex gap-2">
            <a-input v-model="item.name" :placeholder="t('admin.models.apiToolKey.fieldPlaceholder')" class="w-2/5" />
            <a-input-password v-model="item.value" :placeholder="t('admin.models.apiToolKey.valuePlaceholder')" class="flex-1" />
            <a-button v-if="form.credentials.length > 1" size="mini" @click="removeField(index)">×</a-button>
          </div>
        </a-form-item>
        <a-button size="mini" class="mb-3" @click="addField">+ {{ t('admin.models.apiToolKey.addField') }}</a-button>
        <a-form-item :label="t('admin.models.columns.tenantQuota')">
          <a-input v-model="form.tenant_quota" placeholder="0.0000" />
        </a-form-item>
      </a-form>
    </a-modal>
  </div>
</template>
