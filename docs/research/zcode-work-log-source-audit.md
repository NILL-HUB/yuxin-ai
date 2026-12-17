# ZCode 工作日志实现源码审计（2026-12-17）

> 调研快照（非权威），用于 2026-12-17 行式工作日志改造的源码级对照；当前实现以
> `docs/prd/modules/03-orchestration-infra.md §15.7` 与代码为准。

## 1. 取证方式与边界

- GitHub `zai-org/ZCode` 在当前环境 DNS 解析失败（`Could not resolve host: github.com`），
  无法克隆最新仓库；本轮改以**本机已安装 ZCode 客户端**的 `resources/app.asar` 为源码来源。
- 用 `@electron/asar` 只读解包了 3 个包含工作日志实现片段的产物到仓库外的临时目录
  `D:/DEMO/_zcode_ref/zcode-app-asar/`（未入库）：
  - `out/host/index.js`（2.5MB）
  - `out/main/chunk-DREVA5LZ.js`（350KB）
  - `out/renderer/assets/styles-7PG7NJkP.js`（7.3MB）
- 打包产物为压缩 JS，无 source map。能确认数据结构与渲染/校验路径，但不宜声称逐行还原了全部模块。

## 2. 源码中确认的实现事实

| 位置 | 观察到的实现 |
|---|---|
| `out/host/index.js`、`out/main/chunk-DREVA5LZ.js` | `turnHeader` 投影携带 `workSegments[]`：`segmentId`、可选 `triggerEntityId`、`startedAt`、可选 `endedAt` / `activeMs`；timeline row 投影按 `kind` 分支，已见 `turnHeader`、`userInput`、`assistantText`、`toolCall`、`subagent`、`reasoning`、`timelineMarker` 等 |
| 同上 | 进度行有 `row_kind` 校验与错误分类（`unknown_row_kind`、`row_turn_not_selected`、`row_id_not_increasing`、`integrity_mismatch` 等），说明行是带稳定 id / 顺序 / turn 归属校验的一等对象 |
| `out/renderer/assets/styles-7PG7NJkP.js` | 渲染层按 `workSegments` 与 `orderedRows` 分组/定位；`triggerEntityId` 把用户输入触发的 work segment 与对应 row 关联；工作日志不是按「最近一条 assistant」或卡片类型临时猜测 |

可复用的核心结构（我们采用的部分）：

```text
Turn
 ├─ workSegments[]：按时间分段（startedAt/endedAt/activeMs，触发来源 triggerEntityId）
 └─ rows[]：有序工作日志行（kind / status / order / placement）
       ├─ reasoning 行（思考，单行折叠，展开看原文）
       ├─ tool 行（单行摘要，按工具类型渲染，展开看详情）
       └─ userInput / assistantText / subagent 等
```

ZCode 使用 turn/row 与稳定 id、顺序校验，避免 UI 从流式事件临时拼卡片时「丢步骤、错位、重复」。

## 3. 与旧实现的差异

| 维度 | ZCode 实现 | 本次改造前的我们 |
|---|---|---|
| 视图模型 | Turn → workSegments → orderedRows（行带 kind/order 校验） | `chat-progress.ts` 按 `event_id` 合并后由 `ChatProgressCards.vue` 拼卡片栈 |
| 工具展示 | 单行摘要 row + 专用 renderer，展开看详情 | `ChatStepCard` / `ChatToolCallCard` / `ChatTerminalCard` 多张卡片堆叠 |
| 思考 | 流式单行折叠，完成变耗时摘要 | `ChatReasoningBlock` 独立抽在时间线外，与工具顺序割裂 |
| 旁白 | 日志本身就是事实，不显示前端模板旁白 | `ChatNarration` + i18n 模板（如「有 N 步没成，我在换办法」「翻了翻之前的记录」） |
| 子代理 | 父时间线保留一行摘要，子明细不物化到父级 | `ChatAgentCard` 多张卡片 + 内嵌步骤卡 |

## 4. 本次采用的映射与不采用项

**采用（2026-12-17 落地）**：
- 后端进度载荷增加 Work Log 行契约字段：`row_id`（与既有 `event_id` 一致，更新原地合并）、`turn_id`（实时=task_id，历史=目标消息 id）、`row_kind`（thought / memory / plan / tool / ask / dispatch / agent / ...）；历史消息读取时由同一 helper 补齐。
- 前端单一投影 `ui/src/shared/views/work-log.ts::buildWorkLogRows`：按位置排序 + `seq`，生成单行日志；连续同名工具合并并聚合失败状态；子代理折叠为 `subagent` 行 + 嵌套子行；空思考行跳过。
- 渲染层 `ChatWorkLog.vue` + `ChatWorkLogRow.vue`：顶部一行状态/用时/步数；下方按时间交错单行条目、点击展开详情；删除旧卡片栈组件与前端模板旁白。

**不采用**：
- 不照搬 ZCode 的开发者工具中性风格（用户明确要求保留小钰口语化人格）；
- 不引入完整的 `workSegments / timelineMarker / 完整 placement 校验器`（当前不需要跨 turn 共享视图）；
- 不物化 child 工具明细到父时间线（保留嵌套子行）。

## 5. 待补的真实源码对照（愿景、未实现）

- 在 GitHub 可达或获取到可读源码后，逐文件核对 `conversation-turn-view-model`、`timeline-resolver`、`ToolCallBlocks` 的实际字段与排序规则；
- 当前本机产物无 source map，只能确认数据结构与关键函数片段，不作逐行语义承诺。
