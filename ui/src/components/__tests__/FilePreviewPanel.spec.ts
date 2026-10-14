import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import FilePreviewPanel from '@/components/FilePreviewPanel.vue'

// 2026-10-14：下线外部预览服务（kkFileView）后的自研统一预览。
// 关键约束：**按扩展名分派**——图片/音视频原生渲染、Office/PDF 走开源组件、文本直出、
// 其余明确提示「浏览器渲染不了」并给下载（不静默失败）。

const stubs = {
  VueOfficeDocx: { name: 'VueOfficeDocx', props: ['src'], template: '<div class="stub-docx" />' },
  VueOfficeExcel: { name: 'VueOfficeExcel', props: ['src'], template: '<div class="stub-excel" />' },
  VueOfficePptx: { name: 'VueOfficePptx', props: ['src'], template: '<div class="stub-pptx" />' },
  VueOfficePdf: { name: 'VueOfficePdf', props: ['src'], template: '<div class="stub-pdf" />' },
}

const mountWith = (props: Record<string, unknown>) =>
  mount(FilePreviewPanel, {
    props: { url: 'https://cdn.example.com/f', ...props },
    global: { stubs },
  })

describe('FilePreviewPanel', () => {
  it('renders images and videos with native elements', async () => {
    const image = mountWith({ name: 'cover.png' })
    expect(image.find('img').exists()).toBe(true)

    const video = mountWith({ name: '成片.mp4' })
    expect(video.find('video').attributes('controls')).toBeDefined()
  })

  it('routes office documents to the open-source renderers', async () => {
    expect(mountWith({ extension: 'docx' }).find('.stub-docx').exists()).toBe(true)
    expect(mountWith({ extension: 'xlsx' }).find('.stub-excel').exists()).toBe(true)
    expect(mountWith({ extension: 'pptx' }).find('.stub-pptx').exists()).toBe(true)
    expect(mountWith({ extension: 'pdf' }).find('.stub-pdf').exists()).toBe(true)
  })

  it('renders text files inline (fetch + truncate) instead of downloading', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      text: () => Promise.resolve('hello preview'),
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mountWith({ name: 'notes.md' })
    await flushPromises()

    expect(wrapper.find('[data-test="file-preview-text"]').text()).toContain('hello preview')
    vi.unstubAllGlobals()
  })

  it('tells the user when the browser cannot render the type (with download)', async () => {
    const wrapper = mountWith({ name: 'legacy.doc' })
    const box = wrapper.find('[data-test="file-preview-unsupported"]')
    expect(box.exists()).toBe(true)
    expect(box.text()).toContain('.doc')
    expect(box.find('a').attributes('href')).toBe('https://cdn.example.com/f')
  })

  it('shows a readable hint when no url is available', async () => {
    const wrapper = mount(FilePreviewPanel, { props: { url: '' }, global: { stubs } })
    expect(wrapper.text()).toContain('暂无可访问地址')
  })
})
