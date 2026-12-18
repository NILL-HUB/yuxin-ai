# 移动端客户端（APP 标准与落地状态）

> 更新日期：2026-11-17
> 定位：**云端优先的对话入口 + 设备按需**（**H5 与 App 同源同功能**：免装即可跨 iOS/Android 使用）——手机打开即对话（搜索/文档/生成/剪辑等云端能力全可达），涉及本机操作时按需切到某台设备，不做完整管理面移植。
> 主文档：[architecture-design.md](../architecture-design.md)
> 相关模块：[09-desktop-client.md](./09-desktop-client.md)（设备宿主与网关）｜ 设计规格：[2026-10-03-mobile-remote-control-multi-device-design.md](../../superpowers/specs/2026-10-03-mobile-remote-control-multi-device-design.md) ｜ 落地计划：[mobile-app-landing.md](../../superpowers/plans/mobile-app-landing.md)

## 1. 形态标准（2026-10-14 定稿）

### 1.1 新手引导（首次进入）
**选主题 + 4 步教程**，完成后进入极简首屏 `/m/home`：
1. **选主题**（芭比粉 / 芭比暗夜 / 商务经典 / 商务暗夜，与网页端同一套 `THEME_OPTIONS`）；
2. **怎么开口**：按住说话 / 点「打字」，说「你会什么」可让助手自我介绍；
3. **语音手势**：右滑锁定持续收听（松手不停）、左滑进实时对话（可打断）、上滑碰到 **✕ 胶囊** 才取消（距离不再触发取消）；
4. **会话记录在哪**：右上角胶囊是所有对话（先位置、后时间）；在这里说话默认开新对话，说「上次那个…」会自动续接；
5. **提醒与我的**：铃铛只在需要你确认时出现；头像进「我的」（会话管理 / 设备 / 外观 / 重播教程）。

引导可跳过，之后可在「我的 → 重新播放新手教程」重播（同一组件 `MobileOnboarding.vue`）。

### 1.2 极简首屏（`/m/home`，默认入口）
- **一屏一件事**：问候 + 「直接说，我来办」+ 按住说话 / 打字 + 一句规则提示；**无底部标签、无抽屉菜单**（`MobileShell` 只是纯容器）；
- **顶栏三件事**：①「会话记录」胶囊（→ `/m/chat`，带会话总数）② 待处理铃铛（**仅有待办时出现** → `/m/approvals`）③ 头像（→ `/m/mine`）；
- **发消息默认新会话**：先调 `POST /assistant-agent/home-route`（只读、不建会话、不调模型当无指代）：
  - `resume` → 直达旧会话，原句经 `?draft=` 交给 `MobileChat` 自动发送；
  - `new` → 弹「这次在哪做」（云端 / 设备；**「这台手机」置灰**，本地执行能力未接入），选定后进入 `/m/session/new`；
  - `clarify` → 首屏内联候选卡，点选直达旧会话或「都不是，新开一个」；
- **精度优先**：指代检测 → 最近会话词面检索 top3 → 轻量模型精判（默认阈值 0.85、超时 8s、目标必须在候选内）；无指代**零额外延迟**；未绑定模型 / 超时 / 低置信一律转反问，不静默跳错会话；
  - 召回口径：根会话 + **嵌套子会话**（对话内任务）都参与，按最近活跃排序；每会话各取最近 2 条消息与最新段摘要（窗口函数），避免长尾会话拿到空文本；
  - 打分去噪：中文虚词/指代词（的/了/那/个/呢…）与「上次/刚才」类词组不计入词面分，只保留实词 2-gram / 英文词 / 少量单字；标题权重 2.0、最近消息 0.8、摘要 0.6；
  - 精判执行器**有界（2 槽）**：槽位占满或超时直接降级反问，不排队、不放任长尾线程抢模型连接；
  - 路由接口失败 → **按新话题继续**（弹执行位置），不阻断发送；
- 语音：按住录音 → `/audio/audio-to-text` → 同一路由流程；录音权限失败给可执行提示。

