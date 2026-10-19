import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import SlidesEditor from '../SlidesEditor.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

const structure = {
  slides: [
    {
      index: 0,
      layout: 'Title and Content',
      shapes: [
        { shape_index: 0, role: 'title', name: '标题 1', text: '封面标题' },
        { shape_index: 1, role: 'body', name: '内容 1', text: '要点一\n要点二' },
      ],
    },
    {
      index: 1,
      layout: 'Title and Content',
      shapes: [{ shape_index: 0, role: 'title', name: '标题 2', text: '第二页' }],
    },
  ],
}

const findButton = (wrapper: ReturnType<typeof mount>, keyword: string) =>
  wrapper.findAll('button').find((button) => button.text().includes(keyword))

describe('SlidesEditor', () => {
  it('renders slide list and selects the first slide with its title/bullets', () => {
    const wrapper = mount(SlidesEditor, { props: { structure } })

    expect(wrapper.text()).toContain('封面标题')
    expect(wrapper.text()).toContain('workbench.slides.page')
    const titleInput = wrapper.find('[data-test="slide-title-input"]')
    expect((titleInput.element as HTMLInputElement).value).toBe('封面标题')
    expect(wrapper.findAll('[data-test="slide-bullet-input"]')).toHaveLength(2)
  })

  it('emits set_slide_title when the title changes', async () => {
    const wrapper = mount(SlidesEditor, { props: { structure } })

    await wrapper.find('[data-test="slide-title-input"]').setValue('新标题')
    await wrapper.find('[data-test="slides-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops).toContainEqual({ op: 'set_slide_title', slide: 0, text: '新标题' })
  })

  it('emits delete_slide then add_slide for slide list changes', async () => {
    const wrapper = mount(SlidesEditor, { props: { structure } })

    await findButton(wrapper, 'workbench.slides.deleteSlide')!.trigger('click')
    await findButton(wrapper, 'workbench.slides.addSlide')!.trigger('click')
    await wrapper.find('[data-test="slide-title-input"]').setValue('新增页')
    await wrapper.find('[data-test="slides-save"]').trigger('click')

    const ops = wrapper.emitted('save')![0][0] as Array<Record<string, unknown>>
    expect(ops).toContainEqual({ op: 'delete_slide', slide: 0 })
    expect(ops).toContainEqual({ op: 'add_slide', title: '新增页', bullets: [] })
  })
})
