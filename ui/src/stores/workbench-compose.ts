/**
 * 工作台「让小钰改」跨页通道。
 *
 * 工作台已上提到全局布局（DefaultLayout）：非对话页（如文件中心）点击
 * 「让小钰改」时，本 store 记住待发送指令并跳转对话页，由 HomeView 消费
 * 预填到主输入框——避免在布局层直接操作页面内的输入框。
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'

export const useWorkbenchComposeStore = defineStore('workbench-compose', () => {
  /** 待预填到对话输入框的指令（空串 = 无） */
  const pending = ref('')

  const setPending = (text: string) => {
    pending.value = String(text || '')
  }

  /** 取出并清空（HomeView 预填输入框后调用） */
  const consume = (): string => {
    const value = pending.value
    pending.value = ''
    return value
  }

  return { pending, setPending, consume }
})
