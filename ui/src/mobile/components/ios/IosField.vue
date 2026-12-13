<template>
  <label class="ios-field">
    <span v-if="label" class="ios-field__label">{{ label }}</span>
    <input
      class="ios-input"
      :type="type"
      :value="modelValue"
      :placeholder="placeholder"
      :maxlength="maxlength"
      :inputmode="inputmode"
      @input="emit('update:modelValue', ($event.target as HTMLInputElement).value)"
    />
  </label>
</template>

<script setup lang="ts">
/** iOS 输入框：fill/卡片底 + 10px 圆角，聚焦时强调色描边。 */
withDefaults(
  defineProps<{
    label?: string
    modelValue?: string
    placeholder?: string
    type?: string
    maxlength?: number
    inputmode?: 'text' | 'numeric' | 'decimal' | 'tel' | 'email' | 'url' | 'search'
  }>(),
  { label: '', modelValue: '', placeholder: '', type: 'text', maxlength: undefined, inputmode: 'text' },
)
const emit = defineEmits<{ (e: 'update:modelValue', value: string): void }>()
</script>
