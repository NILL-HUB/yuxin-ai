<template>
  <button
    type="button"
    class="ios-btn"
    :class="[
      `ios-btn--${variant}`,
      { 'ios-btn--block': block, 'ios-btn--sm': size === 'sm' },
    ]"
    :disabled="disabled || loading"
    @click="emit('click', $event)"
  >
    <span v-if="loading" class="ios-btn__spinner" aria-hidden="true" />
    <slot v-else name="icon" />
    <slot />
  </button>
</template>

<script setup lang="ts">
/** iOS 按钮：filled / tinted / gray / plain / destructive；md 50px、sm 胶囊 32px。 */
withDefaults(
  defineProps<{
    variant?: 'filled' | 'tinted' | 'gray' | 'plain' | 'destructive'
    size?: 'md' | 'sm'
    block?: boolean
    disabled?: boolean
    loading?: boolean
  }>(),
  { variant: 'gray', size: 'md', block: false, disabled: false, loading: false },
)
const emit = defineEmits<{ (e: 'click', ev: MouseEvent): void }>()
</script>
