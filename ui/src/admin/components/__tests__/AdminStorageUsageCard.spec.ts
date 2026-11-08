import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import AdminStorageUsageCard from '../AdminStorageUsageCard.vue'
import type { AdminStorageUsageSummary } from '@/admin/models/admin-storage'

const summary: AdminStorageUsageSummary = {
  total_bytes: 2048,
  total_files: 3,
  account_count: 2,
  cloud: {
    file_center_bytes: 1024,
    file_center_count: 1,
    knowledge_bytes: 512,
    knowledge_count: 1,
    other_bytes: 256,
    other_count: 1,
    total_bytes: 1792,
    total_files: 3,
  },
  recycle: {
    bytes: 512,
    count: 2,
  },
  local: {
    desktop_bytes: 256,
    desktop_count: 1,
    server_local_bytes: 0,
    server_local_count: 0,
  },
  by_backend: {
    cos: { count: 2, size: 1536 },
    desktop_local: { count: 1, size: 256 },
  },
  top_accounts: [
    { account_id: 'a1', name: 'NILL', files: 2, bytes: 1536 },
    { account_id: 'a2', name: '', files: 1, bytes: 512 },
  ],
}

describe('AdminStorageUsageCard', () => {
  it('renders platform storage summary and backend distribution', () => {
    const wrapper = mount(AdminStorageUsageCard, {
      props: { summary },
    })
    const text = wrapper.text()

    expect(text).toContain('平台存储占用')
    expect(text).toContain('云端文件中心')
    expect(text).toContain('云端知识库')
    // 管理端是 Web：不展示本机磁盘相关分项
    expect(text).not.toContain('用户本机')
    expect(text).not.toContain('服务器本地')
    expect(text).toContain('腾讯云 COS')
    expect(text).toContain('用户设备本机')
    expect(text).toContain('回收站留存')
    expect(text).toContain('彻底删除可释放')
    expect(text).toContain('NILL')
    expect(text).toContain('未知账号')
    expect(text).toContain('2.0 KB')
  })

  it('renders failure state', () => {
    const wrapper = mount(AdminStorageUsageCard, {
      props: { failed: true },
    })
    expect(wrapper.text()).toContain('加载容量统计失败')
  })
})
