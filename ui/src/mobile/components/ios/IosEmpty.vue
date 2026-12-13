<template>
  <div class="ios-empty">
    <slot name="icon" />
    <p v-if="title" class="ios-empty__title">{{ title }}</p>
    <p v-if="hint" class="ios-empty__hint">{{ hint }}</p>
    <slot />
  </div>
</template>

<script setup lang="ts">
/** iOS 空状态：图标 + 标题 + 说明 + 动作插槽。 */
withDefaults(defineProps<{ title?: string; hint?: string }>(), { title: '', hint: '' })
</script>
