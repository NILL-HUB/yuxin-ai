import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ChatDiskToolCard from '@/shared/components/chat/ChatDiskToolCard.vue'
import type { DiskCardPayload } from '@/shared/views/chat-stream'

// 2026-10-19：磁盘作业卡（清理 / 软件搬家 / 磁盘整理）——工具声明 disk_card → 对话内渲染
// 现状数据 + 操作按钮；按钮把用户选择变成一条对话指令（emit send）发回给小钰。
// 卡片只发指令，破坏性动作仍走既有审批卡（见 ToolConfirmationCard）。

const ButtonStub = {
  name: 'AButton',
  props: ['variant', 'status', 'size', 'disabled', 'loading'],
  emits: ['click'],
  template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
}

const mountCard = (card: DiskCardPayload, payloadExtra: Record<string, unknown> = {}) =>
  mount(ChatDiskToolCard, {
    props: {
      payload: {
        stage: 'tool',
        status: 'success',
        tool_label: '磁盘清理',
        event_id: 'e1',
        disk_card: card,
        ...payloadExtra,
      } as never,
    },
    global: {
      stubs: {
        'a-button': ButtonStub,
        'a-tag': { template: '<span class="tag"><slot /></span>' },
        'icon-delete': true,
        'icon-swap': true,
        'icon-storage': true,
      },
    },
  })

describe('ChatDiskToolCard cleanup', () => {
  const cleanupCard: DiskCardPayload = {
    kind: 'cleanup',
    op: 'scan',
    total_bytes: 8 * 1024 ** 3,
    total_files: 216316,
    free_bytes_before: 177 * 1024 ** 3,
    items: [
      {
        id: 'user_temp',
        label: '用户临时文件',
        risk: 'safe',
        report_only: false,
        size_bytes: 3 * 1024 ** 3,
        files: 57483,
        selected: true,
      },
      {
        id: 'browser_cache',
        label: '浏览器缓存',
        risk: 'safe',
        report_only: false,
        size_bytes: 594 * 1024 ** 2,
        files: 8928,
        selected: true,
      },
      {
        id: 'report_pagefile',
        label: '虚拟内存/休眠文件（只报告）',
        risk: 'report_only',
        report_only: true,
        size_bytes: 16 * 1024 ** 3,
        files: 2,
        selected: false,
      },
    ],
  }

  it('renders reclaimable size, category rows and report-only section', () => {
    const wrapper = mountCard(cleanupCard)

    expect(wrapper.text()).toContain('可释放 8.0 GB')
    expect(wrapper.text()).toContain('用户临时文件')
    expect(wrapper.find('[data-test="disk-card-item-user_temp"]').exists()).toBe(true)
    // 只报告项单独成区，且不参与勾选
    const reportSection = wrapper.find('[data-test="disk-card-report-only"]')
    expect(reportSection.exists()).toBe(true)
    expect(reportSection.text()).toContain('虚拟内存/休眠文件（只报告）')
  })

  it('emits a cleanup instruction with selected categories when clicking the primary button', async () => {
    const wrapper = mountCard(cleanupCard)

    await wrapper.find('[data-test="disk-card-clean"]').trigger('click')

    const events = wrapper.emitted('send')
    expect(events).toBeTruthy()
    const text = String(events![0][0])
    expect(text).toContain('请清理这些分类')
    expect(text).toContain('用户临时文件')
    expect(text).toContain('浏览器缓存')
    // 只报告项不得进入指令
    expect(text).not.toContain('虚拟内存')
  })

  it('unchecking a category removes it from the instruction', async () => {
    const wrapper = mountCard(cleanupCard)

    const checkbox = wrapper.find('[data-test="disk-card-item-browser_cache"] input')
    await checkbox.setValue(false)
    await wrapper.find('[data-test="disk-card-clean"]').trigger('click')

    const text = String(wrapper.emitted('send')![0][0])
    expect(text).toContain('用户临时文件')
    expect(text).not.toContain('浏览器缓存')
  })

  it('shows cleanup result summary after a clean op', () => {
    const wrapper = mountCard({
      kind: 'cleanup',
      op: 'clean',
      items: [],
      result: { deleted_files: 1200, deleted_bytes: 2 * 1024 ** 3, locked_files: 3 },
    })

    expect(wrapper.find('[data-test="disk-card-cleaned"]').text()).toContain('已清理 2.0 GB')
    expect(wrapper.text()).toContain('3 个文件被占用已跳过')
  })
})

