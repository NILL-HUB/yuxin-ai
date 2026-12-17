# UI 文本流 / 文本画 MVP 实测报告（2026-12-16）

> 性质：调研快照（非权威，仅代表 2026-12-16 的实测数据）。
> 目的：在真实 Windows 桌面上实测「结构化文本流（元素表+坐标）」与「ASCII 文本画布局图」的采集延迟、表示体积、token 成本、增量 patch、以及模型 grounding 准确率，作为电脑控制改造（唤醒式监听 + 文本增量流 + 视觉兜底）的决策依据。
> 脚本：`api/scripts/ui_stream_mvp.py`（采集/grounding/报告）；单测：`api/test/scripts/test_ui_stream_mvp.py`。
> 原始数据：`api/tmp/ui_stream_mvp/captures.json`、`api/tmp/ui_stream_mvp/grounding.json`（本地临时目录，未入库）。

## 1. 实测环境与方法

| 项 | 值 |
|---|---|
| 日期/时间 | 2026-12-16 18:22:23 ~ 18:22:32（采集）；grounding 紧随其后 |
| 机器/屏幕 | Windows 11 25H2 x64，2560×1440，单屏 |
| 采集方式 | `uiautomation` 2.0.29（UIA ControlView，递归 `GetChildren`，上限 2500–3000 节点；每窗口重复 3 次取中位） |
| 表示生成 | 确定性序列化器：文本流 = 可见元素逐行 `[id] Role "name" @x,y,wxh`；文本画 = 100 列 ASCII 网格（行数按窗口宽高比/2 推算；交互元素标 `#id` + 名称，可见文本/输入值填空闲格） |
| Token 口径 | `tiktoken` 的 `o200k_base` 与 `cl100k_base`（作为量级代理，非目标模型真实分词） |
| 过滤规则 | 剔除 offscreen、零尺寸、窗口外节点（关键：真实 Notepad 初测有 309 条/7293 token，多为隐藏标签页；过滤后 66 条/1384 token，降 81%） |
| 测试窗口 | Notepad（仅采集，不送模型）、Calculator、Explorer、Edge（本地测试页，`--guest` 干净配置）、ZCode（Electron，仅采集） |
| Grounding 模型 | 平台模型池 tier1 → `commandcode / deepseek/deepseek-v4.1-flash`（`RuntimeFallbackLanguageModelProxy`，reasoning 模型） |
| 任务集 | 3 个窗口（Calculator/Explorer/Edge）× 8 个「点击按钮/菜单项/链接…「名称」」任务 = 24 任务；每任务 3 种表示（stream / canvas / stream+canvas）共 72 次调用 + 1 次预热 |
| 任务限制 | 任务指令直接给出目标名称（label-directed grounding），衡量的是**表示的定位保真度**，不覆盖语义规划（如「把表发给张三」→ 选哪个按钮） |

## 2. 采集与表示体积（每窗口）

| 窗口 | 节点数 | 采集耗时中位 (3 次) ms | 可见流元素 | 流 chars | 流 tokens(o200k) | stream serialize ms* | 画布 tokens | 画布 chars | 画布渲染 ms | 画布候选→画出 | 标签截断 | 遗漏/碰撞 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| notepad | 321 | 1051.6（863.0/1051.6/1118.3） | 66 | 3165 | 1384 | 9.5 | 281 | 3812 | 31.3 | 33→32 | 31 | 1 |
| calculator | 89 | 113.7（154.9/109.2/113.7） | 81 | 3365 | 1431 | 1.0 | 375 | 4841 | 2.2 | 33→33 | 8 | 0 |
| explorer | 243 | 615.5（670.5/561.9/615.5） | 179 | 9100 | 3876 | 2.6 | 503 | 2666 | 5.2 | 115→99 | 51 | 16 |
| edge | 283 | 223.7（222.7/261.8/223.7） | 75 | 3347 | 1513 | 1.1 | 365 | 4768 | 2.8 | 34→29 | 26 | 5 |
| zcode | 62 | 56.7（69.1/53.5/56.7） | 20 | 939 | 421 | 0.3 | 149 | 2816 | 1.8 | 10→10 | 7 | 0 |

\* 序列化耗时为基于已采集节点离线复测（30 次均值）；画布渲染为采集时实测。单次「观察」总耗时 ≈ 采集 + 序列化/渲染：Notepad ~1064ms、Calculator ~117ms、Explorer ~622ms、Edge ~228ms、ZCode ~58ms。

**观察：**
- **UIA 全树采集是当前最大延迟项**（89–321 节点 → 57–1052ms）；节点越多越慢，且 321 节点里大部分是离屏隐藏节点（过滤后才 66 个可见元素）。实时流必须改成「事件驱动 + 可见窗口裁剪/缓存」，不能每步全量抓树。
- 文本流按窗口 1.3k–3.9k token；文本画 0.15k–0.5k token（输入 token 比文本流少 74%–89%），原因是 ASCII 网格的 token 密度高，而流里中文名称 token 更贵。
- ZCode（Electron）只暴露 62 个 UIA 节点（20 个可见元素），无法覆盖应用内容 → 非标框架必须靠 Chromium 无障碍/DOM 或视觉兜底。

## 3. 文本画覆盖质量（ASCII 网格 100 列）

| 窗口 | 画布尺寸 | 候选可交互 | 已画出 | 截断标签 | 遗漏/碰撞 | 任务目标可见（×/8） | 任务目标被截断（×/8） |
|---|---|---|---|---|---|---|---|
| notepad | 100×38 | 33 | 32 | 31 | 1 | 8/8 | 8/8 |
| calculator | 100×48 | 33 | 33 | 8 | 0 | 8/8 | 2/8 |
| explorer | 100×28 | 115 | 99 | 51 | 16 | 6/8 | 6/8 |
| edge | 100×48 | 34 | 29 | 26 | 5 | 8/8 | 8/8 |
| zcode | 100×28 | 10 | 10 | 7 | 0 | —（不参与） | — |

**观察：** 100 列画布对窗口侧边栏/工具栏这种小按钮（40–90px 宽）根本配不上字——绝大多数标签被截断成 `#id` 光杆编号；密集列表（Explorer 115 个交互元素）还会碰撞，8 个任务目标里 2 个完全没画上。画布只能当「粗布局地图」，不能当精确文本表示。

## 4. 增量 patch（Calculator：后台 Invoke 数字 7）

| 指标 | 全量（点击前） | 增量 patch | 比例 |
|---|---|---|---|
| 文本流 chars | 3365 | 133 | 4.0% |
| 文本流 tokens(o200k) | 1431 | 62 | 4.3% |
| 文本画 chars | 4841 | 125 | 2.6% |
| 文本画 tokens(o200k) | 375 | 20 | 5.3% |