### 1.3 会话记录（`/m/chat`，按执行位置聚合）
- **先位置、后时间**：首层按 `GET /conversations/placements` 列出「有会话的位置」（云端置顶、设备按最近活跃；某位置清零后自动消失）；点入 `?place=cloud|<device_id>` 再看该位置的会话；
- 组内按时间分区（今天 / 昨天 / 本周 / 更早），卡片=标题 + 「位置 · 相对时间」+ 运行/完成徽标（运行=主题强调色、完成=success 语义色）；支持更新时间 / 创建时间排序切换（位置内视图收为图标按钮，避免顶栏拥挤）；
- **导航闭环**：根级与位置内视图都有返回（深链直达时回落到 `/m/home`），不再依赖系统手势；
- **设备离线/解绑提示**：位置视图进入前探测 `/desktop/devices` 的读时状态（后端 `DEVICE_ONLINE_TTL_SECONDS` 权威），离线显示「历史会话仍可查看；要让它继续干活请先在电脑上打开桌面端」，已解绑显示「不能再在它上面执行」——避免用户把「看不到/不能继续」误判为数据丢失；
- **计数与列表同源（2026-11-17 修复）**：`device_scope` 在「取最近 N 条消息」**之前**应用（消息查询 join conversation）。此前先截断再过滤，云端会话多、更新频繁时会把设备上的旧会话挤出扫描窗口，表现为入口显示「10 个会话」、点进去空列表；
- 右上 **+** 新建会话（先选执行环境，与首屏共用 `MobilePlacePicker`）；位置视图右上「管理」→ `/m/sessions/manage`（**唯一入口**：从「我的」会话分组或会话记录的位置分组进入，不再在「我的」另设独立入口）；
- **会话管理**（`/m/sessions/manage`）：多选删除（进回收站 7 天）/ 单条重命名；**不做置顶**（后端无接口）。

### 1.4 消息流（`/m/session/:id`；`new` = 空白新会话）
移动端专属页面（不再跳桌面 `/home`）：顶栏（返回 / 会话名 / 新建会话）+ **执行位置条**（云端 / 在 XX 上执行，运行中显示徽标）+ 任务进度卡 + 消息流 + 输入区。历史加载与流式处理**全部复用共享实现**（`useGetConversationMessagesWithPage`、`applyChatStreamEvent`、`useStopAssistantAgentChat`），与桌面 HomeView 同源。

输入区已接：**图片上传**（与桌面同一 `useChatImageUpload`，按模型 `image_input` 能力禁用）、**语音输入**（`js-audio-recorder` → `/audio/audio-to-text`，录音即打断当前回答）、**产物预览**（移动端弹窗复用 `FilePreviewPanel`，不再依赖桌面右侧工作台）。任务进度卡里的「任务详情」抽屉在移动端按 `100vw` 展开，能看到 `task_session` 的 trace 与 detached 子会话消息。

任务化对话下，SSE 断开不会中断任务：移动端从首帧 ping 的 `data.run_id` 拿到 run_id 后，断线/回前台会轮询 `GET /assistant-agent/chat/runs/<run_id>`，终态再重拉历史；不会只看到半截气泡，任务也不会因页面挂起被取消。

**执行位置语义（2026-11-01）**：云端会话未选设备时只允许云端能力（浏览器走容器 worker）；本机文件/终端/电脑控制必须显式选择设备，后端不再隐式挑默认设备。移动端的位置选择器（云端/设备）与 `?device_id=` 契约不变，只是后端开始严格执行。

### 1.5 「我的」（头像入口，`/m/mine`）
用户卡（→ `/m/settings` 账号设置：头像/昵称/密码/语言/主题/登录设备）+ **会话**（按执行位置分区，点位置直达会话列表；该位置批量管理在列表顶栏「管理」）+ **设置**（设备管理 `/m/devices`、外观=主题色系与明暗、重看新手引导）+ **服务**（会员中心 `/m/membership`、分享赚钱 `/m/referral`）+ 退出登录。
**会话板块规则**：只有产生过会话的位置才出现（自动绑定但没用过的设备不出现）；清空某位置全部会话后自动消失；**云端默认置顶**。
**导航形态开关已下线**：不再有「底部标签 / 抽屉」两套导航，见 §2.1。

### 1.7 会员中心与分享赚钱（`/m/membership`、`/m/referral`）

会员能力在移动端**拆成两页**，避免单页堆满两套业务；两页都在移动壳内，不再跳桌面 `/membership`（旧入口会带用户离开移动端且没有返回，2026-11-17 修复）：

