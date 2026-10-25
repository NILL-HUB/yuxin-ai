import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'

const mocks = vi.hoisted(() => ({ getStorageUsage: vi.fn(), resolveUpgradeUrl: vi.fn() }))
vi.mock('@/shared/services/storage-usage', () => ({
  getStorageUsage: mocks.getStorageUsage,
  resolveUpgradeUrl: mocks.resolveUpgradeUrl,
}))
vi.mock('@arco-design/web-vue', () => ({
  Message: { error: vi.fn() },
  Progress: { template: '<div />' },
}))

const messages = {
  'zh-CN': {
    storageUsage: {
      title: '云端存储',
      usedOfTotal: '已用 {used} / {total}',
      percent: '{percent}%',
      refresh: '刷新',
      loading: '正在加载…',
      loadFailed: '用量加载失败，请稍后重试',
      upgrade: '扩容',
      breakdown: { fileCenter: '云端文件中心', knowledge: '云端知识库', other: '其他云端' },
      unaccounted: '差额 {bytes}',
      localTitle: '本机磁盘',
      localHint: '不占云端容量，仅本设备可见',
      localFileCenter: '本机文件',
      localKnowledge: '本机知识库',
      localUnavailable: '本机文件请在桌面端查看',
      localEmpty: '暂无本机文件',
      nearFull: '空间即将用尽',
      full: '空间已用尽',
      countFiles: '{count} 个文件',
      countDocuments: '{count} 篇文档',
    },
    space: {
      datasets: {
        detail: {
          usage: {
            title: '存储用量',
            refresh: '刷新',
            loadFailed: '用量加载失败，请稍后重试',
            upgrade: '扩容',
          },
        },
      },
    },
  },
  'en-US': {
    storageUsage: {
      title: 'Cloud Storage',
      usedOfTotal: 'Used {used} / {total}',
      percent: '{percent}%',
      refresh: 'Refresh',
      loading: 'Loading…',
      loadFailed: 'Failed to load usage',
      upgrade: 'Upgrade',
      breakdown: { fileCenter: 'Files', knowledge: 'Knowledge', other: 'Other' },
      unaccounted: 'Difference {bytes}',
      localTitle: 'Local Disk',
      localHint: 'Not counted against cloud quota',
      localFileCenter: 'Local Files',
      localKnowledge: 'Local KBs',
      localUnavailable: 'View local files on desktop',
      localEmpty: 'No local files',
      nearFull: 'Almost full',
      full: 'Full',
      countFiles: '{count} files',
      countDocuments: '{count} documents',
    },
    space: {
      datasets: {
        detail: {
          usage: {
            title: 'Storage Usage',
            refresh: 'Refresh',
            loadFailed: 'Failed to load usage',
            upgrade: 'Upgrade',
          },
        },
      },
    },
  },
}
const i18n = createI18n({ legacy: false, locale: 'zh-CN', fallbackLocale: 'en-US', messages })

const stubs = {
  'a-progress': { template: '<div />' },
  'a-button': { template: '<button type="button"><slot /></button>' },
  'a-skeleton-line': { template: '<div />' },
}

import UsagePanel from '@/user/views/space/datasets/detail/components/UsagePanel.vue'

describe('UsagePanel', () => {
  beforeEach(() => {
    mocks.getStorageUsage.mockReset()
    mocks.resolveUpgradeUrl.mockReturnValue('/membership')
  })

  it('挂载后拉取用量并渲染百分比', async () => {
    mocks.getStorageUsage.mockResolvedValue({
      data: { total_bytes: 100, used_bytes: 30, remaining_bytes: 70, usage_percent: 30.0 },
    })
    const wrapper = mount(UsagePanel, {
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(mocks.getStorageUsage).toHaveBeenCalled()
    expect(wrapper.text()).toContain('30.0%')
    expect(wrapper.text()).toContain('已用 30 B / 100 B')
  })

  it('拉取失败渲染错误文案且不崩溃', async () => {
    mocks.getStorageUsage.mockRejectedValue(new Error('boom'))
    const wrapper = mount(UsagePanel, {
      global: { plugins: [i18n], stubs },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('用量加载失败，请稍后重试')
  })
})