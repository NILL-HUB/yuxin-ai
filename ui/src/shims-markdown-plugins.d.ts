/**
 * 本地类型声明：这三个 markdown-it 插件未随包提供 .d.ts。
 * 只声明本项目实际用到的签名，避免为它们引入额外的 @types 依赖。
 */

declare module 'markdown-it-task-lists' {
  import type MarkdownIt from 'markdown-it'

  export interface TaskListOptions {
    /** 复选框是否可点（false 时渲染为 disabled checkbox） */
    enabled?: boolean
    /** 用 <label> 包裹复选框 */
    label?: boolean
    /** label 放在文本之后 */
    labelAfter?: boolean
  }

  const plugin: MarkdownIt.PluginWithOptions<TaskListOptions>
  export default plugin
}

declare module 'markdown-it-footnote' {
  import type MarkdownIt from 'markdown-it'
  const plugin: MarkdownIt.PluginSimple
  export default plugin
}

declare module 'markdown-it-deflist' {
  import type MarkdownIt from 'markdown-it'
  const plugin: MarkdownIt.PluginSimple
  export default plugin
}