| 页面 | 负责 | 数据/操作 |
|---|---|---|
| 会员中心 `/m/membership` | **充值、兑换、订单记录与退款、算力流水、存储扩容包** | 会员状态与算力余额（`/membership/summary`，`is_active` 为身份唯一权威）；会员套餐（`plan_type=membership`，默认选第一个付费套餐避免落到 0 元体验卡）与算力充值（`balance` 余额充值 + `credits` 算力包）；**存储扩容包**（`plan_type=storage_addon`，展示容量 GB / 价格，余额或在线支付）；余额/在线支付下单（`/orders`）；**订单退款（仅支付后 7 天内）**：已支付且未超 7 天退款期的订单可申请退款，先调 `GET /refunds/preview` 展示退款截止时间/订单金额/已消耗算力/折算扣除/预计退款与汇率说明，填原因提交 `POST /refunds`，下方展示退款记录（`GET /refunds`，每行标注「我的订单退款」）；超 7 天订单按钮替换为「已超 7 天退款期」提示、不可退款。页面还展示**可用余额 / 冻结金额**卡片与冻结原因说明（冻结为下级订单 7 天退款保障期内返佣）。**分组标题行展示账户余额 `¥x.xx`**，余额支付不可用时提示「账户余额 ¥a，不足以支付 ¥b，可改用在线支付或先充值」；兑换码；算力流水（`/membership/credit-transactions`，10 条/页「加载更多」）；最近订单；底注指引「去提现 →」跳 `/m/referral` |
| 分享赚钱 `/m/referral` | **分销、提现、查看下级** | **可提现余额 = 账户余额 `balance`（可用余额）**（冻结佣金记在 `frozen_balance`，不可提现/消费；`commission_balance` 是只增的累计佣金 `total_commission`，买套餐后不会减少，不能用作可提现口径）；页面明确展示**可用余额 / 冻结金额**及冻结原因（下级订单 7 天退款保障期内返佣，期满自动转入可用余额；期间下级退款直接从冻结佣金回扣）；佣金记录展示冻结中/可用/退款与解冻时间（`entry_type=commission_refund` 的负数行标注「退款导致佣金回退」、下级名与订单号）；**退款记录区**合并展示「我的订单退款」（`+¥` 正金额，状态为审核状态）与「下级退款」（`-¥` 负金额，显示下级名/订单号/佣金回退）两类记录并按时间倒序，标签不同；累计提现/下级人数（`/account/balance` + `/distribution/me`）；邀请码、邀请链接、佣金比例；**二维码由前端基于 `share_url` 生成**（`/distribution/qrcode` 在服务端缺 qrcode 库时降级 JSON、无可用图；`qrcode` 包为 CJS，必须动态 `import()` 取默认导出，静态默认导入在生产构建为 `undefined`）；**申请提现**（`/balance/withdraw`，最低 1 元且不超过可用余额）：必须填写收款信息（持卡人姓名、11 位手机号、开户行、16-19 位银行卡号），二次确认后提交，待 admin 审核后线下打款；提现记录展示脱敏卡号与状态；我的下级（`/distribution/subordinates`）；佣金记录（`/distribution/commissions`） |

入口均在「我的 → 我的东西」，两页都用 `MobileTopBar` 返回 `/m/mine`。

### 1.6 设备（`/m/devices`）与审批（`/m/approvals`）
- 设备：状态 + 「会话」入口（**仅对有会话的设备出现**，与位置聚合同源）+ 绑定说明；设备绑定/重命名/解绑仍在桌面端或网页端完成；
- **审批中心**（原「通知」页签升级）：
  - **待处理**：普通工具确认卡（风险等级、执行摘要、可展开参数/目标/影响/回滚、记住授权、确认/取消、来源会话）＋ **小钰需要你决定**（决策内核 `confirm` 类动态，可直接「去处理」或「知道了」）；
  - **小钰动态**：未处理/已处理、详情、有用/没用、知道了、全部已读；与桌面审批页共用同一批 `/proactive-feed` 接口与 kind 映射（`shared/views/proactive-feed-display.ts` 单一权威）；
  - **未读角标**：首屏铃铛（仅有待办时出现）显示「待确认数 + 未读动态数」，由 `useApprovalsLive`（`shared/hooks/use-approvals-live.ts`，桌面侧栏与移动端共用）单例统一维护（30s 轮询兜底 + 主动动态 WS / 审批实时信号），页面与壳共享同一份状态，不重复建连接。