describe('ChatDiskToolCard mover', () => {
  const moverCard: DiskCardPayload = {
    kind: 'mover',
    op: 'scan',
    source_drive: 'C:',
    drives: [
      { drive: 'C:', free_bytes: 177 * 1024 ** 3, total_bytes: 930 * 1024 ** 3, is_system_drive: true },
      { drive: 'D:', free_bytes: 342 * 1024 ** 3, total_bytes: 476 * 1024 ** 3, is_system_drive: false },
    ],
    items: [
      {
        name: 'Steam',
        install_dir: 'C:\\Program Files (x86)\\Steam',
        size_bytes: 2.7 * 1024 ** 3,
        link_state: 'none',
        running: 0,
        movable: true,
      },
      {
        name: 'Photoshop',
        install_dir: 'C:\\Program Files\\Adobe\\Photoshop',
        size_bytes: 4.2 * 1024 ** 3,
        link_state: 'junction_ok',
        running: 0,
        movable: false,
        reason: '已是链接，无需重复搬家',
      },
      {
        name: 'WPS Office',
        install_dir: 'C:\\Program Files (x86)\\Kingsoft\\WPS Office',
        size_bytes: 2.8 * 1024 ** 3,
        link_state: 'none',
        running: 5,
        movable: false,
        reason: '程序正在运行，先关闭再搬家',
      },
    ],
    rejected: [{ name: 'Docker Desktop', reason: '被系统服务引用，禁止搬家' }],
  }

  it('renders candidates with state tags and target drives', () => {
    const wrapper = mountCard(moverCard)

    expect(wrapper.find('[data-test="disk-card-mover-scan"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Steam')
    expect(wrapper.text()).toContain('已搬家')
    expect(wrapper.text()).toContain('运行中')
    // 目标盘只列非系统盘
    const drives = wrapper.find('[data-test="disk-card-target-drives"]')
    expect(drives.text()).toContain('D:')
    expect(drives.text()).not.toContain('C:')
    // 被拒程序展示原因
    expect(wrapper.text()).toContain('被系统服务引用，禁止搬家')
  })

  it('emits a move instruction with the app path and target root', async () => {
    const wrapper = mountCard(moverCard)

    // 默认勾选第一个可搬程序
    await wrapper.find('[data-test="disk-card-move"]').trigger('click')

    const text = String(wrapper.emitted('send')![0][0])
    expect(text).toContain('Steam')
    expect(text).toContain('C:\\Program Files (x86)\\Steam')
    expect(text).toContain('D:\\软件搬家目录')
  })

  it('lists move records and emits a rollback instruction', async () => {
    const wrapper = mountCard({
      kind: 'mover',
      op: 'list_moves',
      moves: [
        {
          id: 'mv-1',
          name: '绝区零',
          src: 'C:\\Program Files\\miHoYo Launcher',
          dst: 'D:\\软件搬家目录\\miHoYo Launcher',
          size_bytes: 71 * 1024 ** 3,
          status: 'moved',
          link_state: 'junction_ok',
        },
      ],
    })

    expect(wrapper.text()).toContain('绝区零')
    expect(wrapper.text()).toContain('链接正常')
    await wrapper.find('[data-test="disk-card-mover-rollback"]').trigger('click')

    const text = String(wrapper.emitted('send')![0][0])
    expect(text).toContain('搬回原盘')
    expect(text).toContain('mv-1')
  })
})

describe('ChatDiskToolCard defrag', () => {
  it('renders fragmentation, media type and recommendation', () => {
    const wrapper = mountCard({
      kind: 'defrag',
      op: 'analyze',
      drive: 'C:',
      fragmentation_percent: 12,
      media_type: 'ssd',
      recommendation: '固态盘：建议使用优化（自动重修剪/TRIM），不需要传统碎片整理',
      volume: { total_bytes: 476 * 1024 ** 3, free_bytes: 177 * 1024 ** 3, filesystem: 'NTFS' },
    })

    expect(wrapper.text()).toContain('碎片率 12%')
    expect(wrapper.text()).toContain('固态硬盘')
    expect(wrapper.text()).toContain('自动重修剪')
  })

  it('emits an optimize instruction with drive and mode', async () => {
    const wrapper = mountCard({
      kind: 'defrag',
      op: 'analyze',
      drive: 'D:',
      fragmentation_percent: 18,
      media_type: 'hdd',
      volume: { total_bytes: 476 * 1024 ** 3, free_bytes: 342 * 1024 ** 3 },
    })

    await wrapper.find('[data-test="disk-card-defrag-optimize"]').trigger('click')

    const text = String(wrapper.emitted('send')![0][0])
    expect(text).toContain('请对 D: 执行磁盘优化')
    expect(text).toContain('自动')
  })

  it('disables optimize and shows the admin hint when privileges are missing', () => {
    const wrapper = mountCard({
      kind: 'defrag',
      op: 'analyze',
      drive: 'C:',
      needs_admin: true,
      media_type: 'ssd',
      volume: { total_bytes: 476 * 1024 ** 3, free_bytes: 177 * 1024 ** 3 },
    })

    expect(wrapper.find('[data-test="disk-card-needs-admin"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="disk-card-defrag-optimize"]').attributes('disabled')).toBeDefined()
  })

  it('emits an analyze instruction for a chosen volume', async () => {
    const wrapper = mountCard({
      kind: 'defrag',
      op: 'list_volumes',
      volumes: [
        { drive: 'C:', filesystem: 'NTFS', free_bytes: 177 * 1024 ** 3, total_bytes: 930 * 1024 ** 3, is_system_drive: true },
        { drive: 'D:', filesystem: 'NTFS', free_bytes: 342 * 1024 ** 3, total_bytes: 476 * 1024 ** 3, is_system_drive: false },
      ],
    })

    const buttons = wrapper.findAll('[data-test="disk-card-analyze-D:"]')
    expect(buttons.length).toBe(1)
    await buttons[0].trigger('click')

    const text = String(wrapper.emitted('send')![0][0])
    expect(text).toContain('分析 D: 的磁盘碎片情况')
  })
})