- 流 patch：+0 ~3 -0（`Display is 7` / Pane `"7"` / Text `"7"` 3 行变化），diff 2.39ms；unchanged 3（其余可见节点无变化）。
- 画布 patch：1 行变化，diff 1.08ms。
- 点击后重新采集：70.99ms（1 次）；节点数前后都是 89。
- **结论**：增量 patch 的 token 只有全量的 4–5%，diff 计算 1–2ms，收益成立；但**全量重新采集的延迟（71–1052ms）没有变**，实时性仍要靠 UIA 事件/增量采集解决。

## 5. 模型 grounding 精度与延迟（含推理 token 实测）

模型：`commandcode / deepseek/deepseek-v4.1-flash`（tier1，reasoning 模型）。预热 3427ms；最小调用（40 input tokens、要求回 JSON）3 次实测 3168/2066/2205ms，output 23–34 tokens 中 reasoning 16–27 → **单次模型调用存在 ~2–3s 固定底噪**，这是任何表示法都绕不开的。

| 表示 | 任务数 | 正确 | 准确率 | 调用/解析错误 | 延迟 mean ms | p50 ms | p95 ms | max ms | 输入 tokens mean | 输出 tokens mean | 输出 tokens 总计 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| stream | 24 | 24 | **100%** | 0 / 0 | 2710.6 | 2558.0 | 3930.5 | 4129.2 | 2412.3 | 35.0 | 840 |
| canvas | 24 | 14 | **58.3%** | 0 / 0 | 17670.8 | 6044.0 | 73237.6 | 90592.1 | 554.7 | 1342.8 | 32226 |
| stream+canvas | 24 | 24 | 100% | 0 / 0 | 2659.6 | 2408.1 | 3918.0 | 4674.0 | 2847.0 | 39.8 | 954 |

**分窗口准确率：**

| 窗口 | stream | canvas | stream+canvas |
|---|---|---|---|
| Calculator | 8/8 (100%) | 8/8 (100%) | 8/8 (100%) |
| Explorer | 8/8 (100%) | **2/8 (25%)** | 8/8 (100%) |
| Edge（测试页+浏览器 UI） | 8/8 (100%) | **4/8 (50%)** | 8/8 (100%) |

**文本画错题分解（24 题）：**

| 子集 | 题数 | 答对 | 准确率 |
|---|---|---|---|
| 目标可见（画布含编号） | 22 | 14 | 63.6% |
| 其中：标签被截断 | 16 | 8 | 50.0% |
| 其中：标签未截断 | 6 | 6 | 100%（全来自 Calculator） |
| 目标不可见（未画出/碰撞） | 2 | 0 | 0% |

**为什么 canvas 的延迟/输出 token 爆炸**：探查显示模型最终只输出 9 字符 `{"id": 6}`，但 `usage_metadata.output_tokens=981`，其中 **`output_token_details.reasoning=974`**——画布可读性差导致推理模型生成大量隐藏推理。24 次 canvas 调用中 14 次输出 ≥100 tokens、最大 7488，累计 32,226 output tokens（stream 只有 840）。这既是延迟灾难（p95 73s）也是成本灾难。

**按模型池计价（输入 0.001、输出 0.004 / 1k tokens，按池内字段）估算每任务：**

| 表示 | input/任务 | output/任务 | 相对成本 | 24 任务总成本（相对） |
|---|---|---|---|---|
| stream | 2412.3 | 35.0 | 1.00× | $0.0431 |
| canvas | 554.7 | 1342.8 | **2.32×** | $0.1422 |
| stream+canvas | 2847.0 | 39.8 | 1.18× | $0.0721 |

**结论**：
1. **文本流是唯一同时满足「100% 定位准、低延迟、低输出成本」的表示**；在 1.3k–3.9k 输入 token 下，仍被模型固定延迟底噪（~2–3s）主导，说明「靠文本流直接单步驱动实时操作」还不够快，必须配快慢模型/批处理/本地执行。
2. **文本画单独使用不合格**：在 Calculator 这种稀疏界面 100%，但在 Explorer/Edge 这类密集界面只有 25%–50%；而且标签截断是主因（截断 50% vs 未截断 100%），不可见目标直接 0。canvas 还会触发 reasoning 模型的长推理（输出 38× 于 stream、延迟最高 90s），成本反而是 stream 的 2.3 倍。→ 画布只能做辅助/人类审计，不能作为主表示。
3. **stream+canvas 不比 stream 多拿准确率**（都是 100%），只多 18% 输入 token → 没有收益；除非任务需要空间布局问答（本测试未覆盖）。
4. **文本画想变可用必须提高分辨率/给未截断标签或配元素表**；但那会推高 token 与渲染成本，等于回到「元素表为主」。
5. **单任务文本流成本 ~$0.0026（模型池口径）**，显著低于 canvas ~$0.0059；但「持续监听/视频流」不在本测试内，无法直接对比（已由前序评估推演）。
6. 本测试指令是「按名称找控件」，对文本流最有利；真实语义任务（改名/概括/跨控件推理）会降低所有表示的准确率。下一步应加入 paraphrase/多步任务和截图 SoM 基线。

## 6. 对电脑控制方案的直接含义

| 发现 | 对方案的修正 |
|---|---|
| UIA 全量树 57–1052ms | 不能每步全量 capture；必须 UIA 事件 + 可见窗口裁剪 + 本地缓存/增量 diff；否则「实时文字流」并不实时 |
| 离屏节点占大头（Notepad 过滤前后 309→66 行） | 采集/序列化都要**按可见窗口与可见性裁剪**（省 token + 防隐私泄露） |
| 元素表（stream）100% 定位 | 「带坐标的元素表增量流」做主线是对的；对动作使用稳定 element_id@version、执行前校验 |
| 文本画 58%、密集界面 25–50%，且推理膨胀 | 文本画只作为**空间布局辅助/调试视图**，不要作为主表示；更不要指望它替代元素表 |
| Electron（ZCode）仅 62 节点 | 非标框架走 Chromium 无障碍/DOM（浏览器已有 Playwright 通道）或视觉兜底；UI 文本流覆盖率有应用边界 |
| 模型固定 2–3s / reasoning token 主导 | 「一半速度」的关键不在省输入 token，而在**减少模型回合数**（动作批 + 本地闭环 + 快慢模型），否则每步都被 2–3s 底噪吃掉 |
| 增量 patch 4–5% token、diff 1–2ms | patch 机制值得做；但要与事件驱动的增量采集配套（当前重抓全树抵消了延迟收益） |
| 画布不合格源自标签截断 | 若保留画布：放大/分区域局部画布（ROI）+ 仅画当前视图，或干脆只做元素表 + 按需 ROI 截图 |

### 6.1 附测：qwen3.8-omni-flash 截图转文本流（默认配置单次）