- 主动性设置、行动授权、长期目标管理仍只在桌面审批页维护，移动端只承接「需要你现在决定/知道」的部分。

## 2. 技术形态

- **路由**：独立 `/m/*`（布局壳 `MobileShell`，与桌面 `DefaultLayout` 互不影响）。
- **三种入口**（路由守卫按优先级判定）：① **手机/平板浏览器 UA → H5 免装直达**
  （用户不装 App，安卓/iOS 打开网址即用同一套界面与功能；含 iPadOS 13+ 的
  Macintosh 伪装识别）；② Capacitor 原生壳；③ 显式 `?shell=mobile`；
  `?shell=desktop` 可强制留在桌面端。**H5 与 App 加载同一份前端**，因此内容与
  功能完全一致（App 仅为容器）。
- **复用**（逻辑层 100% 共用）：`services/`、`models/`、`i18n`、组件基座（AppButton/AppCard/…）、**对话组件层**（AiMessage/HumanMessage/ChatComposer/ChatWorkLog…）、共享流处理 `views/shared/chat-stream.ts`；主动动态的 WebSocket 与未读状态已上移到 `shared/hooks/`，桌面侧栏与移动端共用同一实现。
- **导航（2026-11-17 收敛，2026-12-06 修正入口落点）**：**只保留「极简首屏 + 二级页返回」一种形态**——`MobileShell` 仅渲染 `router-view` 与首次引导跳转，不再有 tabbar / drawer / `nav` 偏好；所有二级页统一用 `MobileTopBar`（返回 + 标题 + 右侧动作），返回走 `router.back()`，直接深链打开时回落到各页 `backTo`（会话记录 `/m/home`、审批/设备/设置 `/m/home`、管理页 `/m/chat`）。`/m` 默认重定向 `/m/home`；`/m/chat`、`/m/approvals`、`/m/devices`、`/m/mine`、`/m/settings`、`/m/sessions/manage` 保留（深链/推送直达）。主题复用 `useTheme`（四套皮肤与网页端同键持久化）。

  **站外入口落点（2026-12-06 修）**：手机/平板浏览器（H5）或 Capacitor 原生壳打开**站点根路径**（`/` 或 `/home`）时，全局守卫（`ui/src/router/index.ts` 的 `shouldUseMobileShell()` 分支）落到 **`/m/home`**，与会话列表 `/m/chat` 区分。历史上该分支曾指向 `/m/chat`，导致新用户首次打开网址直接看到会话列表，§1.2 的首屏能力（按住说话、`home-route` 指代路由、环境选择）在首次入口上完全用不到。守卫测试：`ui/src/router/__tests__/mobile-shell-entry.spec.ts`（4 条，含「管理端两个 `/admin/m` 分流点未被误改」的反向断言）。**管理端** `/admin` 在移动壳下仍分流到 `/admin/m`，不受此改动影响。
- **执行位置**：`useMobileShell().place` 单一状态——会话列表按 `place` 筛选；新会话的环境选择（`MobilePlacePicker`，列表与会话内共用）决定 `device_id`（云端=不绑设备）；打开已有会话时列表把 `desktop_device_id` 作为 `?device_id=` 带过去，会话页据此展示位置并在后续请求中保持绑定。

### 2.1 统一设计基座（2026-11-17 落地；2026-12-13 翻新为 iOS 视觉语言）

**目标**：消除「首页壳 + 旧页面路由拼接」的割裂感——所有移动端页面共享同一套骨架、间距与顶栏，功能一个不少。
2026-12-13 起全套基座改为 **Apple HIG（iOS）视觉语言**：系统字体栈（SF Pro / PingFang SC）、
Large Title、Inset Grouped 分组卡片、44px 导航栏（毛玻璃 + hairline）、按压弹簧缩放；
**强调色跟随主题 `--aicss-accent`（粉/蓝 × 明暗四皮肤自动适配），不写死 iOS 蓝**。类名与页面 DOM 不变。

