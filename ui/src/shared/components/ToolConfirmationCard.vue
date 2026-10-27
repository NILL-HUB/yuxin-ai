<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ToolConfirmationPrompt } from '@/shared/models/tool-confirmation'

const props = defineProps<{
  prompt: ToolConfirmationPrompt
}>()

const emit = defineEmits<{
  confirm: [id: string, remember?: boolean]
  cancel: [id: string]
  dismiss: []
}>()

const { t } = useI18n()

const cancelButtonRef = ref<HTMLElement | { $el?: HTMLElement } | null>(null)

const _riskColor = computed(() => {
  switch (props.prompt.risk_level) {
    case 'medium':
      return 'gold'
    case 'high':
      return 'orange'
    case 'sensitive':
      return 'red'
    default:
      return 'gray'
  }
})

const isDone = computed(() =>
  props.prompt.status === 'confirmed' || props.prompt.status === 'cancelled',
)

const inputRows = computed(() => {
  const input = props.prompt.tool_input || {}
  return Object.entries(input)
    .filter(([key]) => key !== 'preview_summary')
    .map(([key, value]) => ({
      key,
      value: formatInputValue(value),
    }))
})

const formatInputValue = (value: unknown): string => {
  if (typeof value === 'string') return value
  if (value === null || value === undefined) return ''
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

const statusLabel = computed(() => {
  if (props.prompt.status === 'confirmed') return t('toolConfirmation.confirmed')
  if (props.prompt.status === 'cancelled') return t('toolConfirmation.cancelled')
  return t('toolConfirmation.pending')
})

const RISK_LABEL_KEYS: Record<string, string> = {
  low: 'toolConfirmation.riskLow',
  medium: 'toolConfirmation.riskMedium',
  high: 'toolConfirmation.riskHigh',
  sensitive: 'toolConfirmation.riskSensitive',
  dangerous: 'toolConfirmation.riskDangerous',
}

const riskLabel = computed(
  () => t(RISK_LABEL_KEYS[String(props.prompt.risk_level || 'low')] || 'toolConfirmation.riskLow'),
)

/** 确认前是「我准备这样做」，确认后同一字段被回填为执行结果。 */
const summaryLabel = computed(() => {
  if (props.prompt.status === 'confirmed') return t('toolConfirmation.executionResult')
  if (props.prompt.status === 'cancelled') return t('toolConfirmation.cancelled')
  return t('toolConfirmation.plan')
})

const optionalMetaRows = computed(() => {
  const rows: { label: string; value: string }[] = []
  if (props.prompt.target_system) {
    rows.push({ label: t('toolConfirmation.targetSystem'), value: props.prompt.target_system })
  }
  if (props.prompt.target_environment) {
    rows.push({
      label: t('toolConfirmation.targetEnvironment'),
      value: props.prompt.target_environment,
    })
  }
  if (props.prompt.impact_scope) {
    rows.push({ label: t('toolConfirmation.impactScope'), value: props.prompt.impact_scope })
  }
  if (props.prompt.rollback_strategy) {
    rows.push({
      label: t('toolConfirmation.rollbackStrategy'),
      value: props.prompt.rollback_strategy,
    })
  }
  if (props.prompt.audit_hint) {
    rows.push({ label: t('toolConfirmation.auditHint'), value: props.prompt.audit_hint })
  }
  return rows
})

onMounted(() => {
  const element = cancelButtonRef.value
  if (!element) return
  if (element instanceof HTMLElement) {
    element.focus()
    return
  }
  element.$el?.focus()
})

const rememberGrant = ref(false)

// 仅当后端判定该工具允许「以后不再询问」时才显示勾选框
const canRemember = computed(
  () => !isDone.value && props.prompt.grantable === true,
)

const handleConfirm = () =>
  emit('confirm', props.prompt.id, canRemember.value ? rememberGrant.value : false)
const handleCancel = () => emit('cancel', props.prompt.id)
</script>

<template>
  <div
    class="aicss-tool-confirm"
    :class="`aicss-tool-confirm--${props.prompt.risk_level || 'low'}`"
  >
    <div class="aicss-tool-confirm__head">
      <span class="aicss-tool-confirm__title">{{ t('toolConfirmation.title') }}</span>
      <span class="aicss-tool-confirm__risk">
        <span class="aicss-tool-confirm__risk-label">{{ t('toolConfirmation.riskLevel') }}</span>
        <span class="aicss-tool-confirm__risk-value">{{ riskLabel }}</span>
      </span>
    </div>

    <div class="aicss-tool-confirm__summary">
      <div class="aicss-tool-confirm__summary-label">{{ summaryLabel }}</div>
      <div class="aicss-tool-confirm__summary-text">
        {{ props.prompt.execution_summary || t('toolConfirmation.defaultDescription') }}
      </div>
    </div>

    <div class="aicss-tool-confirm__cost">
      <span class="aicss-tool-confirm__cost-value">{{ props.prompt.spent_credits }}</span>
      <span>{{ t('billing.usage.unit') }}</span>
      <span class="aicss-tool-confirm__status"> · {{ statusLabel }}</span>
    </div>

    <dl v-if="optionalMetaRows.length > 0" class="aicss-tool-confirm__meta">
      <div v-for="row in optionalMetaRows" :key="row.label" class="aicss-tool-confirm__meta-row">
        <dt class="aicss-tool-confirm__meta-label">{{ row.label }}</dt>
        <dd class="aicss-tool-confirm__meta-value">{{ row.value }}</dd>
      </div>
    </dl>

    <details class="aicss-tool-confirm__details">
      <summary>{{ t('toolConfirmation.technicalDetails') }}</summary>
      <div class="aicss-tool-confirm__tool">{{ props.prompt.tool_name }}</div>
      <div v-if="inputRows.length > 0" class="aicss-tool-confirm__input-label">
        {{ t('toolConfirmation.toolInput') }}
      </div>
      <div v-if="inputRows.length > 0" class="aicss-tool-confirm__input-rows">
        <div v-for="row in inputRows" :key="row.key" class="aicss-tool-confirm__input-row">
          <span class="aicss-tool-confirm__input-key">{{ row.key }}</span>
          <span class="aicss-tool-confirm__input-value">{{ row.value }}</span>
        </div>
      </div>
    </details>

    <label v-if="canRemember" class="aicss-tool-confirm__remember">
      <input v-model="rememberGrant" type="checkbox" data-test="tool-remember-grant" />
      <span>{{ t('toolConfirmation.rememberGrant') }}</span>
    </label>

    <div v-if="!isDone" class="aicss-tool-confirm__actions">
      <button ref="cancelButtonRef" type="button" class="aicss-btn aicss-btn--secondary" data-test="tool-cancel" @click="handleCancel">
        {{ t('toolConfirmation.cancel') }}
      </button>
      <button type="button" class="aicss-btn aicss-btn--danger" data-test="tool-confirm" @click="handleConfirm">
        {{ t('toolConfirmation.authorize') }}
      </button>
    </div>
    <div v-else class="aicss-tool-confirm__actions">
      <button type="button" class="aicss-btn aicss-btn--secondary" data-test="tool-dismiss" @click="emit('dismiss')">
        {{ t('toolConfirmation.dismiss') }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.aicss-tool-confirm__remember {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  font-size: 12px;
  color: var(--aicss-text-2);
  cursor: pointer;
  user-select: none;
}
.aicss-tool-confirm__remember input {
  accent-color: var(--aicss-accent);
}

.aicss-tool-confirm {
  width: 100%;
  max-width: 560px;
  padding: 16px;
  border-radius: 12px;
  background: var(--aicss-surface);
  border: 1px solid var(--aicss-border);
  box-shadow: var(--aicss-shadow-card);
  font-size: 13px;
  line-height: 1.55;
  color: var(--aicss-text);
}

.aicss-tool-confirm--high,
.aicss-tool-confirm--sensitive {
  border-color: color-mix(in srgb, var(--aicss-danger) 32%, var(--aicss-border));
}

.aicss-tool-confirm--medium {
  border-color: color-mix(in srgb, var(--aicss-warning) 32%, var(--aicss-border));
}

.aicss-tool-confirm__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.aicss-tool-confirm__title {
  font-weight: 650;
  color: var(--aicss-text);
}

.aicss-tool-confirm__risk {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.aicss-tool-confirm__risk-label {
  color: var(--aicss-muted);
}

.aicss-tool-confirm__risk-value {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  border: 1px solid var(--aicss-border);
  color: var(--aicss-text-2);
  text-transform: uppercase;
  font-size: 11px;
}

.aicss-tool-confirm--high .aicss-tool-confirm__risk-value,
.aicss-tool-confirm--sensitive .aicss-tool-confirm__risk-value {
  background: var(--aicss-danger-soft);
  border-color: color-mix(in srgb, var(--aicss-danger) 26%, transparent);
  color: var(--aicss-danger);
}

.aicss-tool-confirm--medium .aicss-tool-confirm__risk-value {
  background: var(--aicss-warning-soft);
  border-color: color-mix(in srgb, var(--aicss-warning) 26%, transparent);
  color: var(--aicss-warning);
}

.aicss-tool-confirm__tool {
  margin-bottom: 6px;
  font-weight: 600;
  color: var(--aicss-text);
  overflow-wrap: anywhere;
}

.aicss-tool-confirm__summary {
  margin: 10px 0 8px;
  padding: 10px 12px;
  border-radius: 9px;
  background: var(--aicss-surface-2);
}

.aicss-tool-confirm__summary-label {
  margin-bottom: 4px;
  color: var(--aicss-muted);
  font-size: 12px;
}

.aicss-tool-confirm__summary-text {
  color: var(--aicss-text);
  white-space: pre-wrap;
  word-break: break-word;
}

.aicss-tool-confirm__cost {
  margin-bottom: 12px;
  color: var(--aicss-muted);
}

.aicss-tool-confirm__cost-value {
  font-weight: 650;
  color: var(--aicss-accent-text);
  margin-right: 2px;
}

.aicss-tool-confirm__status {
  color: var(--aicss-muted);
}

.aicss-tool-confirm__meta {
  margin: 0 0 12px;
}

.aicss-tool-confirm__meta-row {
  display: flex;
  gap: 10px;
  padding: 3px 0;
}

.aicss-tool-confirm__meta-label {
  flex: none;
  width: 96px;
  color: var(--aicss-muted);
}

.aicss-tool-confirm__meta-value {
  min-width: 0;
  color: var(--aicss-text-2);
  overflow-wrap: anywhere;
}

.aicss-tool-confirm__input-label {
  margin-bottom: 6px;
  color: var(--aicss-muted);
}

.aicss-tool-confirm__input {
  margin: 0 0 14px;
  max-height: 160px;
  overflow: auto;
  padding: 10px 12px;
  border-radius: 9px;
  background: var(--aicss-bg-subtle);
  border: 1px solid var(--aicss-border);
  color: var(--aicss-text-2);
  font-family: var(--aicss-mono);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.aicss-tool-confirm__input-rows {
  margin: 0 0 14px;
  border: 1px solid var(--aicss-border);
  border-radius: 9px;
  overflow: hidden;
}

.aicss-tool-confirm__input-row {
  display: flex;
  gap: 10px;
  padding: 8px 10px;
}

.aicss-tool-confirm__input-row + .aicss-tool-confirm__input-row {
  border-top: 1px solid var(--aicss-border);
}

.aicss-tool-confirm__input-key {
  flex: none;
  width: 110px;
  color: var(--aicss-muted);
  overflow-wrap: anywhere;
}

.aicss-tool-confirm__input-value {
  min-width: 0;
  color: var(--aicss-text-2);
  white-space: pre-wrap;
  word-break: break-word;
}

.aicss-tool-confirm__details {
  margin-bottom: 12px;
  color: var(--aicss-muted);
  font-size: 12px;
}

.aicss-tool-confirm__details summary {
  cursor: pointer;
  user-select: none;
}

.aicss-tool-confirm__details .aicss-tool-confirm__tool {
  margin-top: 8px;
}

.aicss-tool-confirm__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