针对「用多模态模型实时读屏幕转文字流」的设想，直接用模型池中 `tongyi / qwen3.8-omni-flash`（能力标签：非实时多模态处理 / 非实时图像理解 / 非实时视频理解 / 非实时音频理解；compatible_api=openai；池内价 0.00104 输入 / 0.00351 输出每 1k）对 Edge 本地测试页窗口截图（1262×1415）做了一次默认调用：

| 项 | 实测值 |
|---|---|
| 纯文本最小调用 | 4670.4 ms；input 62 / output 49（reasoning 39） |
| 截图→文本流调用 | **41728.8 ms**；input 1830 / output 1507（reasoning 1195）；输出 472 字符 / 13 行元素列表 |
| 输出质量 | 大体正确识别出后退/刷新/输入框/按钮/链接及近似坐标，但遗漏部分元素、坐标为估算 |
| 单次成本（池内口径） | 1830×0.00104/1000 + 1507×0.00351/1000 ≈ **0.0072**（约文本流单次 grounding 2.8×） |

结论：**默认配置下无法用于「实时翻译」**（41.7s/帧，且每帧含 1195 reasoning tokens；一次调用成本 ≈ 0.0072）。它最多作为**事件触发、局部 ROI、按缓存复用的非实时兜底**；即使关闭 reasoning/缩小 ROI，仍多一跳模型调用，且丢失视觉细节（图标/图形/颜色），对 UIA 可达的标准应用没有价值。

## 6.2 低成本候选模型对比（继续实测，2026-12-16）

同一批 24 个文本流任务（Calculator / Explorer / Edge 各 8 个）、同一 prompt，仅替换模型：

| 模型（provider） | 准确率 | 延迟 mean / p50 / p95 ms | 输入 tokens mean | 输出 tokens mean | 池内价格 入/出 每 1k | 每任务估算成本 | 结论 |
|---|---|---|---|---|---|---|---|
| `deepseek/deepseek-v4.1-flash`（commandcode，tier1） | 24/24 = 100% | 2710.6 / 2558.0 / 3930.5 | 2412.3 | 35.0（reasoning 主导） | 0.001 / 0.004 | 0.00255 | 准确率基准；2–3s 底噪 |
| `z-ai/glm-5.3-flash`（commandcode，tier2） | 23/24 = 95.8% | 3068.7 / 2911.5 / 4305.9 | 2489.5 | 10.3 | 0.0012 / 0.004 | 0.00303 | 更慢、略贵，不采纳 |
| `THUDM/GLM-4-9B-0414`（SiliconFlow，tier1 轻量） | 19/24 = 79.2% | 946.7 / - / -（max 2875.5） | 1600（Cal/Edge）/ 4173（Explorer） | 7.0 | 0 / 0（池内免费） | ~0 | 最快最便宜；5 个错题需验证/升级兜底 |
| `qwen3.8-omni-flash`（tongyi，默认思考开） | — | 文本最小调用 4670ms；截图→文本流 41728.8ms | 1830（截图） | 1507（reasoning 1195） | 0.00104 / 0.00351 | 0.0072/图 | 非实时，不可作实时翻译器 |

**低成本最优组合（工程建议，待验证）**：免费 `GLM-4-9B` 先做首轮 grounding（0.95s、$0），要求同时输出 `{id, name}`，本地校验 `name` 与目标/文本流一致；不一致或置信不足时升级到 `deepseek-v4.1-flash` 复核。按 19/24 直通、5/24 升级估算：平均延迟 ≈ 0.79×0.95 + 0.21×2.71 ≈ **1.3s**（约当前 2.7s 的 1/2），平均成本 ≈ 0.21×0.00255 ≈ **0.00054/任务（约 1/5 成本）**，准确率有望保持 100%（假设校验能拦截全部 5 个错题，尚未实测）。
注：GLM-4-9B max_input_tokens=8192，Explorer 流（~4173 tokens）+ 指令仍可容纳；更大窗口需依赖可见裁剪/压缩。qwen-omni 关闭 thinking 的变体未测。

### 6.3 组合实测：GLM-4-9B 首轮 + 校验 + deepseek 兜底（2026-12-16 晚）

24 任务实跑（GLM 输出 {id,name}；本地校验 id 存在且 name 与文本流该行一致；不一致升级 deepseek）：

- GLM 首轮答对 19/24（79.2%）；校验放行 20/24；升级 4/24（升级后全部答对）；误放行 1/24（explorer-3：答 id16「下一行」，目标「向下翻页」，id 与 name 自洽未拦截）。
- 最终正确 23/24 = 95.8%。
- 平均总延迟 2022.6 ms（基线 2710.6 ms，约 -25%；升级调用均值 4151.6 ms）。
- 平均成本 0.000306/任务（基线 0.00255，约 1/8）。
- 修正：仅 id↔name 一致不够；若指令能抽出目标名称，再校验 name 与目标短语匹配，可拦住 explorer-3 这类错误（推算 24/24，未实测）。平均延迟约 2.0s 而非预估 1.3s；主要收益是成本约 1/8。
- 精简流（仅保留可交互元素）token：notepad 1384→757（-45%）、calculator 1431→666（-53%）、explorer 3876→2933（-24%）、edge 1513→807（-47%）、zcode 421→255（-39%）。

### 6.4 真机端到端工作流实测（2026-12-16 晚，2 任务 x 2 模式）

真机执行链路：UIA 采集 → 文本流 → 模型选动作 → 真实 UIA 执行 → 重新采集验证。任务：Edge 本地测试页填写姓名/邮箱；Calculator 计算 12+34（点击 One Two Plus Three Four Equals，最后验证 Display is 46）。

| 任务 | 模式 | 结果 | 动作步数 | 循环轮数 | 升级 | 模型调用 | wall ms | 模型耗时 ms | 输入/输出 tokens | 成本 |
|---|---|---|---|---|---|---|---|---|---|---|
| Edge 表单 | deepseek | 成功 | 3（1 次无效点击后 2 次 fill） | 4 | 0 | 3 | 20443.7 | 12108.6 | 4449/306 | 0.005673 |
| Calc 12+34 | deepseek | 成功 | 6 | 7 | 0 | 6 | 32122.1 | 25494.5 | 10098/313 | 0.01135 |
| Edge 表单 | cheap | 成功 | 4（含 1 次选错 Text 标签） | 5 | 1 | 5 | 14981.8 | 10808.9 | 7219/477 | 0.002381 |
| Calc 12+34 | cheap | 成功 | 6 | 7 | 4 | 10 | 29327.1 | 22714.5 | 17245/439 | 0.007699 |