| 层 | 单一实现 | 说明 |
|---|---|---|
| 页面骨架/间距 | `ui/src/mobile/ui.css`（`m2-*` 基座 + 过渡期 `m-*` 统一值） | iOS Inset Grouped：页面左右 16px、分组卡片 12px 圆角 + `0 0 0 0.5px` hairline；列表行 `m2-row` 最小 52px、16px 正文、分隔线从文字对齐处起（左 16px）；空/加载态 `m-empty` / `m-state`；分组标题 13px 常规灰 |
| 顶栏 | `ui/src/mobile/components/MobileTopBar.vue` | iOS 导航栏：44px 高 + 毛玻璃（`saturate(180%) blur(20px)`）+ 底部 hairline；标题 17px/600；返回为**透明底强调色 chevron（44px 触区）**（`.m2-back`）；`right` 插槽 + `.m2-navbtn` 文字动作；`plain` 变体用于非吸顶场景；**页面不再各写 header**；顶栏/首页/会话头统一加 `env(safe-area-inset-top)` |
| 字体/动效 | `ui.css` 的 `--m-ios-font` / `--m-ease-spring` | 系统字体栈优先，数字等宽（`tabular-nums`）；按压反馈 `scale(0.94~0.97)` + `cubic-bezier(0.34,1.56,0.64,1)` 弹簧；尊重 `prefers-reduced-motion` |
| 入口壳 | `MobileShell.vue` | 纯容器（`router-view` + 首次引导判定），无 tabbar/drawer；`use-mobile-shell.ts` 只保留 `place/onboarded` 与 UA 判定 |
| 卡片化二级页 | 我的 / 设置 / 会话记录 / 会话管理 / 设备 / 审批 / 会员中心 / 分享赚钱 | 分组标题 + 白卡 + 行分隔；会话管理底部操作条改为 sticky（`重命名 / 删除`）；会员/分享页 hero 卡用主题强调色渐变，选中套餐带勾选与高亮 |
| 颜色 | 只用主题 token（强调色跟随主题） | 强调色一律 `--aicss-accent`（四套皮肤自动适配，**不写死 iOS 蓝**）；危险 `--aicss-danger(-soft)`、成功 `--aicss-success`、遮罩 `--color-mask-bg`、阴影 `--aicss-shadow-*`；hairline 用 `--aicss-border` 派生（`--m-hairline`） |
| 主题选择卡 | `shared/components/ThemePicker.vue` | 两列卡片压缩预览（64×48）+ 标题不换行，修复「芭比粉」在移动端换行成两行 |
| 语音手势 | `voice-gesture.ts`（纯函数，单一权威）+ 首页录音态 UI | 按住后显示：上方 **✕ 取消胶囊**、下方左右落点（`← 实时对话` / `锁定 →`）；**取消=指针命中胶囊矩形热区**（`resolveVoiceGesture(dx,dy,overCancel)`，不再按上滑距离），左右仍按 90px 位移阈值，松手才生效；旧横向滑条已删除 |

**构建产物一致性**：`docker/ui-prod.sh|ps1` 增加 `--no-cache` / `-NoCache` 开关。Docker 层缓存偶尔会命中旧 `ui/src` 快照（表现为「源码已改、页面依旧」），此时用强制重建；常规构建后可用 `docker exec llmops-ui grep <新类名> /usr/share/nginx/html/assets/*.css` 自证产物已更新。

### 2.3 App 内更新（2026-11-29 修好断链）

**机制**：`ui/src/shared/utils/app-update.ts` 在原生壳内比对
`manifest.version`（服务端 `/app-update-manifest`）与
`@capacitor/app` 的 `getInfo().version`（= Android `versionName`），
`compareVersion(manifest, current) > 0` 才提示；更新走系统浏览器打开 APK 直链
（Android 不允许 App 内静默安装）。

**曾经的故障（已修）**：`build.gradle` 把 `versionName` 硬编码为 `"1.0"`，而
`release.sh` 又在构建**之后**才写 `mobile/package.json` 版本 → 打出来的包版本号
永远是 `1.0`，`compareVersion("0.1.2","1.0") = -1` → **恒判「无更新」**，用户在
App 里永远收不到提示。能力代码和单测都正确，唯独版本值从未同步。

**现行规则（勿破）**：
- 版本号唯一事实源是 `mobile/package.json`；`build.gradle` 从中读取
  `versionName`，并由语义化版本推导 `versionCode`（`major*10000+minor*100+patch`）。
- 发版必须走 `mobile/scripts/release.sh <x.y.z>`：它先写版本号、再 `cap sync`
  与 `assembleRelease`。**手改 package.json 后忘记同步会导致包版本落后**。
- 守卫：`api/test/test_mobile_app_update_wiring.py` 断言这三条（versionName 无字面量、
  写版本早于构建、版本号形如 x.y.z）。

