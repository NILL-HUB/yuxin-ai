<script setup lang="ts">
/**
 * 工具目录板块（/admin/tool-catalog）：外部 MCP 目录 → 获取提案 → 生命周期淘汰。
 *
 * 设计目标（2026-11-27 重做）：一个页面讲清「工具从哪来、怎么装、怎么退」——
 * - 页头先讲流程，三个页签对应三个阶段，切换只换面板、不换信息结构；
 * - 每个页签统一「指标卡 → 操作/筛选 → 记录」三层，颜色全部走 --aicss-* token；
 * - 目录/提案/淘汰记录各自的子面板组件化，壳只负责页头与页签。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import AdminPageHero from '@/admin/components/AdminPageHero.vue'
import ToolCatalogPanel from '@/admin/components/ToolCatalogPanel.vue'
import ToolLifecyclePanel from '@/admin/components/ToolLifecyclePanel.vue'
import ToolProposalHistoryPanel from '@/admin/components/ToolProposalHistoryPanel.vue'

type TabKey = 'catalog' | 'proposals' | 'lifecycle'

const { t } = useI18n()
const activeTab = ref<TabKey>('catalog')

const tabs = computed<Array<{ key: TabKey; label: string }>>(() => [
  { key: 'catalog', label: t('admin.toolMarket.tabs.catalog') },
  { key: 'proposals', label: t('admin.toolMarket.tabs.proposals') },
  { key: 'lifecycle', label: t('admin.toolMarket.tabs.lifecycle') },
])
</script>

<template>
  <section class="tc-page">
    <AdminPageHero
      :kicker="t('admin.toolMarket.kicker')"
      :title="t('admin.toolMarket.title')"
      :description="t('admin.toolMarket.pageDescription')"
    />

    <nav class="tc-tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        :class="{ 'is-on': activeTab === tab.key }"
        @click="activeTab = tab.key"
      >
        {{ tab.label }}
      </button>
    </nav>

    <ToolCatalogPanel v-if="activeTab === 'catalog'" />
    <ToolProposalHistoryPanel v-else-if="activeTab === 'proposals'" />
    <ToolLifecyclePanel v-else />
  </section>
</template>

<style scoped>
.tc-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  color: var(--aicss-text);
}
.tc-tabs {
  display: inline-flex;
  align-self: flex-start;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
}
.tc-tabs button {
  height: 32px;
  padding: 0 18px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color 0.15s ease,
    background 0.15s ease;
}
.tc-tabs button:hover {
  color: var(--aicss-text);
}
.tc-tabs button.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
}
</style>