- 合计：deepseek 52.57s / 9 次模型调用 / 成本 0.01702；cheap 44.31s / 15 次调用 / 成本 0.01008（wall -16%，成本 -41%）。
- 每步固定开销：Edge 采集约 0.2s/步、Calculator 约 0.07s/步；动作执行约 0.52s/步（UIA Invoke/SetValue 阻塞）；另有 0.5s 等待。模型耗时仍占 wall 的 60-80%。
- 真机暴露的离线 grounding 测不到的问题：
  1. 同名标签 Text「姓名」与输入 Edit「姓名」并存，GLM 选了 Text 做 set_value（仅比 name 无法区分，执行失败后自己纠正）→ 校验必须带 role。
  2. 模型曾尝试 click 不可执行的 Pane（Chrome Legacy Window）→ COMError；click 目标需限定 clickable roles、set_value 限定 Edit/Document。
  3. GLM 在 Calc 首步一次输出 4 个 JSON、对 Button 用 set_value、错 id 158/64 等，导致 4/10 次调用升级；提示词与校验按 role 收紧后可降低升级率。
  4. 真实工作流下 cheap 成本只省约 41%（离线估算的 8 成降至 4 成），因升级率 33% 且每步上下文重复发送。

原始数据：`api/tmp/ui_stream_mvp/real_workflow_results.json`

### 6.5 批动作/一次计划生成实测（2026-12-17 凌晨）

真机任务下，模型一次输出完整 JSON 动作数组，本地连续执行 + role 校验 + 末态验证（不再逐动作调用模型）：

| 任务 | 模型 | 结果 | 计划调用耗时 | 动作有效/计划 | 执行总耗时 | wall | 输入/输出 tokens | 成本 |
|---|---|---|---|---|---|---|---|---|
| Edge 表单 | deepseek | 失败（调用约 65.7s 后空响应，超时） | 65665.3 ms | 0/0 | 0 | 67246.5 ms | 0/0 | 0 |
| Calc 12+34 | deepseek | 成功 | 7429.8 ms | 6/6 | 3123.5 ms | 11387.6 ms | 1629/167 | 0.002297 |
| Edge 表单 | glm | 失败（把任务里的 Name/Email 当作 label，校验拒绝） | 2360.0 ms | 0/2 | 0 | 3443.7 ms | 882/65 | 0 |
| Calc 12+34 | glm | 失败（对 Button 用 set_value；仅 2/5 动作有效且顺序错） | 2890.3 ms | 2/5 | 1039.8 ms | 4688.4 ms | 1703/123 | 0 |

对比逐动作模式：
- Calc 12+34：deepseek 逐动作 32.1s / 6 次模型调用 / 0.01135 → 批计划 11.39s / 1 次调用 / 0.002297（wall -65%，成本 -80%），6 个点击一次执行成功。
- Edge 表单：deepseek 批计划本轮因 provider 超时空响应失败（逐动作模式成功）；GLM 的计划级输出角色/schema 错误多，不能直接承住一次计划。
- 结论：批动作对强模型已验证出数量级收益；弱模型做 plan 需要更严格约束/修复，且 provider 超时需重试/兜底。

原始数据：`api/tmp/ui_stream_mvp/workflow_batch_results.json`

### 6.6 DeepSeek 关闭思考参数与多样任务实测（2026-12-17）

**关闭思考参数探针**（commandcode / deepseek-v4.1-flash，小 prompt）：

| 传参 | reasoning tokens | latency_ms | 说明 |
|---|---|---|---|
| 基线（不传） | 20 | 3638.8 | 默认思考开启 |
| reasoning_effort='off' | 0 | 2941.0 / 3105.5（2 次） | 唯一有效，输出正常 |
| reasoning_effort='low' | 17 | 2471.0 | 仍有 reasoning |
| reasoning_effort='medium' | 20 | 2552.1 | 仍有 reasoning |
| reasoning_effort='none'/'minimal' | — | 345.1 | 400 报错：仅支持 off/low/medium/high/xhigh/max |
| enable_thinking=False | 14 | 3126.3 | 被网关忽略 |
| thinking={'type':'disabled'} | 26 | 2844.6 | 被忽略 |
| enable_reasoning=False | 20 | 2011.6 | 被忽略 |
| chat_template_kwargs.enable_thinking=False | 24 | 3273.0 | 被忽略 |

**离线 grounding（24 任务文本流）**：deepseek_off 24/24 = 100%，latency mean 2673.1ms（p50 2381.7 / p95 3967.4），reasoning tokens 0；对比默认思考 2710.6ms/100%，准确率不变、延迟几乎不变（prefill/网络底噪主导），输出 token 35→7。

**真机逐动作（deepseek_off，不用 GLM）**：4/4 任务成功

| 任务 | 结果 | 步数/模型调用 | wall_ms | 模型耗时 ms | 输入/输出 tokens | 成本 |
|---|---|---|---|---|---|---|
| Edge 2 字段 | 成功（含 1 次误点 Pane） | 3/3 | 19332.0 | 10308.8 | 4374/80 | 0.004694 |
| Edge 3 字段 | 成功（含 1 次误点 Pane） | 4/4 | 19899.2 | 15011.5 | 6171/106 | 0.006595 |
| Calc 12+34 | 成功 | 6/6 | 29298.8 | 22540.3 | 9948/114 | 0.010404 |
| Calc 9-4 | 成功 | 4/4 | 18175.4 | 13630.5 | 6577/77 | 0.006885 |

对比默认思考 deepseek：Edge 2 字段 20443.7→19332.0ms、成本 0.005673→0.004694；Calc 12+34 32122.1→29298.8ms、成本 0.01135→0.010404（wall -5%~-9%、成本 -8%~-17%，改善有限，API 往返底噪仍在）。

**真机一次计划+批量执行（deepseek_off）**：

| 任务 | 结果 | 计划耗时 ms | 有效动作 | wall_ms | 输入/输出 tokens | 成本 |
|---|---|---|---|---|---|---|
| Edge 2 字段 | 失败：计划去改地址栏 URL | 7721.9 | 1/1 | 9718.3 | 883/49 | 0.001079 |
| Edge 3 字段 | 失败：同上，且输出混入多个 JSON 对象 | 3921.8 | 1/1 | 5572.0 | 890/147 | 0.001478 |
| Calc 12+34 | 成功 | 6025.6 | 6/6 | 9896.1 | 1604/111 | 0.002048 |
| Calc 9-4 | 成功 | 3886.0 | 4/4 | 6757.7 | 1604/76 | 0.001908 |

结论：
1. 关闭思考可用参数只有 `reasoning_effort='off'`（网关支持 off/low/medium/high/xhigh/max）；它把 reasoning tokens 清零，但单次延迟基本不降（输入/网络占主导），省的是少量输出 token 与成本。
2. deepseek_off 的逐动作四任务全成功，相比开思考只快 5%-9%、省 8%-17%；文本流准确率保持 100%（24/24）。
3. 批量一次计划对 Calculator 明确标签任务收益巨大：12+34 从逐动作 29.3s/0.0104 降到 9.9s/0.00205（-66% wall / -80% cost），9-4 从 18.2s/0.00689 降到 6.8s/0.00191（-63% / -72%）。
4. 批量计划在 Edge 表单上失败：deepseek_off 把任务里的英文 Name/Email 映射成错的同角色 Edit（地址栏）或改地址栏 URL；校验（id/name/角色）拦不住“同角色但语义错误的控件”。说明：**语义模糊的任务需要思考模型/强化词义约束，或计划失败后回退逐动作**；批量只适合标签语义明确、顺序确定的动作序列。
5. 原始数据：`api/tmp/ui_stream_mvp/ground_deepseek_off.json`、`api/tmp/ui_stream_mvp/workflow_off_steps_results.json`、`api/tmp/ui_stream_mvp/workflow_batch_results.json`。