**过渡注意**：修复前发出的包（versionName=`1.0`）在语义上「比 0.1.3 新」，
因此这些设备**必须手动安装一次 0.1.3**；从 0.1.3 起（含 0.1.3→0.1.4）才会自动提示更新。

### 2.2 Android 安装包下载入口（2026-11-29 落地）

- Web 端（含手机 H5、用户/管理端侧边栏、登录页、Widget）统一由 `ui/src/shared/components/ClientDownloadButton.vue` 呈现下载入口；Android 是否出现由后台 `desktop_client_config.android_download_url` 决定，总开关为 `download_enabled`。**手机 H5 走 `MobileShell` 而非 `DefaultLayout`**，入口在「我的」页（`MobileMine.vue`）以列表行呈现，与桌面侧边栏共用同一公开接口。
- **仓库不内置 APK**：`mobile/` 只是 Capacitor 工程，不产出安装包。发版后将 APK 上传到可公网读取的位置，在「全局控制配置 → 桌面客户端 → 客户端下载入口」填直链/版本即可，无需改代码发版。
- 数据接口与桌面下载同源：`GET /client-downloads`（公开），详见 `modules/09-desktop-client.md` 的「Web 端客户端下载入口」。

## 2.4 权限清单与申请策略（2026-12-11）

Android 6+ 的**危险权限必须运行时授权**，平台**不允许「安装即授权」**（这是系统规则，
不是实现取舍）。本项目分三层：

| 权限 | 用途 | 类型 | 授予方式 |
| --- | --- | --- | --- |
| `INTERNET` / `ACCESS_NETWORK_STATE` / `WAKE_LOCK` / `VIBRATE` | 网络、离线提示、推送唤醒、震动反馈 | Normal | Manifest 声明，**安装即生效、不弹窗** |
| `RECORD_AUDIO` | 按住说话、声纹录入（`js-audio-recorder` → `getUserMedia`） | Dangerous | **首次进入 App 集中申请**（`ensureInitialAppPermissions`） |
| `CAMERA` | 扫一扫（`@capacitor-mlkit/barcode-scanning`） | Dangerous | 按需：扫码时由 WebView 触发 Capacitor 的权限回调 |
| `POST_NOTIFICATIONS` | 推送（Android 13+ 才有该权限） | Dangerous | 首次进入 App 集中申请 |

**唯一入口**：`ui/src/shared/utils/app-permissions.ts`（语义别名 `microphone` / `camera` /
`notifications`）；原生实现 `mobile/android/app/src/main/java/ai/yujianwo/mobile/AppPermissionsPlugin.java`
（`check` / `request` / `openSettings`）。Capacitor 的 `BridgeWebChromeClient` 负责把 WebView 的
`AUDIO_CAPTURE` / `VIDEO_CAPTURE` 转成系统请求，但**前提是 Manifest 已声明**。

**被拒后的自救（关键）**：系统对「已拒绝」的权限**不再弹窗**。因此语音失败且判定为
`NotAllowedError` / `PermissionDeniedError` / `SecurityError` 时，弹窗提供「去设置开启」
（`openSettings` 跳应用详情页）——没有这个入口，用户点错一次就永远用不了。

**防漏守卫**：`mobile/scripts/check-android-permissions.mjs`（`release.sh` 构建前执行）。
新增需要危险权限的能力时**三处同改**：Manifest 声明 + 该脚本的 REQUIRED 清单 +
`app-permissions.ts` 的 alias。历史事故：语音功能上线后 Manifest 长期缺 `RECORD_AUDIO`
（未声明即拒绝且不弹窗），表现为「点语音提示无权限、也不弹授权框」。

## 3. 服务端支撑（本模块新增/扩展）

