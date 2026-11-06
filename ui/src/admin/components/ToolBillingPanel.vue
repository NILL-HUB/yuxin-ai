<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import {
  createPricingResource,
  listPricingResources,
  updateModel,
} from '@/admin/services/admin-model-pool'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()

type ToolResource = {
  id: string
  provider: string
  display_name: string
  model_type: string
  billing_unit: string
  price_per_call: string
  cost_per_call: string
  calls: number
  sell_credits: number
  cost_credits: number
  margin_credits: number
  status: string
}

const loading = ref(false)
const rows = ref<ToolResource[]>([])
const editVisible = ref(false)
const saving = ref(false)
const editForm = ref({ id: '', display_name: '', billing_unit: 'call', price_per_call: '0.000000', cost_per_call: '0.000000' })
const createVisible = ref(false)
const createForm = ref({ provider: '', model_type: 'mcp', display_name: '', billing_unit: 'call', price_per_call: '0.000000', cost_per_call: '0.000000' })

const load = async () => {
  loading.value = true
  try {
    const result = (await listPricingResources({ group: 'api' })) as { data?: { list?: ToolResource[] } }
    rows.value = result.data?.list || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const openEdit = (item: ToolResource) => {
  editForm.value = {
    id: item.id,
    display_name: item.display_name,
    billing_unit: item.billing_unit || 'call',
    price_per_call: item.price_per_call,
    cost_per_call: item.cost_per_call,
  }
  editVisible.value = true
}

const submitEdit = async () => {
  saving.value = true
  try {
    await updateModel(editForm.value.id, {
      pricing_mode: 'per_call',
      billing_unit: editForm.value.billing_unit,
      price_per_call: editForm.value.price_per_call,
      cost_per_call: editForm.value.cost_per_call,
    })
    Message.success(t('admin.models.pricing.saved'))
    editVisible.value = false
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.pricing.saveFailed')))
  } finally {
    saving.value = false
  }
}

const submitCreate = async () => {
  if (!createForm.value.provider.trim()) {
    Message.error(t('admin.models.pricing.providerRequired'))
    return
  }
  saving.value = true
  try {
    await createPricingResource({ ...createForm.value })
    Message.success(t('admin.models.pricing.created'))
    createVisible.value = false
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.pricing.saveFailed')))
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="mb-3 flex items-center justify-between gap-3">
      <p class="text-xs text-gray-500">{{ t('admin.models.pricing.toolHint') }}</p>
      <div class="flex gap-2">
        <a-button size="small" @click="load">{{ t('admin.models.pricing.refresh') }}</a-button>
        <a-button size="small" type="primary" @click="createVisible = true">{{ t('admin.models.pricing.create') }}</a-button>
      </div>
    </div>
    <a-spin :loading="loading" class="block">
      <div class="overflow-x-auto rounded-lg border bg-white">
        <table class="w-full min-w-[900px] text-left text-sm">
          <thead class="bg-gray-50 text-gray-500">
            <tr>
              <th class="p-3">{{ t('admin.models.pricing.resource') }}</th>
              <th class="p-3">{{ t('admin.models.modelType') }}</th>
              <th class="p-3">{{ t('admin.models.pricing.price') }}</th>
              <th class="p-3">{{ t('admin.models.pricing.unit') }}</th>
              <th class="p-3">{{ t('admin.models.pricing.calls') }}</th>
              <th class="p-3">{{ t('admin.models.pricing.sell') }}</th>
              <th class="p-3">{{ t('admin.models.pricing.cost') }}</th>
              <th class="p-3">{{ t('admin.models.pricing.margin') }}</th>
              <th class="p-3">{{ t('admin.models.columns.status') }}</th>
              <th class="p-3">{{ t('admin.models.columns.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in rows" :key="item.id" class="border-t">
              <td class="p-3">
                <div class="font-medium">{{ item.display_name }}</div>
                <div class="text-xs text-gray-400">{{ item.provider }}</div>
              </td>
              <td class="p-3">{{ item.model_type }}</td>
              <td class="p-3">{{ item.price_per_call }}</td>
              <td class="p-3">{{ item.billing_unit }}</td>
              <td class="p-3">{{ item.calls }}</td>
              <td class="p-3">{{ item.sell_credits }}</td>
              <td class="p-3">{{ item.cost_credits }}</td>
              <td class="p-3" :class="item.margin_credits >= 0 ? 'text-green-600' : 'text-red-600'">{{ item.margin_credits }}</td>
              <td class="p-3"><a-tag :color="item.status === 'active' ? 'green' : 'gray'" size="small">{{ item.status }}</a-tag></td>
              <td class="p-3"><a-button size="mini" @click="openEdit(item)">{{ t('admin.models.pricing.edit') }}</a-button></td>
            </tr>
            <tr v-if="!rows.length">
              <td colspan="10" class="p-6 text-center text-gray-400">{{ t('admin.models.pricing.empty') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </a-spin>

    <a-modal v-model:visible="editVisible" :title="t('admin.models.pricing.editTitle', { name: editForm.display_name })" :ok-loading="saving" :mask-closable="false" @ok="submitEdit">
      <a-form :model="editForm" layout="vertical">
        <a-form-item :label="t('admin.models.pricing.price')"><a-input v-model="editForm.price_per_call" /></a-form-item>
        <a-form-item :label="t('admin.models.pricing.cost')"><a-input v-model="editForm.cost_per_call" /></a-form-item>
        <a-form-item :label="t('admin.models.pricing.unit')">
          <a-select v-model="editForm.billing_unit">
            <a-option value="call">{{ t('admin.models.pricing.units.call') }}</a-option>
            <a-option value="second">{{ t('admin.models.pricing.units.second') }}</a-option>
            <a-option value="image">{{ t('admin.models.pricing.units.image') }}</a-option>
          </a-select>
        </a-form-item>
      </a-form>
    </a-modal>

    <a-modal v-model:visible="createVisible" :title="t('admin.models.pricing.createTitle')" :ok-loading="saving" :mask-closable="false" @ok="submitCreate">
      <a-form :model="createForm" layout="vertical">
        <a-form-item :label="t('admin.models.pricing.resourceKey')"><a-input v-model="createForm.provider" :placeholder="t('admin.models.pricing.resourceKeyHint')" /></a-form-item>
        <a-form-item :label="t('admin.models.modelType')">
          <a-select v-model="createForm.model_type">
            <a-option value="mcp">MCP</a-option>
            <a-option value="cli">CLI</a-option>
            <a-option value="skill">Skill</a-option>
            <a-option value="builtin">内置工具</a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.pricing.displayName')"><a-input v-model="createForm.display_name" /></a-form-item>
        <a-form-item :label="t('admin.models.pricing.price')"><a-input v-model="createForm.price_per_call" /></a-form-item>
        <a-form-item :label="t('admin.models.pricing.cost')"><a-input v-model="createForm.cost_per_call" /></a-form-item>
      </a-form>
    </a-modal>
  </div>
</template>
