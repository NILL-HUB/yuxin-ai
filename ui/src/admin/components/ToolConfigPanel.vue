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
import AppTag from '@/shared/components/AppTag.vue'
import ApiToolCredentialPanel from '@/admin/components/ApiToolCredentialPanel.vue'
import ToolBillingPanel from '@/admin/components/ToolBillingPanel.vue'
import CredentialFieldRow from '@/admin/components/CredentialFieldRow.vue'
import {
  listBuiltinToolCredentialProviders,
  updateBuiltinToolCredential,
  type BuiltinCredentialProvider,
} from '@/shared/services/admin-tools'
import {
  getPublicAIFeature,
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

/* ---------------- API 工具「谁付钱」开关（billable） ----------------
 * 该开关的权威存储仍是 public_ai_feature_config.feature_key='api_tool'，
 * 但它的**唯一作用**就是决定 API 工具调用由用户付费还是平台承担，
 * 因此从「公共 AI 配置」页挪到此处的计费分段内联展示（用户 2026-11-30 反馈
 * 「为什么计费开关跑到公共AI配置里」）。
 */
const apiToolBillable = ref(true)
const billableLoading = ref(false)
const billableSaving = ref(false)

const loadBillable = async () => {
  billableLoading.value = true
  try {
    const feature = await getPublicAIFeature('api_tool')
    apiToolBillable.value = Boolean(feature?.billable ?? true)
  } catch {
    // 读失败保留默认（true），不阻塞凭证/计费面板
  } finally {
    billableLoading.value = false
  }
}

const saveBillable = async (value: boolean) => {
  billableSaving.value = true
  try {
    await updatePublicAIFeature('api_tool', { billable: value })
    apiToolBillable.value = value
    Message.success(t('admin.toolsAdmin.billableSaved'))
  } catch (error) {
    apiToolBillable.value = !value
    Message.error(getErrorMessage(error, t('admin.toolsAdmin.billableSaveFailed')))
  } finally {
    billableSaving.value = false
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
          <div class="cp-billable__toggle">
            <a-switch
              :model-value="apiToolBillable"
              :loading="billableSaving || billableLoading"
              @change="(value: unknown) => saveBillable(Boolean(value))"
            />
            <span class="cp-billable__state">
              {{
                apiToolBillable
                  ? t('admin.toolsAdmin.billableUser')
                  : t('admin.toolsAdmin.billablePlatform')
              }}
            </span>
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
</style>
