import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import PdfEditor from '../PdfEditor.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

const structure = {
  page_count: 2,
  pages: [
    { index: 0, width: 595, height: 842, rotation: 0, text_preview: 'Page 1' },
    { index: 1, width: 595, height: 842, rotation: 0, text_preview: 'Page 2' },
  ],
}

const baseProps = { structure, url: 'https://example.com/a.pdf' }

describe('PdfEditor', () => {
  it('renders the page list and a page-anchored preview', () => {
    const wrapper = mount(PdfEditor, { props: baseProps })

    expect(wrapper.findAll('.pdf-page-item')).toHaveLength(2)
    expect(wrapper.find('iframe').attributes('src')).toContain('#page=1')
  })

  it('emits delete_page and rotate_page ops', async () => {
    const wrapper = mount(PdfEditor, { props: baseProps })

    const deleteButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('workbench.pdf.deletePage'))
    await deleteButton!.trigger('click')

    const rotateButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('workbench.pdf.rotateRight'))
    await rotateButton!.trigger('click')

    await wrapper.find('[data-test="pdf-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops).toContainEqual({ op: 'delete_page', page: 0 })
    expect(ops).toContainEqual({ op: 'rotate_page', page: 0, degrees: 90 })
  })

  it('emits add_text with position and size', async () => {
    const wrapper = mount(PdfEditor, { props: baseProps })

    await wrapper.find('[data-test="pdf-text-input"]').setValue('机密')
    await wrapper.find('[data-test="pdf-position"]').setValue('header')
    await wrapper.find('[data-test="pdf-add-text"]').trigger('click')
    await wrapper.find('[data-test="pdf-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops).toContainEqual({
      op: 'add_text',
      page: 0,
      text: '机密',
      position: 'header',
      size: 14,
    })
  })
})