| 能力 | 入口 | 说明 |
|---|---|---|
| 会话位置聚合 | `GET /conversations/placements` | 只返回产生过会话的位置（云端置顶、设备按最近活跃），计数与列表口径一致 |
| 会话位置过滤 | `GET /conversations/recent?device_id=cloud\|<id>` | 缺省为既有混排（桌面端行为不变）。**位置条件在消息截断前生效**（join conversation），保证入口计数与列表口径一致；返回 `desktop_device_id`/`is_running`，设备在线态由 `/desktop/devices` 的读时计算提供 |
| 主页会话路由 | `POST /assistant-agent/home-route` | 只读：指代检测 + 最近会话词面检索 + 轻量模型精判，返回 `new/resume/clarify` 与候选；不创建会话；阈值/超时在 admin `home_routing` |
| 列表字段 | `recent` 返回 `desktop_device_id` + `is_running` | 移动端位置标识与运行徽标的数据源 |
| 执行态标记 | Redis `agent:conv-running:<id>`（TTL 600s） | 写入/清除由 **Celery 对话任务**负责（任务拿到 conversation_id 后 mark，finally unmark）；不再由 SSE 生命周期控制 |
| 对话 run | `POST /assistant-agent/chat`、`POST /assistant-agent/chat/background`、`GET /assistant-agent/chat/runs/<run_id>`、`GET .../runs/<run_id>/stream?after=N`、`POST .../runs/<run_id>/stop` | 创建 run + Celery 执行 + Redis 事件日志；SSE 只是订阅，断线不取消；`after` 支持回放 |
| 审批与动态 | `GET /tool-confirmations`、`GET /proactive-feed`、`POST /proactive-feed/<id>/{read,dismiss,feedback}`、`GET /proactive-feed/unread-count` | 移动审批页与桌面审批页同一批接口；正常工具审批与「小钰需要你决定」同屏 |
| 任务会话 | `GET /conversations/<id>/tasks`、`GET .../tasks/<task_session_id>`、`POST .../detach` | 移动端进度卡的任务详情抽屉直接复用，子会话消息按需展示 |
| 动态实时 | Socket.IO `proactive_feed_notification`（房间 `proactive:<account_id>`） | 移动壳与审批页共享单例连接；断线时 30s 轮询兜底角标 |

**指代路由评估（2026-11-19，30 条模糊口语样本 × 真实数据 × 真实精判模型）**
- 结果：错接 0、漏接 0；明确指向 6/10 直接 `resume`，其余（多条相似会话/无对应会话）全部 `clarify`；无指代 6 句全部 0ms `new`；
- 延迟（仅指代句）：P50 4.1s / P95 8.0s（有界执行器硬顶）；无指代零额外延迟；
- 评估中修掉的真实缺陷：`MessageStatus` 从 `internal.model` 误导入导致**凡带指代的请求全部 500**（前端 catch 后静默新建）；精判超时 2.5s 短于模型真实耗时（3.1~3.6s），导致「每次都反问 + 白等 2.5 秒」；词面打分未过滤虚词，候选 top1 恒为 recent_text 最长的会话；最近窗口排除嵌套子会话、消息按全局 limit 截断导致长尾会话文本为空。

**会话命名（2026-11-19 统一为两级，全端同一后端入口）**：
- **结构化标题**：`chat` 入口在首条消息落库**之前**，用用户原话（去代码块/HTML/多余空白、截 48 字）写入 `conversation.name`——不依赖模型，任何入口（完整面板/移动端/组件/定时任务）与任何中断路径都不会留下 `New Conversation` 哨兵；
- **LLM 语义标题**：流收尾用 `query + 首轮回答摘要` 生成更易指代的标题并覆盖；模型失败/超时保留结构化标题，不再回退英文/中文哨兵；
- 存量哨兵名由 `api/scripts/backfill_conversation_titles.py` 按**首条用户消息**回填（2026-11-19 已回填 68 条；余下 36 条是没有任何用户消息的空会话）；
- 前端展示统一走 `conversation-display.ts`：真实标题 > 首条用户消息摘要 > 「新对话」，移动端两个列表与桌面组件共用 `resolveSessionDisplayName`。

**已知边界**：全新会话的**首轮**对话，服务端要到流的中后段才下发会话 id，首轮「运行中」标记窗口较短（第二轮起即时准确）。标题以**首条消息**为基准（结构化标题 = 首条 query 清洗结果，LLM 增强也以首轮为输入），后续话题不会滚动更新——这是有意的：用户口头指代通常引用开场话题；子会话主题已纳入指代召回，但列表里父会话名仍可能对不上用户记忆。相似会话（如 3 条「问时间」）按设计反问而不猜。「这台手机」执行位置置灰（本地执行能力未接入）。

## 4. 未完成 / 后续

