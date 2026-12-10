import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'

import FilePreviewPanel from '@/shared/components/FilePreviewPanel.vue'

// 2026-10-14：下线外部预览服务（kkFileView）后的自研统一预览。
// 2026-10-19：格式适配补齐——Markdown 渲染、CSV 表格、JSON 格式化、Office 三级降级。
// 关键约束：**按扩展名分派**——图片/音视频原生渲染、Office/PDF 走开源组件、文本直出、
// 其余明确提示「浏览器渲染不了」并给下载（不静默失败）。

const stubs = {
  VueOfficeDocx: { name: 'VueOfficeDocx', props: ['src'], template: '<div class="stub-docx" />' },
  VueOfficeExcel: { name: 'VueOfficeExcel', props: ['src'], template: '<div class="stub-excel" />' },
  VueOfficePptx: { name: 'VueOfficePptx', props: ['src'], template: '<div class="stub-pptx" />' },
  VueOfficePdf: {
    name: 'VueOfficePdf',
    props: ['src', 'staticFileUrl'],
    template: '<div class="stub-pdf" />',
  },
}

const mountWith = (props: Record<string, unknown>, extraStubs: Record<string, unknown> = {}) =>
  mount(FilePreviewPanel, {
    props: { url: 'https://cdn.example.com/f', ...props },
    global: { stubs: { ...stubs, ...extraStubs } },
  })

const stubFetch = (body: string) => {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true,
    text: () => Promise.resolve(body),
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

afterEach(() => {
  vi.unstubAllGlobals()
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

  it('points pdf.js CJK assets at the build-time injected /pdfjs/ path (no CDN)', () => {
    // 中文 PDF 的 cmaps/standard_fonts 由 ui/scripts/prepare-preview-assets.mjs 在构建期注入
    // public/pdfjs/；渲染器不得再回退到 unpkg CDN（离线/国内生产会缺字或空白）。
    const wrapper = mountWith({ extension: 'pdf' })
    const pdf = wrapper.findComponent({ name: 'VueOfficePdf' })
    expect(pdf.props('staticFileUrl')).toBe('/pdfjs/')
  })

  it('renders plain text files inline (fetch + truncate) instead of downloading', async () => {
    stubFetch('hello preview')
    const wrapper = mountWith({ name: 'notes.txt' })
    await flushPromises()

    expect(wrapper.find('[data-test="file-preview-text"]').text()).toContain('hello preview')
  })

  it('renders Markdown as formatted HTML instead of raw source', async () => {
    stubFetch('# 标题\n\n- 第一项\n- 第二项\n\n**加粗** 与 `代码`')
    const wrapper = mountWith({ name: 'README.md' })
    await flushPromises()

    const markdown = wrapper.find('[data-test="file-preview-markdown"]')
    expect(markdown.exists()).toBe(true)
    expect(markdown.find('h1').text()).toBe('标题')
    expect(markdown.findAll('li')).toHaveLength(2)
    expect(markdown.find('strong').text()).toBe('加粗')
    // 不再把原始标记直接展示给用户
    expect(wrapper.find('[data-test="file-preview-text"]').exists()).toBe(false)
  })

  it('renders CSV as a table (quotes, commas and header included)', async () => {
    stubFetch('name,size,note\nSteam,2.7GB,"含,逗号"\nWPS,2.8GB,正常\n')
    const wrapper = mountWith({ name: 'apps.csv' })
    await flushPromises()

    const table = wrapper.find('[data-test="file-preview-table"]')
    expect(table.exists()).toBe(true)
    const headers = table.findAll('th').map((cell) => cell.text())
    expect(headers).toEqual(['name', 'size', 'note'])
    const firstRow = table.findAll('tbody tr')[0].findAll('td').map((cell) => cell.text())
    expect(firstRow).toEqual(['Steam', '2.7GB', '含,逗号'])
    expect(table.findAll('tbody tr')).toHaveLength(2)
  })

  it('pretty-prints JSON', async () => {
    stubFetch('{"a":1,"b":[1,2]}')
    const wrapper = mountWith({ name: 'config.json' })
    await flushPromises()

    const text = wrapper.find('[data-test="file-preview-json"]').text()
    expect(text).toContain('"a": 1')
    expect(text.split('\n').length).toBeGreaterThan(1)
  })

  it('falls back to an error panel (with download) when office rendering fails', async () => {
    const FailingDocx = defineComponent({
      name: 'VueOfficeDocx',
      props: ['src'],
      emits: ['rendered', 'error'],
      setup(_props, { emit }) {
        // 模拟渲染器报错；组件应尝试 ArrayBuffer 重试，失败后给下载兜底
        emit('error', new Error('render failed'))
        return () => h('div', { class: 'stub-docx' })
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('network down')))

    const wrapper = mountWith({ extension: 'docx' }, { VueOfficeDocx: FailingDocx })
    await flushPromises()
    await flushPromises()

    const box = wrapper.find('[data-test="file-preview-office-error"]')
    expect(box.exists()).toBe(true)
    // 下载改为按钮：桌面端弹「另存为」、Web 端用可读文件名（不再直链新窗口）
    expect(box.find('button').exists()).toBe(true)
  })

  it('tells the user when the type cannot be rendered (with download)', async () => {
    const wrapper = mountWith({ name: 'legacy.doc' })
    const box = wrapper.find('[data-test="file-preview-unsupported"]')
    expect(box.exists()).toBe(true)
    expect(box.text()).toContain('.doc')
    // 旧版 Office 给出「另存为 docx」指引
    expect(box.text()).toContain('docx')
    // 下载改为按钮：桌面端弹「另存为」、Web 端用可读文件名（不再直链新窗口）
    expect(box.find('button').exists()).toBe(true)
  })

  it('shows a readable hint when no url is available', async () => {
    const wrapper = mount(FilePreviewPanel, { props: { url: '' }, global: { stubs } })
    expect(wrapper.text()).toContain('暂无可访问地址')
  })
})