### 6.7 本机屏幕缓存 PoC（2026-12-17）

缓存全在宿主机本地进程内存（LocalScreenCache：max_windows=8 / max_layers=2 / TTL=600s；每层含 stream_text、lines+bbox、fingerprint、version、created_at）：

- **冷启动（Calculator）**：456.8 ms（capture 111.1 + serialize 344.7 ms，首次含 tiktoken 初始化；之后 UIA 重观测约 78.3 ms，30 次更新均值约 79 ms）；层大小 16,983 B（81 元素）。
- **冷启动（Edge 新窗口）**：201.7 ms（capture 200.3 + serialize 0.9 ms），8,622 B（32 元素）。标准应用“准备中/看电脑”阶段 <0.5s，不需要整页云 VLM（早前实测 41.7s/图）。
- **缓存命中请求（Calc 12+34，deepseek_off 一次计划）**：fresh check 97.5 ms → plan 10,522.3 ms → 执行 6 次点击 3,122.7 ms → verify 86.9 ms；请求总耗时 13,829.5 ms，成功，输入/输出 1604/111，reasoning 0，成本 0.002048。单次 provider 规划延迟波动大（同任务历史曾 6.0s）。
- **技能重放**：Clear 后 fingerprint 与初始层一致，0 次模型调用直接执行缓存计划：3,188.7 ms（exec 3,105.9 + verify 82.7），成功、成本 0。
- **失配重观测**：状态变为 46 与缓存(0)不符，检测 80.4 ms；重建层 78.3 ms；从新缓存规划 Clear 任务 2,935.0 ms + 执行 518.7 ms + 验证；总 3,560.5 ms 成功、成本 0.001698；STALE 再检测 77.7 ms 命中。
- **内存防护**：30 次真实 UIA 更新（2,369.4 ms）后 calc 仍只保留 2 层、层字节 16,983 B 不变；合成 200 次更新 bounded 当前 64.5 KB vs unbounded 6.43 MB（约 100 倍），释放后 32 KB。缓存为本地小对象，不占云端内存。
- 说明：本轮缓存基于 UIA 结构化文本流，不用云端 VLM；naive 行 diff 因元素 id 重排显示 147 行，按 path 对齐的增量见 §4（3 行/62 token）。

原始数据：`api/tmp/ui_stream_mvp/cache_poc_results.json`

### 6.8 真实桌面与应用实测（2026-12-17）

**Explorer 多跳导航（真实文件系统目录 agent_e2e_probe/docs/sub）**（deepseek_off 一次计划 + 缓存 + 失配重观测）：

| 阶段 | 实测值 |
|---|---|
| 冷启动缓存（根目录窗口） | 688.1 ms（capture 395.3 + serialize 291.1；150 元素、7274 chars、36,226 B） |
| 请求 1：打开 docs 文件夹 | fresh check 308.3 ms → plan 9,728.6 ms → exec 544.1 ms → 成功（title: docs - 文件资源管理器）；请求总 11,694.3 ms；tokens 3281/16；成本 0.003345；stale_after=true |
| 失配重观测 | 重建层 256.4 ms（capture 252.1、140 元素）；path diff +6/-16/~35（57 项变化）；层 33,116 B |
| 请求 2：打开 sub 子文件夹 | fresh check 286.9 ms → plan 4,202.6 ms → exec 536.9 ms → 成功（title: sub - 文件资源管理器）；请求总 6,109.6 ms；tokens 2983/25；成本 0.003083 |
| 合计 | 2 次规划调用 / 模型 13,931.2 ms / exec 1,081.0 ms / 成本 0.006428 / total wall 18,748.9 ms，全部成功 |

**真实必应网页搜索（Edge guest，公网 cn.bing.com）**：

| 阶段 | 实测值 |
|---|---|
| 冷启动缓存 | 1,028.1 ms（capture 683.3 + serialize 342.9；124 元素、5587 chars、33,859 B；搜索框 Edit id78「输入搜索词」） |
| 请求：搜索 OpenAI | fresh check 676.8 ms → plan 6,592.7 ms → exec 671.3 ms（set_value "OpenAI" + submit 回车）→ 成功（title: OpenAI - 搜索；地址栏 search?q=OpenAI...）；请求总 9,245.7 ms；tokens 2698/35；成本 0.002838 |

说明：规划调用仍占请求 70%+，缓存校验+执行+校验合计 <1.5s；必应页 UIA 树含浏览器 chrome+网页内容，模型正确选了网页搜索框而非地址栏。Windows 设置 App UIA 树也可读（133 可见元素、366 ms），但包含账号邮箱/姓名，未向模型发送；真实使用需先脱敏。

原始数据：`api/tmp/ui_stream_mvp/desktop_explorer_results.json`、`api/tmp/ui_stream_mvp/desktop_bing_results.json`

### 6.9 流式输出首 token 实测（2026-12-17）

- 用 `deepseek/deepseek-v4.1-flash` + `reasoning_effort="off"` 对 Explorer 一个真实文本流 grounding 任务做 `.stream()`：**首 token 3,963.1 ms，全部完成 4,055.1 ms**（7 个 chunk，输出 `{"id": 176}`）。
- 说明：延迟几乎全在首 token 之前（provider/prefill），流式输出只节省约 90 ms；仅靠流式输出/实时文字流无法消除模型“需求分析”的往返底噪；连续逐事件调用云端模型在时延与成本上也不可行。
原始脚本：`api/tmp/ui_stream_mvp/probe_stream.py`

### 6.10 方案闭环实测：本地实时缓存 + 规划缓存重放（2026-12-17）

| 任务 | 冷启动缓存 | 首次请求（模型规划） | 再次请求（规划缓存，零模型） | 重观测 |
|---|---|---|---|---|
| Calc 12+34 | 456.8 ms / 16,983 B | 13.83 s（plan 10.52 s；历史同任务 6.0 s），成本 0.002048 | 3.19 s（0 调用；exec 3.11 s），成本 0 | — |
| Explorer docs→sub | 688.1–848.0 ms / 33–36 KB | 18.75 s（2 次 plan 13.93 s + exec 1.08 s），成本 0.006428 | 3.51 s（0 调用；exec 1.06 s + reobs 0.258 s），成本 0 | 256.4–258.5 ms；path diff 57 项 |
| 必应搜索 OpenAI | 842.8–1,028.1 ms / 33.9 KB | 9.25 s（plan 6.59 s + exec 0.67 s + check 0.68 s），成本 0.002838 | 1.90 s（0 调用；exec 0.66 s + 等待/验证），成本 0 | — |

