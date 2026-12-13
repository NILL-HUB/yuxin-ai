<template>
  <div class="ios-card" :class="{ 'ios-card--pad': pad }">
    <slot />
  </div>
</template>

<script setup lang="ts">
/** iOS 卡片（非列表内容）：surface + 10px 圆角；pad 时内边距 16。 */
withDefaults(defineProps<{ pad?: boolean }>(), { pad: false })
</script>
