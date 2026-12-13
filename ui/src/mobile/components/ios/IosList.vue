<template>
  <section class="ios-group">
    <div v-if="header" class="ios-group__header">{{ header }}</div>
    <div class="ios-list">
      <slot />
    </div>
    <div v-if="footer" class="ios-group__footer">{{ footer }}</div>
  </section>
</template>

<script setup lang="ts">
/** iOS 分组列表（Inset Grouped）：白卡 10px 圆角 + 行内 hairline；标题/脚注走 props。 */
withDefaults(defineProps<{ header?: string; footer?: string }>(), { header: '', footer: '' })
</script>
