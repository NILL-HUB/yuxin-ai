<script setup lang="ts">
/**
 * 凭证与计费（合并自原三个 tab：API 工具凭证 / API 工具计费 / 内置工具凭证）。
 *
 * 为什么合并（2026-11-30 用户反馈「排列得很乱」）：
 * 原先 5 个 tab 是「资源类型 × 属性」两维交叉展开——
 *   API工具 | 内置工具 | API工具凭证 | API工具计费 | 内置工具凭证
 * 配一个 API 工具要在 3 个 tab 间来回跳；而凭证与单价本就是同一个工具的两项属性。
 *
 * 现在收敛为**一个 tab、两段**：
 * 1. 凭证（API 工具 KEY + 内置工具所需 KEY）；
 * 2. 计费（按次单价：售价 / 成本）。
 * 「谁付钱」（billable）也在这里展示，不再埋在公共 AI 配置里。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import ApiToolCredentialPanel from '@/admin/components/ApiToolCredentialPanel.vue'
import ToolBillingPanel from '@/admin/components/ToolBillingPanel.vue'
import CredentialFieldRow from '@/admin/components/CredentialFieldRow.vue'
import {
  listBuiltinToolCredentialProviders,
  updateBuiltinToolCredential,
  type BuiltinCredentialProvider,
} from '@/shared/services/admin-tools'
import {
  listToolBillingSwitches,
  updatePublicAIFeature,
} from '@/admin/services/admin-public-ai-feature'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()

type Section = 'credentials' | 'billing'
const section = ref<Section>('credentials')

/* ---------------- 内置工具凭证（原独立 tab） ---------------- */
const builtinProviders = ref<BuiltinCredentialProvider[]>([])
const builtinLoading = ref(false)
const credentialDrafts = ref<Record<string, Record<string, string>>>({})
const credentialTouched = ref(new Set<string>())
const credentialSaving = ref(new Set<string>())

const touchKey = (provider: string, key: string) => `${provider}:${key}`
const isEditing = (provider: string, key: string) =>
  credentialTouched.value.has(touchKey(provider, key))

const startEdit = (provider: string, key: string) => {
  credentialTouched.value.add(touchKey(provider, key))
  credentialTouched.value = new Set(credentialTouched.value)
}

const cancelEdit = (provider: string, key: string) => {
  credentialTouched.value.delete(touchKey(provider, key))
  credentialTouched.value = new Set(credentialTouched.value)
  const drafts = credentialDrafts.value[provider]
  if (drafts) drafts[key] = ''
}

const onInput = (provider: string, key: string, value: string) => {
  credentialDrafts.value = {
    ...credentialDrafts.value,
    [provider]: { ...(credentialDrafts.value[provider] || {}), [key]: value },
  }
}

const loadBuiltin = async () => {
  builtinLoading.value = true
  try {
    const response = await listBuiltinToolCredentialProviders()
    builtinProviders.value = response.data?.list || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolsAdmin.credentialLoadFailed')))
  } finally {
    builtinLoading.value = false
  }
}

const saveBuiltin = async (provider: string) => {
  const drafts = credentialDrafts.value[provider] || {}
  const payload = Object.fromEntries(
    Object.entries(drafts).filter(([, value]) => String(value || '').trim() !== ''),
  )
  if (!Object.keys(payload).length) {
    Message.warning(t('admin.toolsAdmin.credentialNothingToSave'))
    return
  }
  credentialSaving.value.add(provider)
  credentialSaving.value = new Set(credentialSaving.value)
  try {
    await updateBuiltinToolCredential(provider, payload)
    Message.success(t('admin.toolsAdmin.credentialSaved'))
    credentialDrafts.value[provider] = {}
    credentialTouched.value = new Set()
    await loadBuiltin()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolsAdmin.credentialSaveFailed')))
  } finally {
    credentialSaving.value.delete(provider)
    credentialSaving.value = new Set(credentialSaving.value)
  }
}

/* ---------------- 工具计费「谁付钱」开关（billable） ----------------
 * 唯一一套开关实现：公共 AI 配置只负责 AI 功能的模型绑定，不再展示工具计费行。
 * 权威存储仍是 feature_billable 读取的 billable 字段；此处按工具类别维护。
 */
