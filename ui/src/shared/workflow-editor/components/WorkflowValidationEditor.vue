<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { applyValidationRule } from '../utils/validation-rules'

/** 工作流变量业务校验规则编辑器（输入/输出共用）。 */
const props = defineProps<{
  modelValue?: Record<string, unknown>
  type?: string
}>()
const emit = defineEmits<{
  'update:modelValue': [value: Record<string, unknown>]
}>()

const { t } = useI18n()
const rules = computed<Record<string, unknown>>(() => props.modelValue || {})
const isString = computed(() => (props.type || 'string') === 'string')
const isNumber = computed(() => ['int', 'float'].includes(props.type || ''))

const update = (key: string, value: unknown) => {
  emit('update:modelValue', applyValidationRule(rules.value, key, value))
}

const formatOptions = computed(() => [
  { label: t('workflowEditor.validation.formats.date'), value: 'date' },
  { label: t('workflowEditor.validation.formats.datetime'), value: 'datetime' },
  { label: t('workflowEditor.validation.formats.email'), value: 'email' },
  { label: t('workflowEditor.validation.formats.url'), value: 'url' },
  { label: t('workflowEditor.validation.formats.uuid'), value: 'uuid' },
])
</script>

<template>
  <details class="mt-2 rounded border border-border-c/60 bg-white/70 p-2">
    <summary class="cursor-pointer select-none text-xs text-subtle">
      {{ t('workflowEditor.validation.title') }}
    </summary>
    <div class="mt-2 grid grid-cols-2 gap-2 text-xs">
      <template v-if="isString">
        <label class="flex items-center gap-1 text-subtle">
          <a-checkbox
            :model-value="rules.allow_empty === true"
            @change="update('allow_empty', Boolean($event))"
          />
          {{ t('workflowEditor.validation.allowEmpty') }}
        </label>
        <a-input-number
          size="mini"
          :model-value="rules.min_length as number | undefined"
          :placeholder="t('workflowEditor.validation.minLength')"
          @update:model-value="update('min_length', $event)"
        />
        <a-input-number
          size="mini"
          :model-value="rules.max_length as number | undefined"
          :placeholder="t('workflowEditor.validation.maxLength')"
          @update:model-value="update('max_length', $event)"
        />
        <a-input
          size="mini"
          :model-value="rules.pattern as string | undefined"
          :placeholder="t('workflowEditor.validation.pattern')"
          @update:model-value="update('pattern', $event)"
        />
        <a-input-tag
          class="col-span-2"
          size="mini"
          allow-create
          :model-value="(rules.enum as string[] | undefined) || []"
          :placeholder="t('workflowEditor.validation.enumPlaceholder')"
          @update:model-value="update('enum', $event)"
        />
        <a-select
          class="col-span-2"
          size="mini"
          allow-clear
          :model-value="rules.format as string | undefined"
          :placeholder="t('workflowEditor.validation.format')"
          :options="formatOptions"
          @update:model-value="update('format', $event)"
        />
      </template>
      <template v-else-if="isNumber">
        <a-input-number
          size="mini"
          :model-value="rules.min as number | undefined"
          :placeholder="t('workflowEditor.validation.min')"
          @update:model-value="update('min', $event)"
        />
        <a-input-number
          size="mini"
          :model-value="rules.max as number | undefined"
          :placeholder="t('workflowEditor.validation.max')"
          @update:model-value="update('max', $event)"
        />
        <a-input-tag
          class="col-span-2"
          size="mini"
          allow-create
          :model-value="(rules.enum as string[] | undefined) || []"
          :placeholder="t('workflowEditor.validation.enumPlaceholder')"
          @update:model-value="update('enum', $event)"
        />
      </template>
      <span v-else class="col-span-2 text-subtle">
        {{ t('workflowEditor.validation.notApplicable') }}
      </span>
    </div>
  </details>
</template>
