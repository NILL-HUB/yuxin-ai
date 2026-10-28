# 用户端回显格式统一（Markdown / 代码 / JSON）实施计划

> 日期：2026-10-27 ・ 状态：已落地（2026-10-28）
> 目标：所有用户可见的模型生成内容、文档内容、结构化数据都按语义正确渲染，禁止「裸 Markdown 字符串」与换行塌陷。

## 审计结论

- 对话正文、记忆摘要、文件预览已走 `useMarkdownRenderer`（markdown-it + highlight.js，`html:false`、链接 http/https 白名单）。
- 45 个用户端回显点中 28 处需改：
  - **P0 安全**：`ConversationSearchView.snippetAround()` 无关键词分支返回未转义原文，经 `v-html` 输出（存储型 XSS）；`AiMessage` 产物链接 `:href` 未校验协议（点击型 XSS）。
  - **P1 格式丢失**：定时任务 `result_summary`（Agent 回答）、审批动态 `summary`、知识库分段/命中/素材、记忆节点正文、应用描述/开场白、通知摘要等仍为 `{{ }}` 纯文本。
  - **P1 换行塌陷**：`HumanMessage`、澄清问题、子代理 `card.text`、进度叙述无 `pre-wrap`。
  - **P1 样式/能力**：`.md-code-*` 样式在 4 处复制，文件预览与技能页代码块无样式、复制按钮点击无反应；任务列表/脚注/数学/Mermaid 未支持；外链无 `target/rel`；图片无懒加载/来源策略。
- 已正确处理：`AiMessage` 正文、`FilePreviewPanel`（Markdown/JSON/CSV/文本）、`MemoryView` 摘要、审批 `tool_input` JSON、终端卡 `<pre>`、移动端复用 `AiMessage`/`HumanMessage`。

## 方案（单一权威）

1. **渲染底座** `useMarkdownRenderer` 增强
   - 模块级单例（按 typographer 变体缓存），避免每条消息 `new MarkdownIt()`。
   - `link_open`：外链 `target="_blank" rel="noopener noreferrer"`。
   - `validateLink`：允许 `http/https/mailto/#/相对路径`，拒绝 `javascript:/data:/vbscript:/file:`。
   - 图片：`loading="lazy"`、`referrerpolicy="no-referrer"`。
   - fence：`json` 自动 pretty print（解析失败原样）；未知语言保留原始语言名；复制值编解码加异常兜底。
   - 不新增 npm 依赖；任务列表/脚注/数学/Mermaid 作为后续可选项（本轮不做）。
2. **统一组件**
   - `MarkdownContent.vue`：`content` + `variant(full/compact)` + `emptyText` + `copyCode`，内部统一 `markdown-body`、代码复制、样式。
   - `PlainTextBlock.vue`：`content` + `lineClamp` + `mono`，统一 `pre-wrap`（用于用户输入、系统错误、日志）。
3. **样式收敛**
   - `.md-code-*` 与 Markdown 表格/图片规则收进全局 `markdown.css`，删除组件内重复；保留现有视觉与主题 token。
   - 移除冗余 `github-markdown-css` 导入（保留全局 `markdown.css`），验证对话/文件预览/技能页样式。
4. **覆盖点**
   - 对话：`HumanMessage`（pre-wrap）、`ChatToolCallCard` 澄清问题、`ChatAgentCard.text`、`ChatNarration`、`AICodeAssistant`（rAF 节流）。
   - 业务页：定时任务运行报告/列表、审批动态 `summary`/`goal.description`、知识库分段/命中/素材/时间轴、记忆节点正文、我的应用/商店描述、开场白、通知、桌面更新说明。
   - 安全：`ConversationSearchView` 统一转义；`AiMessage` 产物 URL 白名单。
5. **验收**
   - 单测：renderer 能力矩阵（表格/代码/JSON/链接/图片/相对链接/危险协议）、XSS 回归、组件渲染、HumanMessage 换行。
   - 真实页面：对话、审批、定时任务、知识库分段、记忆、应用商店各抽一页验证 Markdown 表格/代码块/链接/换行。
   - `vue-tsc`、i18n parity、UI 生产构建通过。

## 分批

- 批次 A：渲染底座 + 统一组件 + 样式收敛 + AiMessage/FilePreviewPanel/MemoryView/技能页 + 安全 URL。
- 批次 B：对话与共享组件（HumanMessage、Chat*）、AICodeAssistant 性能。
- 批次 C：业务页面（审批/定时任务/知识库/记忆节点/应用商店/通知/更新说明）+ 会话搜索 XSS。
- 收尾：全量回归、UI 重建、文档同步、分逻辑提交。

## 落地补充（2026-10-28）

任务列表、脚注、定义列表、数学公式、Mermaid、相对路径、暗色代码高亮已全部补齐；`github-markdown-css` 依赖移除。数学不使用第三方 markdown-it 插件（多版本 katex 在浏览器构建中导致 `\int` 解析错误），改由 `useMarkdownRenderer` 内置规则直接调用顶层 katex。真实浏览器验收发现并修复 CJS interop 造成的全站 Markdown 空白 P0；`MarkdownContent` 渲染异常时降级为纯文本而不是空块。
