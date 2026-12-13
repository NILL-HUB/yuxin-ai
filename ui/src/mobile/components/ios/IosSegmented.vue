<template>
  <div class="ios-seg" role="tablist">
    <button
      v-for="item in options"
      :key="item.value"
      type="button"
      role="tab"
      class="ios-seg__item"
      :class="{ 'ios-seg__item--active': item.value === modelValue }"
      :aria-selected="item.value === modelValue"
      @click="emit('update:modelValue', item.value)"
    >
      {{ item.label }}
    </button>
  </div>
</template>

<script setup lang="ts">
/** iOS 分段控件：fill 底 + 选中白胶囊。 */
defineProps<{
  modelValue: string
  options: Array<{ value: string; label: string }>
}>()
const emit = defineEmits<{ (e: 'update:modelValue', value: string): void }>()
</script>