type BillingSwitch = { feature_key: string; billable: boolean }
const billingSwitches = ref<BillingSwitch[]>([])
const billableLoading = ref(false)
const billableSaving = ref<Set<string>>(new Set())

const loadBillable = async () => {
  billableLoading.value = true
  try {
    const response = await listToolBillingSwitches()
    billingSwitches.value = response.items.map((item) => ({
      feature_key: item.feature_key,
      billable: Boolean(item.billable),
    }))
  } catch {
    // 读失败保留空列表，不阻塞凭证/计费面板
  } finally {
    billableLoading.value = false
  }
}

const saveBillable = async (item: BillingSwitch, value: boolean) => {
  billableSaving.value.add(item.feature_key)
  billableSaving.value = new Set(billableSaving.value)
  try {
    await updatePublicAIFeature(item.feature_key, { billable: value })
    item.billable = value
    Message.success(t('admin.toolsAdmin.billableSaved'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolsAdmin.billableSaveFailed')))
  } finally {
    billableSaving.value.delete(item.feature_key)
    billableSaving.value = new Set(billableSaving.value)
  }
}

const configuredCount = computed(
  () =>
    builtinProviders.value.reduce(
      (acc, provider) => acc + provider.keys.filter((item) => item.configured).length,
      0,
    ),
)

onMounted(() => {
  void loadBuiltin()
  void loadBillable()
})

watch(section, (value) => {
  if (value === 'credentials') void loadBuiltin()
})
</script>

<template>
  <div class="cp-page">
    <!-- 段内切换：凭证 / 计费 -->
    <div class="cp-switch">
      <button
        v-for="key in (['credentials', 'billing'] as const)"
        :key="key"
        type="button"
        class="cp-switch__btn"
        :class="{ 'is-on': section === key }"
        @click="section = key"
      >
        {{ t(`admin.toolsAdmin.sections.${key}`) }}
      </button>
    </div>

    <!-- ========== 凭证 ========== -->
    <template v-if="section === 'credentials'">
      <!-- API 工具凭证：直接复用现成面板（含 KEY 池增删改与额度） -->
      <AppCard variant="surface" padding="medium">
        <div class="cp-head">
          <h3 class="cp-head__title">{{ t('admin.toolsAdmin.credentialApiTitle') }}</h3>
          <span class="cp-head__hint">{{ t('admin.toolsAdmin.credentialApiHint') }}</span>
        </div>
        <ApiToolCredentialPanel />
      </AppCard>

      <!-- 内置工具凭证：provider 维度（联网搜索等内置工具依赖的第三方 KEY） -->
      <AppCard variant="surface" padding="medium">
        <div class="cp-head">
          <h3 class="cp-head__title">{{ t('admin.toolsAdmin.credentialBuiltinTitle') }}</h3>
          <span class="cp-head__hint">
            {{ t('admin.toolsAdmin.credentialBuiltinHint', { count: configuredCount }) }}
          </span>
        </div>
        <a-spin :loading="builtinLoading" class="block">
          <AppEmpty
            v-if="!builtinProviders.length && !builtinLoading"
            variant="inline"
            :title="t('admin.toolsAdmin.credentialEmpty')"
          />
          <div v-else class="cp-provider-list">
            <div v-for="provider in builtinProviders" :key="provider.provider" class="cp-provider">
              <div class="cp-provider__head">
                <div class="cp-provider__name">
                  {{ provider.label }}
                  <code class="cp-provider__code">{{ provider.provider }}</code>
                </div>
                <AppButton
                  variant="primary"
                  size="mini"
                  :loading="credentialSaving.has(provider.provider)"
                  @click="saveBuiltin(provider.provider)"
                >
                  {{ t('admin.toolsAdmin.credentialSave') }}
                </AppButton>
              </div>
              <div class="cp-provider__keys">
                <CredentialFieldRow
                  v-for="item in provider.keys"
                  :key="item.key"
                  :label="item.key"
                  :configured="item.configured"
                  :mask="item.masked"
                  :editing="isEditing(provider.provider, item.key)"
                  :draft="credentialDrafts[provider.provider]?.[item.key] || ''"
                  :touched="credentialTouched.has(touchKey(provider.provider, item.key))"
                  :source="item.source"
                  :source-label="
                    item.source === 'db'
                      ? t('admin.toolsAdmin.credentialSourceDb')
                      : item.source === 'env'
                        ? t('admin.toolsAdmin.credentialSourceEnv')
                        : t('admin.toolsAdmin.credentialSourceNone')
                  "
                  @start-edit="startEdit(provider.provider, item.key)"
                  @cancel-edit="cancelEdit(provider.provider, item.key)"
                  @update:value="
                    (value: string) => onInput(provider.provider, item.key, value)
                  "
                />
              </div>
            </div>
          </div>
        </a-spin>
      </AppCard>
    </template>

    <!-- ========== 计费 ========== -->
    <template v-else>
      <!-- 谁付钱：API 工具调用的计费归属（原在公共 AI 配置页，已内联至此） -->
      <AppCard variant="surface" padding="medium">
        <div class="cp-billable">
          <div class="cp-billable__text">
            <div class="cp-head__title">{{ t('admin.toolsAdmin.billableTitle') }}</div>
            <p class="cp-billable__hint">{{ t('admin.toolsAdmin.billableHint') }}</p>
          </div>
        </div>
        <div class="cp-billable__list">
          <div
            v-for="item in billingSwitches"
            :key="item.feature_key"
            class="cp-billable__row"
          >
            <span class="cp-billable__name">
              {{ t(`admin.toolsAdmin.billingSwitches.${item.feature_key}`) }}
            </span>
            <div class="cp-billable__toggle">
              <a-switch
                :model-value="item.billable"
                :loading="billableLoading || billableSaving.has(item.feature_key)"
                @change="(value: unknown) => saveBillable(item, Boolean(value))"
              />
              <span class="cp-billable__state">
                {{
                  item.billable
                    ? t('admin.toolsAdmin.billableUser')
                    : t('admin.toolsAdmin.billablePlatform')
                }}
              </span>
            </div>
          </div>
        </div>
      </AppCard>

      <AppCard variant="surface" padding="medium">
        <div class="cp-head">
          <h3 class="cp-head__title">{{ t('admin.toolsAdmin.billingTitle') }}</h3>
          <span class="cp-head__hint">{{ t('admin.toolsAdmin.billingHint') }}</span>
        </div>
        <ToolBillingPanel />
      </AppCard>
    </template>
  </div>
</template>

<style scoped>
.cp-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.cp-switch {
  display: flex;
  gap: 6px;
  padding: 4px;
  border-radius: 10px;
  background: var(--aicss-surface-3);
  width: fit-content;
}
.cp-switch__btn {
  padding: 6px 16px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--aicss-muted);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.15s ease;
}
.cp-switch__btn.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-text);
  font-weight: 600;
  box-shadow: var(--aicss-shadow-sm, 0 1px 2px rgb(0 0 0 / 6%));
}
.cp-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.cp-head__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text);
}
.cp-head__hint {
  font-size: 12px;
  color: var(--aicss-muted);
}
.cp-provider-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.cp-provider {
  border: 1px solid var(--aicss-border);
  border-radius: 10px;
  padding: 12px;
}
.cp-provider__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}
.cp-provider__name {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text);
}
.cp-provider__code {
  font-size: 11px;
  font-weight: 400;
  color: var(--aicss-muted);
}
.cp-provider__keys {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cp-billable {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}
.cp-billable__text {
  min-width: 240px;
  flex: 1;
}
.cp-billable__hint {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.cp-billable__toggle {
  display: flex;
  align-items: center;
  gap: 10px;
}
.cp-billable__state {
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-text);
  white-space: nowrap;
}
.cp-billable__list {
  margin-top: 14px;
  border-top: 1px solid var(--aicss-border);
}
.cp-billable__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 0;
  border-bottom: 1px solid var(--aicss-border);
}
.cp-billable__row:last-child {
  border-bottom: 0;
}
.cp-billable__name {
  font-size: 13px;
  color: var(--aicss-text);
}
</style>
