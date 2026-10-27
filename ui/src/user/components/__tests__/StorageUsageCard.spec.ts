import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import StorageUsageCard from '../StorageUsageCard.vue'
import type { StorageUsage } from '@/shared/models/storage-usage'

const usage: StorageUsage = {
  total_bytes: 10 * 1024 ** 3,
  used_bytes: 3 * 1024 ** 3,
  remaining_bytes: 7 * 1024 ** 3,
  usage_percent: 30,
  cloud: {
    file_center_bytes: 512 * 1024 ** 2,
    file_center_count: 3,
    knowledge_bytes: 512 * 1024 ** 2,
    knowledge_count: 2,
    recycle_bytes: Math.round(1.5 * 1024 ** 3),
    other_bytes: 0,
    unaccounted_bytes: 0,
  },
  local: {
    device_id: '',
    available: false,
    knowledge_bytes: 0,
    knowledge_count: 0,
    other_bytes: 0,
  },
}

const stubs = {
  KnowledgeStorageBreakdownModal: {
    props: ['visible'],
    template: '<div data-test="kb-modal">{{ String(visible) }}</div>',
  },
  RouterLink: {
    props: ['to'],
    template: '<a><slot /></a>',
  },
}

describe('StorageUsageCard', () => {
  it('renders recycle bucket bytes and cleanup hint', () => {
    const wrapper = mount(StorageUsageCard, {
      props: { usage },
      global: { stubs },
    })

    expect(wrapper.text()).toContain('回收站')
    expect(wrapper.text()).toContain('1.5 GB')
    expect(wrapper.text()).toContain('去清理')
  })

  it('opens knowledge breakdown modal from knowledge row', async () => {
    const wrapper = mount(StorageUsageCard, {
      props: { usage },
      global: { stubs },
    })
    expect(wrapper.find('[data-test="kb-modal"]').text()).toBe('false')

    const knowledgeButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('云端知识库'))
    expect(knowledgeButton).toBeTruthy()
    await knowledgeButton!.trigger('click')

    expect(wrapper.find('[data-test="kb-modal"]').text()).toBe('true')
  })
})
