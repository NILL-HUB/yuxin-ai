<script setup lang="ts">
/**
 * 管理端「左侧分区导航 + 搜索 + 顶部固定操作区」设置壳。
 *
 * 为什么抽组件（2026-11-26）：全局控制配置与公共 AI 配置都存在「几十个配置项
 * 一页堆叠、找一个要滑很久」的问题；两页各写一套导航/搜索会造成样式与交互
 * 分叉。这里收敛为单一壳：左导航（组 + 计数 + 当前高亮，sticky）、顶部搜索
 * （跨组匹配由调用方决定）、右侧 sticky 标题/操作区（保存等按钮常驻可见）。
 */
export type GroupedShellGroup = {
  key: string
  label: string
  count: number
}

export type GroupedShellResult = {
  key: string
  label: string
}

const props = withDefaults(
  defineProps<{
    groups: GroupedShellGroup[]
    activeKey: string
    searchQuery: string
    searching?: boolean
    /** 搜索态左侧列出的命中项 */
    results?: GroupedShellResult[]
    searchPlaceholder?: string
    searchingText?: string
    noResultsText?: string
    /** 左侧导航与顶栏的 sticky 偏移（默认 12px） */
    stickyTop?: string
  }>(),
  {
    searching: false,
    results: () => [],
    searchPlaceholder: '',
    searchingText: '',
    noResultsText: '',
    stickyTop: '12px',
  },
)

const emit = defineEmits<{
  (e: 'select', key: string): void
  (e: 'update:searchQuery', value: string): void
}>()


const onSearchInput = (event: Event) => {
  emit('update:searchQuery', (event.target as HTMLInputElement).value)
}
</script>

<template>
  <section class="ags">
    <aside class="ags-nav" :style="{ top: stickyTop }">
      <label class="ags-search">
        <icon-search />
        <input
          :value="searchQuery"
          type="search"
          :placeholder="searchPlaceholder"
          @input="onSearchInput"
        />
      </label>
      <nav class="ags-nav-list">
        <template v-if="!searching">
          <button
            v-for="group in groups"
            :key="group.key"
            type="button"
            class="ags-nav-item"
            :class="{ 'is-active': activeKey === group.key }"
            @click="emit('select', group.key)"
          >
            <span>{{ group.label }}</span>
            <span class="ags-nav-count">{{ group.count }}</span>
          </button>
        </template>
        <template v-else>
          <p class="ags-nav-caption">{{ searchingText }}</p>
          <button
            v-for="result in results"
            :key="result.key"
            type="button"
            class="ags-nav-item ags-nav-item--result"
            @click="emit('select', result.key)"
          >
            <span>{{ result.label }}</span>
          </button>
        </template>
      </nav>
    </aside>

    <div class="ags-main">
      <header class="ags-toolbar" :style="{ top: stickyTop }">
        <div class="ags-toolbar-title">
          <slot name="title" />
        </div>
        <div class="ags-toolbar-actions">
          <slot name="actions" />
        </div>
      </header>
      <p v-if="searching && !results.length" class="ags-empty">{{ noResultsText }}</p>
      <slot />
    </div>
  </section>
</template>

<style scoped>
.ags {
  display: grid;
  grid-template-columns: 196px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}

.ags-nav {
  position: sticky;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--aicss-border);
  border-radius: 14px;
  background: var(--aicss-surface);
}

.ags-search {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid var(--aicss-border);
  border-radius: 9px;
  background: var(--aicss-surface-2, var(--aicss-surface));
  color: var(--aicss-muted);
}

.ags-search input {
  width: 100%;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--aicss-text);
  font-size: 12px;
}

.ags-nav-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ags-nav-caption {
  margin: 2px 0 6px;
  color: var(--aicss-muted);
  font-size: 11px;
}

.ags-nav-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--aicss-text);
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.ags-nav-item:hover {
  background: color-mix(in srgb, var(--aicss-accent) 8%, transparent);
}

.ags-nav-item.is-active {
  background: color-mix(in srgb, var(--aicss-accent) 14%, transparent);
  color: var(--aicss-accent);
  font-weight: 600;
}

.ags-nav-count {
  color: var(--aicss-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.ags-nav-item.is-active .ags-nav-count {
  color: var(--aicss-accent);
}

.ags-nav-item--result {
  color: var(--aicss-muted);
}

.ags-main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.ags-toolbar {
  position: sticky;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border: 1px solid var(--aicss-border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--aicss-surface) 92%, transparent);
  backdrop-filter: blur(6px);
}

.ags-toolbar-title {
  min-width: 0;
}

.ags-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.ags-empty {
  margin: 0;
  padding: 24px;
  border: 1px dashed var(--aicss-border);
  border-radius: 12px;
  color: var(--aicss-muted);
  font-size: 13px;
  text-align: center;
}

@media (max-width: 900px) {
  .ags {
    grid-template-columns: 1fr;
  }

  .ags-nav {
    position: static;
  }
}
</style>
