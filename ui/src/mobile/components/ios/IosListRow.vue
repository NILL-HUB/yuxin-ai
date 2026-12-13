<template>
  <component
    :is="clickable ? 'button' : 'div'"
    :type="clickable ? 'button' : undefined"
    class="ios-row"
    :class="{ 'ios-row--clickable': clickable }"
    @click="clickable ? emit('click', $event) : undefined"
  >
    <slot name="icon" />
    <span class="ios-row__main">
      <span class="ios-row__label" :class="{ 'ios-row__label--destructive': destructive }">
        {{ label }}
      </span>
      <span v-if="description" class="ios-row__desc">{{ description }}</span>
    </span>
    <span v-if="value" class="ios-row__value">{{ value }}</span>
    <slot name="right" />
    <icon-right v-if="chevron" class="ios-row__chev" />
  </component>
</template>

<script setup lang="ts">
/** iOS 列表行：52px、17px 标题、右侧值/chevron；点击态 fill 背景。 */
withDefaults(
  defineProps<{
    label?: string
    description?: string
    value?: string
    chevron?: boolean
    clickable?: boolean
    destructive?: boolean
  }>(),
  {
    label: '',
    description: '',
    value: '',
    chevron: false,
    clickable: false,
    destructive: false,
  },
)
const emit = defineEmits<{ (e: 'click', ev: MouseEvent): void }>()
</script>