- 本地缓存刷新开销：Calculator 79 ms/次（30 次均值）；Explorer 重建 256–400 ms；Bing 683 ms。这些本地操作 0 token、0 云端费用；缓存驻留本机内存，200 次合成更新 bounded 64.5 KB vs 无上限 6.43 MB。
- 规划缓存键是 (app, task) -> actions[{role,name,action,text}]；重放时在新窗口按 role+name 重新解析 id（不依赖旧 id/坐标），Explorer 与 Bing 均在新窗口中重放成功。
- 首次请求仍被 DeepSeek 规划调用主导（6.6–10.5 s，provider 波动）；流式输出 TTFT 3.96 s，换成 streaming 也救不了。
- 尚未实现 UIA 事件订阅；当前本地刷新按需重抓/低频轮询模拟。高频 polling 对 Explorer/Bing 成本 250–700 ms/次，后续需用 Windows UIA 事件/过滤回调替代。

原始数据：`api/tmp/ui_stream_mvp/replay_explorer_results.json`、`api/tmp/ui_stream_mvp/replay_bing_results.json`、`api/tmp/ui_stream_mvp/cache_poc_results.json`

### 6.11 非常规应用抓取探测（2026-12-17）

| 类型/应用 | 抓取方式 | 实测 |
|---|---|---|
| Electron：VS Code（启动时 `--force-renderer-accessibility` + 独立临时 profile） | UIA | 209 nodes / 103 可见元素 / 2094 tokens，capture 540.3 ms；菜单、工具栏、活动栏均可枚举 |
| Electron：ZCode（未开 accessibility） | UIA | 62 nodes / 20 可见元素（早前采集），树明显残缺 |
| UWP：Windows 设置 | UIA | 224 nodes / 133 可见元素，capture 366 ms；含账号邮箱/姓名，需先脱敏 |
| 纯文本 OCR：RapidOCR 本地 31 MB 模型（det 9.5M + rec 21M + cls 0.57M） | 截图 OCR | 1262×1415 截图推理 1.73 s（CPU）；26 个文本块；页面 9 个关键控件文本（姓名/邮箱/备注/提交保存/重置表单/不可用按钮/帮助文档/关于我们/联系客服）召回 9/9；无角色/可交互语义 |
| 云端 VLM：qwen3.8-omni-flash 默认 | 截图→文本流 | 41.7 s / 整图；13 个元素 + 近似坐标；0.0072/次；仅适合低频兜底 |

要点：标准 Win32/UWP/Chromium 页面 UIA 覆盖较好；Electron 是否可抓取决于 accessibility 是否启用（可控启动时加 flag 可显著提升，未知/已运行应用可能残缺）；canvas/游戏/远程桌面等无树应用需 OCR+视觉兜底（OCR 只给文字+bbox，需额外补角色/语义，视觉模型当前太慢）；Java/Qt/Flutter 等尚未实测。

原始数据：`api/tmp/ui_stream_mvp/` 下相关 probe 输出（临时）；本轮只测了抓取，非标应用的完整端到端任务尚未测。

### 6.12 ZCode 与钰见我 Dev 实测（2026-12-17）

| 应用/条件 | UIA 覆盖实测 |
|---|---|
| ZCode（当前 Electron 窗口，不重启） | 两次采集稳定：**251 nodes / 106 可见元素 / 2436 tokens / 205.07 ms**；交互元素 70（70 有名称，67 唯一名 = 95.7%）；Button 59、Text 26、ListItem 10。含用户内容，未发送给外部模型 |
| 钰见我 Dev（现有实例，无 accessibility 开关） | **14 nodes / 3 行 / 88 tokens / 28.5 ms；交互 0** → 不可用 |
| 钰见我 Dev（新实例 `--force-renderer-accessibility` + 临时 profile） | UIA 可用：57 nodes / 31 行 / 759 tokens / capture 约 177 ms；可读到 2 个 Edit（「用户名或邮箱」「密码」）等 |
| 钰见我 Dev 登录页任务（deepseek_off 一次计划，填两字段，不点按钮） | 冷缓存 **748.5 ms** / 9,163 B；plan **11,104.1 ms**；2/2 动作有效；exec **1,040.1 ms**；用户名读回 "agent_demo_user"，密码字段读回 15 个掩码点（与 15 字符输入长度一致，UIA 掩码不能读明文）；请求总 **12,800.9 ms**；tokens 904/61；成本 0.001148 |

结论：ZCode 当前 UIA 树已足够丰富（此前仅 62 节点/20 行，可能 accessibility 在窗口稳定/多次 UIA 请求后打开）；钰见我 Dev 现有 Electron 默认不暴露 UIA（需加 `--force-renderer-accessibility` 或 `app.setAccessibilitySupportEnabled(true)` 才能用结构化抓取），开启后登录页可完整读取并真实填写。ZCode 内容含用户会话，精度评测需在脱敏/测试账号环境中跑。

原始数据：`api/tmp/ui_stream_mvp/yujianwo_dev_e2e_results.json`、`api/tmp/ui_stream_mvp/probe_electron_apps.py`

### 6.13 多媒体内容（视频/音频）流水线实测（2026-12-17）

- 测试视频：`deliverables/静心抄经-佛歌20秒竖屏-小钰自主产出.mp4`（19.6 s / 20,490,164 B / 1080×1920 h264 + AAC 48k stereo）。
- 准备耗时：ffprobe 29.4 ms；ffmpeg 抽音轨（16k mono mp3）66.2 ms；抽帧（每 2 s、缩到 540 宽，共 10 帧）466.5 ms；RapidOCR 10 帧 9,150.9 ms（0.83–1.01 s/帧）；SiliconFlow ASR（TeleAI/TeleSpeechASR，19.58 s 音频）1,770.7 ms（json）/ 1,811.8 ms（verbose_json）。不含模型汇总的整条管线约 11.4 s。
- OCR 画面文字时间线：0/2s 盏清灯静心抄经；4s 笔尖落处字字是修行；6/8s 墨香伴着梵音心自澄明；10/12s 轻声唱诵一声一愿；14s 捧一盏心灯愿众生安；16/18s 愿你我皆得欢喜安宁。
- ASR 结果只有“耶”一个字（segment 1.6–19.52 s）——普通 ASR 对唱诵/歌曲基本失效，印证需要更强的音频理解模型。
- `doubao-seed-audio-1-5-261128` 探测（VolcanoArk）：
  - 模型池配置：`model_type=tts`，能力标签为文生音频/多模态参考/视频参考/视频翻配/音频分轨。
  - `/chat/completions` 只允许 `text`/`image_url`/`video_url`，`input_audio` 与 `audio_url` 均 400。
  - 纯文本请求与 `video_url`（82KB 小视频）均返回 500 `ModelLoading`（约 60 s）；`/responses` 返回 403 `no access to responses api`；`/audio/transcriptions` 404。
  - 结论：当前 key/模型名/路径下无法调用它的音频理解能力；需确认正确 endpoint、开通状态或模型 ID（池里该项是 TTS/生成型配置）。

