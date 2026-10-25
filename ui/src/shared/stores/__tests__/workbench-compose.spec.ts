import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useWorkbenchComposeStore } from '../workbench-compose'

describe('workbench-compose store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('hands the instruction over exactly once and clears it', () => {
    const store = useWorkbenchComposeStore()
    expect(store.pending).toBe('')

    store.setPending('把表格第三行的单价改成 500')

    expect(store.pending).toContain('500')
    expect(store.consume()).toBe('把表格第三行的单价改成 500')
    expect(store.pending).toBe('')
    expect(store.consume()).toBe('')
  })
})
