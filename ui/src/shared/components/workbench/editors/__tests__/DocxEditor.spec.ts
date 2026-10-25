import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import DocxEditor from '../DocxEditor.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

const structure = {
  paragraphs: [
    { index: 0, style: 'Heading 1', text: '季度报告' },
    { index: 2, style: 'Normal', text: '第一段：营收 100 万' },
  ],
  tables: [
    {
      index: 0,
      row_count: 2,
      column_count: 2,
      rows: [
        ['项目', '金额'],
        ['营收', '100'],
      ],
    },
  ],
}

describe('DocxEditor', () => {
  it('renders paragraphs with styles and table cells', () => {
    const wrapper = mount(DocxEditor, { props: { structure } })

    const paragraphInputs = wrapper.findAll('[data-test="docx-paragraph-input"]')
    expect((paragraphInputs[0].element as HTMLTextAreaElement).value).toBe('季度报告')
    expect(wrapper.text()).toContain('Heading 1')
    expect(wrapper.findAll('[data-test="docx-cell-input"]')).toHaveLength(4)
  })

  it('emits set_paragraph and set_table_cell ops for edits', async () => {
    const wrapper = mount(DocxEditor, { props: { structure } })

    const paragraphInputs = wrapper.findAll('[data-test="docx-paragraph-input"]')
    await paragraphInputs[1].setValue('第一段：营收 120 万')

    const cells = wrapper.findAll('[data-test="docx-cell-input"]')
    await cells[3].setValue('120')

    await wrapper.find('[data-test="docx-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops).toContainEqual({
      op: 'set_paragraph',
      index: 2,
      text: '第一段：营收 120 万',
    })
    expect(ops).toContainEqual({
      op: 'set_table_cell',
      table_index: 0,
      row: 1,
      col: 1,
      text: '120',
    })
  })

  it('emits append_paragraph for newly added paragraphs', async () => {
    const wrapper = mount(DocxEditor, { props: { structure } })

    const addButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('workbench.docx.addParagraph'))
    await addButton!.trigger('click')

    const textareas = wrapper.findAll('textarea')
    await textareas[textareas.length - 1].setValue('结语')

    await wrapper.find('[data-test="docx-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops).toContainEqual({ op: 'append_paragraph', text: '结语' })
  })

  it('emits set_paragraph_format for alignment, bold and color changes', async () => {
    const wrapper = mount(DocxEditor, { props: { structure } })

    const firstBlock = wrapper.findAll('.docx-block')[0]
    const buttons = firstBlock.findAll('button.docx-fmt')
    // 按钮顺序：左 / 中 / 右 / B / I / U
    await buttons[1].trigger('click')
    await buttons[3].trigger('click')
    const colorInput = firstBlock.find('input[type="color"]')
    ;(colorInput.element as HTMLInputElement).value = '#ff0000'
    await colorInput.trigger('change')

    await wrapper.find('[data-test="docx-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops).toContainEqual({
      op: 'set_paragraph_format',
      index: 0,
      alignment: 'center',
      bold: true,
      color: 'FF0000',
    })
  })
})