原始脚本/文件：`api/tmp/ui_stream_mvp/probe_doubao_audio.py`、`probe_doubao_video.py`、`probe_doubao_variants.py`、`probe_media_asr.py`、`api/tmp/ui_stream_mvp/media_demo/`

### 6.14 doubao 音频模型定位核查（2026-12-17）

- 从官方文档 `https://ark.volcengine.com/llms-full.txt`（本地暂存 `api/tmp/ui_stream_mvp/docs/`）确认：
  - `doubao-seed-audio-1-5-261128` 是**音频生成模型**（模型页 `doubao-seed-audio-1-5.md`，API 为 `POST /contents/generations`，能力：文生音频/多模态参考生音频/音频分轨/视频翻配），**不支持音频理解**；模型池里它是 `model_type=tts` 与此一致。
  - 真正支持音频理解的是 `doubao-seed-evolving`（输入文本/图片/视频/音频，输出文本，音频理解；价格非音频 3 元/M token、音频输入 45 元/M token）和 `doubao-seed-2-2-turbo-261215`；音频输入用 Responses API 的 `input_audio`（`audio_url: data:audio/mpeg;base64,...` 或 file_id），Chat API 用 `input_audio.data + format`。
- 根目录 `火山方舟LLM文档.txt` 中两行是 **IAM 管理员 Access Key / Secret Access Key（AK/SK）**，不是 Ark 的 `Authorization: Bearer` API Key；本次调用使用模型池里的 VolcanoArk API key。
- 实测当前账号 2102923743：`doubao-seed-2-2-turbo-261215` 与 `doubao-seed-evolving` 的 `/responses` 均返回 **404 ModelNotOpen**（账户未在 Ark 控制台开通这两个模型）；`doubao-seed-audio-1-5-261128` 的 `/chat/completions` 不接受音频内容、`/responses` 403、`/audio/transcriptions` 404。之前失败是“模型选错（生成型当理解型用）+ 音频理解模型未开通”，不是模型本身不可用。

### 6.15 社区方案落地实测（2026-12-17）

- **变化门控截屏 + ROI**：PIL ImageGrab 抓 418×675 Calculator 窗口，5 次 68.1/31.6/27.5/32.1/28.3 ms；静态连续帧 diff 为 None；快速 Invoke Seven 后第一帧即检测到变化，diff bbox 382×314（占窗口 42.5%、占 2560×1440 全屏 3.25%）。本地纯 PIL 分钟级可行，无云调用；VLM ROI 实际延迟未测。
- **执行器等待时间**：`uiautomation` 的 `InvokePattern.Invoke()` 默认 waitTime=OPERATION_WAIT_TIME（0.5s）→ 实测 517.4 ms；`Invoke(waitTime=0.02)` 为 23.3/23.6 ms（约 22× 提升）。`ValuePattern.SetValue` 同样带默认 waitTime。此前逐动作 ~520 ms/步很大部分是库默认 sleep，不是 UIA  intrinsics；快速路径应改小 waitTime + 事件等待。
- **容忍易变字段的结构指纹**：Calculator 0→7 状态变化，严格文本 fingerprint 变化=True，结构化（交互元素 role+name+bbox 集合）变化=False，交互元素 36=36，按 role/name 仍能解析目标；可避免因显示值变化触发整页重观测；Explorer 目录切换结构集合会变（应重观测）。
- **行级流式执行（NDJSON）**：deepseek_off 输出 6 行动作流，首行动作 1,975.6 ms、最后一行完成 2,595.9 ms（提前约 0.62s 可执行首动作）；TTFT 受 provider 波动大（另一次首 token 3,963 ms）。可行，长计划收益更大；需逐行安全校验。
- **多租户下硬阻塞/弃掉**：每用户本地 LLM/VLM（Freefall Ollama、DeskDive 本地 GPU 等）；持续全屏视频/音频云流（成本/时延/限流）。社区 Freefall-JEPA 的 7.51 ms ROI 路由/‑87.5% token、DeskDive 49 ms/step 等均来自 README 自述，未独立验证，仅作思路参考。安全护栏（双 Esc/物理接管/覆盖层排除截图/dry-run/循环熔断）未在本轮接入测试，但均为现有审批/覆盖层/执行器之上的低风险扩展，无硬阻塞。

脚本：`api/tmp/ui_stream_mvp/probe_change_gate.py`、`probe_ndjson_stream.py`；数据为本次实测。

## 7. 局限与未测项


- 只在 1 台机器（2560×1440 单屏）测了 5 个窗口；样本小（24 grounding 任务）。
- 只测了单一模型（tier1 `deepseek-v4.1-flash`，reasoning 模型）；更快非 reasoning 模型/本地模型的绝对延迟未测。
- 没有测真实 UIA 事件订阅延迟与覆盖率（当前是轮询式全树抓取）；没有测 UIA 事件在 Electron/Java/自绘应用上的表现。
- 多步真机任务测了 4 个简单任务（Edge 2/3 字段、Calculator 12+34、9-4），涵盖逐动作与一次计划两种模式；未测复杂多应用/长程任务、语义指令（非精确名称）、视觉截图兜底（SoM）基线与 provider 实际账单。
- 隐私与模型外发：Notepad/ZCode 在 grounding 中被跳过（`meta.grounding_skip_windows`）；实际产品发模型前仍需脱敏/按窗口授权。

## 8. 复现

```bash
# 1) 采集（宿主机，会启动 Calculator/Explorer/Edge 测试页，结束后关闭它们）
python api/scripts/ui_stream_mvp.py capture --out api/tmp/ui_stream_mvp/captures.json --runs 3

# 2) 单测
python -m pytest api/test/scripts/test_ui_stream_mvp.py -q --no-cov

# 3) grounding（容器内，需 MSYS_NO_PATHCONV=1 避免 Git Bash 路径转换）
MSYS_NO_PATHCONV=1 docker exec -w /app/api llmops-api sh -c "PYTHONIOENCODING=utf-8 python scripts/ui_stream_mvp.py grounding --input tmp/ui_stream_mvp/captures.json --output tmp/ui_stream_mvp/grounding.json --tier 1 --conditions stream,canvas,stream_canvas"

# 4) 报告（脚本自带的简版；本文件在其基础上补了错题分解与推理 token 分析）
python api/scripts/ui_stream_mvp.py report --captures api/tmp/ui_stream_mvp/captures.json --grounding api/tmp/ui_stream_mvp/grounding.json --out docs/research/2026-12-16-ui-text-stream-mvp.md
```