- **指代路由阈值调优**（admin `home_routing` 可调；评估基线见 §3「指代路由评估」）；「这台手机」本地执行能力待接入。
- **终端形态决策（2026-11-14）**：**不做 iOS 原生产品**。iOS 没有 Android 无障碍的等价能力（第三方 App 不能读取/点击其他 App，XCUITest 仅限开发测试环境），且侧载需 App Store 审核或欧盟受控市场（运营者门槛极高），投入产出不成立。iOS 用户走 **H5/PWA 遥控端**（现有移动 Web 已覆盖对话/任务/审批/产物/设备列表）。
- **浏览器通知（Web Push）已落地（2026-11-14）**：`web_push_subscription` 订阅表 + VAPID 密钥（admin 推送配置页生成/轮换）+ `/push/vapid-public-key|web-subscribe|web-unsubscribe|web-status|web-test` + `WebPushService`（410/404 立即停用、连续失败 5 次停用）；与原生推送（个推/友盟）在 `PushGatewayService.notify_account` 合并，任一通道成功即视为送达。**覆盖范围**：iOS 16.4+ Safari（需添加到主屏幕，走 APNs）与海外 Android/Firefox（Mozilla autopush）；**国内 Android 的 Chrome 走 FCM 通常不可达**，由 Android 被控端 App 的原生推送承接。
- **Capacitor 原生壳的定位收窄为「Android 被控端」**：只在需要本机 GUI 自动化（无障碍/截图/前台服务）时打包，UI 复用同一套 Vue；**遥控端不需要壳**。推送 SDK / 厂商通道资质（离屏通知）、原生文件保存/分享、深链仍待做，见落地计划阶段 3–4；当前移动审批/动态只在**应用内前台**实时（WS + 轮询），页面关闭后没有系统推送（Android Chrome/PWA 可用 Web Push；iOS 需 16.4+ 且添加到主屏幕）。
- **设备网关长连接**（P1：离线派发、断网续传、审批挂起-复活）仍未实现；当前手机驱动电脑依赖设备在线 + 服务端按 `device_id` 解析 bridge 的短连接链路；
- 更多主动事件类型按需接入动态流（动态流本身已是统一收件箱，不需要另建通知表）；
- 真机（Android 各版本/ROM、iOS Safari）整体验收；重点覆盖登录、任务化对话、切后台恢复、断线重连、图片上传、语音、产物预览、审批确认/取消、键盘与安全区。

## 5. 任务化对话与断线语义（2026-10-31 落地）

交互式对话已从「SSE 生成器直接执行」改为 **任务化执行 + SSE 订阅**：

1. `POST /assistant-agent/chat` 创建 run（`queued`），立即投递 Celery；
2. worker 消费 `AssistantAgentService.chat` 到终态，逐帧写 Redis 事件日志，运行态写 `assistant:chat:run:<id>:status`；
3. HTTP SSE 只是订阅者：客户端断开只关闭订阅生成器，**worker 继续执行**；
4. 只有显式 stop（`POST /assistant-agent/chat/runs/<id>/stop` 或旧 `chat/<message_id>/stop`）才取消；
5. 终态后 answer / thoughts / billing / memory 由 worker 消费生成器时完成落库；
6. 移动端 SSE 断开后按 `run_id` 轮询 `/chat/runs/<id>`，终态重拉历史；回到前台也会补一次状态；`/runs/<id>/stream?after=N` 支持事件回放；
7. **停止后不立即清空/重拉**：点停止只发 `stop`（跨进程 Redis 停止标记让 Celery 内的 Agent/工具在 0.5s 内收口），保留 `run_id` 与轮询，等 run 进入 `cancelled` 终态、worker 落库完成后再重拉历史；停止瞬间保留已展示内容，避免「点了停止内容全消失」。

**边界与治理**：

- 事件/状态保留 24h；`/runs/<id>/stream` 的 `after` 是已消费原始帧数；
- worker 崩溃/消息丢失由 `cleanup_stale_chat_runs`（每 10 分钟）扫描活动 run，按 `updated_at` 超过 30 分钟标记 `failed`；
- 任务执行期间每 30s `touch` 一次运行态，长任务不会被误判僵尸；
- 用户提交后可以离开页面/关掉 App，任务继续；回到会话看结果即可。费用治理改为「run 状态 + 显式取消 + 僵尸清理」，不再用「断线即取消」；按用户/会话的预算与并发上限仍由现有 Agent/Celery 治理，后续可继续收敛。
