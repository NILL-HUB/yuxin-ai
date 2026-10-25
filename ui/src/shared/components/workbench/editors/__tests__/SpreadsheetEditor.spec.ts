import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import SpreadsheetEditor from '../SpreadsheetEditor.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

const structure = {
  sheets: [
    {
      name: '明细',
      row_count: 2,
      column_count: 2,
      rows: [
        { row: 1, values: ['项目', '金额'] },
        { row: 2, values: ['营收', '100'] },
      ],
    },
  ],
}

describe('SpreadsheetEditor', () => {
  it('renders sheet tabs and cell values', () => {
    const wrapper = mount(SpreadsheetEditor, { props: { structure } })

    expect(wrapper.text()).toContain('明细')
    expect(wrapper.text()).toContain('项目')
    expect(wrapper.text()).toContain('100')
  })

  it('emits set_cell ops for edited cells (real Excel address)', async () => {
    const wrapper = mount(SpreadsheetEditor, { props: { structure } })

    // 第 2 行第 2 列（"营收" 行的 "100"）→ 应生成 B2
    const cells = wrapper.findAll('td.cell')
    await cells[3].trigger('dblclick')
    await flushPromises()

    const input = wrapper.find('input.cell-input')
    expect(input.exists()).toBe(true)
    await input.setValue('500')
    await input.trigger('blur')
    expect(wrapper.text()).toContain('workbench.spreadsheet.dirty')

    await wrapper.find('[data-test="sheet-save"]').trigger('click')

    expect(wrapper.emitted('save')![0][0]).toEqual([
      { op: 'set_cell', sheet: '明细', cell: 'B2', value: '500' },
    ])
  })

  it('emits append_row ops for added rows', async () => {
    const wrapper = mount(SpreadsheetEditor, { props: { structure } })

    const addButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('workbench.spreadsheet.addRow'))
    await addButton!.trigger('click')
    await wrapper.find('[data-test="sheet-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops[0].op).toBe('append_row')
    expect(ops[0].sheet).toBe('明细')
  })
})