## 9. 落地补充（2026-12-17）

本轮可行项已按计划落地为生产模块与 worker 动作，现状与实测以架构文档为准：[08-os-automation.md](../prd/modules/08-os-automation.md)「电脑控制：UIA 快速路径」（计划归档见 [2026-12-17-ui-fast-path-implementation.md](../archive/superpowers-plans/2026-12-17-ui-fast-path-implementation.md)）。关键实测与对本文旧结论的修正：

- **实现**：`api/scripts/ui_fast_path.py`（UIA 树→文本流、双指纹、role+name 绑定、`Invoke/SetValue(waitTime=0.02)`、live role/name/bbox 校验、有界 `UiStateCache`、`LoopGuard`、NDJSON 计划解析、`diff_roi`/`RoiGateStore`、遮挡感知窗口截屏）；`computer_control_worker.py` 新增 `ui_observe` / `ui_click` / `ui_set_value` / `ui_execute_plan` / `ui_screenshot_change`（复用 `/control`，混排拒绝，android 不支持，`_will_use_foreground=False`）；`computer_action` schema/描述与 `worker.spec`/`requirements-workers.txt` 同步。
- **真实 `/control` HTTP 冒烟**（2026-12-17）：Calculator `ui_observe` capture 38–120ms（HTTP 66–200ms）、缓存命中 0.1–0.2ms；5 步真实计划（Clear→7→+→8→=）总 210–252ms（HTTP 211–263ms），单步 Invoke 29.8–33.7ms（对比默认 `waitTime=0.5s` 517ms），`post_observe` capture 53–87ms；显示 0→15 时 strict fingerprint 变化、structural 不变；dry-run 0.1–0.5ms 不改界面；第 3 次相同点击 `loop_detected`；未知控件 `element_not_found`；混排 HTTP 400。Edge 真实窗口 `ui_observe` 159 元素 / 8094 字符 / 718.9ms（HTTP 721.8ms），从文本流选可交互 Button 做 `ui_click dry_run` 绑定成功（matched Button id=2、0.3ms），未打印页面内容。
- **对本文 §6.15 变化门控结论的修正**：PIL `ImageGrab(bbox=窗口屏幕矩形)` 是**屏幕抓取**，目标窗口被遮挡时抓到的是遮挡窗口（实测把 ZCode 终端光标误报为目标窗口变化，或漏掉目标窗口变化）。落地版增加遮挡检测（`WindowFromPoint` 3×3 采样）+ 遮挡时 `PrintWindow(PW_RENDERFULLCONTENT)` 兜底，并输出 `capture_method/occluded/reliable/warning`；实测 Windows 11 计算器（UWP）在遮挡/部分后台场景下 PrintWindow 也可能返回滞后帧（UIA 显示已变、像素不变），故标 `reliable=false` 而**不当作可靠变化结论**。可见 GDI 窗口（计算器可见态、Tk 测试窗）`screen_grab` 可靠：30–59ms capture + 0.6–2.2ms diff，静态 `changed=false`，Tk 标签 0→77 命中 bbox `[166,134,213,167]` / `roi_fraction=0.015368`。
- **Frozen exe 验证**：按 `api/scripts/pyinstaller/worker.spec` 本地 `python -m PyInstaller --clean --noconfirm worker.spec` 重建 `yujianwo-worker.exe` 成功（339MB）；`yujianwo-worker.exe computer` 真实 `/control` 实测 `ui_observe`（81 元素 / 3355 字符 / HTTP 211ms / capture 139.5ms）、`ui_click dry_run`（0.7ms）、`ui_execute_plan` Clear（187.2ms / Invoke 70.5ms / post_observe capture 114.7ms）全部成功，确认 `scripts.ui_fast_path`、`uiautomation`（含 bin DLL）与 `pywin32` 已随包收集；桌面端旧安装包需重打才生效。
- **真实应用环境完整链路（2026-12-17 17:xx）**：把重建的 `yujianwo-worker.exe`（339MB）替换进已安装「钰见我 Dev 0.1.57」资源目录（旧 exe 备份在 `api/tmp/ui_stream_mvp/installed-worker-old-0.1.57.exe`）并重启桌面端；`docker restart llmops-api llmops-celery llmops-celery-memory llmops-celery-beat` 加载 `DEV_RELOAD=0` 新代码。① API 容器内 `ComputerActionTool(requester=NILL)` → `call_host_worker` → `resolve_desktop_bridge`（DB 解析 `http://host.docker.internal:9876`）→ Electron bridge → 已安装 desktop 托管新 worker → Calculator：`ui_observe` 81 元素/3355 字符（wall 81.4ms / total 75.5ms / capture 74ms）；缓存命中 0.7ms；dry-run 0.8ms（click）/1.7ms（5 步 plan）；真实 5 步 `ui_execute_plan`（NDJSON 输入）260.5ms / wall 266.8ms，单步 35.8–40.4ms（method=invoke），`cache_hit=true`、`post_observe` capture 69.3ms、显示 15、strict 变/structural 不变；未知控件 `element_not_found`；3 次相同 Zero `loop_detected`（steps_ok=2）；`ui_screenshot_change` `screen_grab / reliable=true` capture 49.8/28.6ms、静态 `changed=false`；结束恢复显示 0。② Edge 真实窗口：`ui_observe` 159 元素/8094 字符/capture 1090.6ms/wall 1149.3ms，`ui_click dry_run` 1.2ms 绑定 Button id=2（未打印页面内容）。③ 旧动作回归：`list_windows`/`screenshot` 走 cua 后端仍成功（5.6s/6.3s）。④ 真实 Agent/HTTP 对话链路：临时 web 会话（测后定向删除）→ `POST /assistant-agent/chat/background`（HTTP 202，`device_id` 绑定 NILL 设备、`new_conversation=true`）→ Celery run 49 帧 `completed`；模型实际调用 `computer_action`：`ui_observe`（工具耗时 168ms）→ `ui_execute_plan`（5 个 `ui_click` 步骤，耗时 312ms，`cache_hit=true`、`steps_ok=5`、单步 39.1–40.4ms）→ 终答 7+8=15、`Display is 15`；未触发审批阻塞、未走旧 capture 动作。测试会话 `6d8ed6d8-1aeb-4d21-944e-03fc000771e4`。
- **未实现（沿用边界）**：桌面端双 Esc 紧急停止、物理接管检测、覆盖层排除自身截图（需桌面原生钩子，留桌面端阶段）；每用户本地 LLM/VLM、持续云端音视频流（多租户硬阻塞，不实现）。
- 验证：新增/相关定向测试 139 passed（`api/test/scripts/test_ui_fast_path.py`、`test_computer_control_worker_ui_fast.py`、`test_computer_action_ui_fast.py` + 既有 worker/computer_action 测试；`--noconftest`；另含打包/驱动扩展回归 180 passed）。