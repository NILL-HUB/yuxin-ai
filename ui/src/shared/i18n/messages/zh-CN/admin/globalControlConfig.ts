export default {
  title: '全局控制配置',
  description:
    '统一管理平台侧全局行为配置：模型运行时降级、外部素材获取、会话 Checkpoint、审批挂起-复活、技能目录同步、图像请求策略与视觉兜底模型、路由决策置信度门控，以及桌面客户端连接与更新推送。',
  loadFailed: '加载全局控制配置失败',
  saved: '全局控制配置已保存',
  saveFailed: '保存全局控制配置失败',
  save: '保存全部配置',
  sections: {
    runtimeFallback: {
      title: '模型运行时降级',
      description: '控制模型请求失败时的自动重连行为。',
    },
    mediaFetch: {
      title: '外部素材获取',
      description: '控制对话中获取外部图片等素材的能力，以及未报告体积时的估算上限。',
    },
    agentCheckpoint: {
      title: '会话 Checkpoint',
      description: '控制会话级 Checkpoint 是否开启，用于会话状态保存与恢复。',
    },
    approvalSuspendResume: {
      title: '审批挂起-复活',
      description:
        '开启后高风险工具等待确认超短宽限即挂起本轮（释放执行资源），你在审批中心确认后 Agent 自动继续；关闭时保持原阻塞等待行为。',
    },
    skillCatalogSync: {
      title: '技能目录同步',
      description: '控制启动时是否自动将技能目录同步到知识库。',
    },
    imageRequestPolicy: {
      title: '图像请求策略',
      description: '控制图像生成类请求在绑定模型不可用时的处理策略。',
    },
    visionFallback: {
      title: '视觉兜底模型',
      description: '配置视觉理解能力的兜底模型，主模型不可用时自动切换。',
    },
    modelKeyPool: {
      title: '模型 Key 池',
      description: '控制模型 Key 的熔断阈值与冷却恢复时间。',
    },
    routingConfidence: {
      title: '路由决策置信度门控',
      description:
        'LLM 路由/分类结果置信度低于阈值时回退保守路径（任务分类回退关键词判定、意图识别回退默认意图）。',
    },
    runtimeLimits: {
      title: '运行时限额与调度',
      description:
        'Agent 事件监听超时、审批等待窗口与纠偏时效、定时任务僵尸判定阈值，以及调度时区（cron 按该时区解释）。',
    },
    contextCompression: {
      title: '工具结果压缩',
      description:
        '工具返回的长内容进入对话上下文前的压缩：超长 JSON 数组按结构采样、日志按模板折叠、超长文本头尾截断，防止上下文被大结果撑爆。默认开启。',
    },
    homeRouting: {
      title: '主页会话路由',
      description:
        '判断主页新消息是续接旧会话还是新话题：精度优先，不确定时反问用户点选；普通新话题不产生额外延迟。',
    },
    contextBudget: {
      title: '会话上下文治理',
      description:
        '分段摘要触发缓冲、旧工具结果清理组数、checkpoint 保留时长，以及请求级快照（思考全文）的瘦身与删除天数。长会话性能由这里控制。',
    },
    modelRouting: {
      title: '模型路由与工具披露',
      description: '主模型兜底档位，以及给模型看的工具清单预算',
    },
    toolSelector: {
      title: '工具选择器（向量召回）',
      description:
        '在 LLM 语义选择工具前，先用向量相似度把候选工具缩窄到指定条数；候选越少，模型选得越准、成本越低。默认开启，embedding 不可用时自动回退全量候选。',
    },
    recycleBin: {
      title: '回收站容量管理',
      description:
        '账号回收站的占用上限与最旧优先自动清理。达到上限时先彻底销毁最旧条目为新删除腾空间；单条本身超过上限则直接永久删除。',
    },
    toolLifecycle: {
      title: '工具生命周期淘汰',
      description:
        '每日自动扫描：目录条目失效、MCP 实例连续失联、工具长期零调用或成功率过低时的处置阈值。统计未满观察期时只告警不淘汰。',
    },
    toolCatalog: {
      title: '外部工具目录源',
      description:
        '每小时同步的工具目录来源。官方 Registry 明确允许下游聚合；Smithery 条款未确认且只提供参考信息，默认关闭。',
    },
    realtimeVoice: {
      title: '实时语音',
      description:
        '语音对话链路：串联管线（VAD→识别→Agent→合成）或豆包端到端实时语音（全双工、可打断）。密钥只进不出，保存后仅显示「已配置」。',
    },
    desktopClient: {
      title: '桌面客户端',
      description: '配置桌面客户端的 API 服务器地址与更新推送（更新包地址、是否推送）。',
    },
  },
  fields: {
    enabled: '启用',
    approvalSuspendResumeHint:
      '建议与会话 Checkpoint 一同开启（续跑不重放已完成的工具）；开启后单轮等待确认最长 30 秒即挂起。',
    retryAttempts: '重连次数',
    retryAttemptsHint: '模型请求失败时自动重试的次数，默认 5 次，需大于 0。',
    retryAttemptsInvalid: '重连次数必须大于 0',
    maxBytesMb: '素材体积上限 (MB)',
    maxBytesMbHint: '外部素材未报告体积时按此上限估算，默认 512 MB，需大于 0。',
    maxBytesMbInvalid: '素材体积上限必须大于 0',
    policy: '请求策略',
    policyHint: 'strict：仅使用绑定模型；auto_upgrade：绑定模型不可用时自动升级到更高档位模型。',
    policyStrict: '严格（strict）',
    policyAutoUpgrade: '自动升级（auto_upgrade）',
    provider: '供应商',
    providerPlaceholder: '如 openai',
    model: '模型',
    modelPlaceholder: '如 gpt-4o',
    failureThreshold: '熔断失败阈值 (次)',
    failureThresholdHint: '同一 Key 连续失败达到该次数后熔断，默认 3 次，需大于 0。',
    failureThresholdInvalid: '熔断失败阈值必须大于 0',
    cooldownSeconds: '冷却恢复 (秒)',
    cooldownSecondsHint: '熔断后经过该时长自动恢复为可用，默认 300 秒。',
    taskClassificationMinConfidence: '任务分类最低置信度',
    intentRecognitionMinConfidence: '意图识别最低置信度',
    routingConfidenceHint:
      '取值范围 0~1，0 表示不门控（保持既有行为）。低于阈值的 LLM 结果不再被采信，改为回退保守路径。',
    routingConfidenceInvalid: '置信度阈值必须在 0 到 1 之间',
    agentListenTimeoutSeconds: 'Agent 监听超时 (秒)',
    agentMaxIterations: '单轮最大执行步数',
    agentMaxIterationsLimit: '可调上限（步）',
    agentMaxIterationsInvalid: '单轮最大执行步数不能超过可调上限',
    agentHardRuntimeSeconds: '绝对硬上限（秒，0 = 不设）',
    agentStallWarningSeconds: '无进展提醒阈值（秒）',
    autoResumeLostSubtasks: '进程重启后自动恢复中断的子任务',
    toolConfirmationWaitSeconds: '审批等待窗口 (秒)',
    midturnRedirectTtlSeconds: '纠偏消息有效期 (秒)',
    scheduleStaleRunHours: '僵尸任务判定 (小时)',
    appTimezone: '调度时区',
    appTimezonePlaceholder: '如 Asia/Shanghai',
    runtimeLimitsHint:
      '单轮最大执行步数控制一次任务最多进行多少轮工具调用（默认 60）；可调上限由管理员决定，实际步数超过上限时会被钳制。单轮最长执行时间按墙钟强制停止卡住的任务（默认 1800 秒）。审批等待窗口同时作为执行中纠正消息的有效期；僵尸任务判定小时数用于把超时仍 running 的定时任务记录标记为失败。',
    runtimeLimitInvalid: '运行时限额必须为大于 0 的数值',
    appTimezoneInvalid: '调度时区需为 IANA 名称（含斜杠，如 Asia/Shanghai）',
    minChars: '触发压缩最小字符数',
    minTokens: '触发压缩最小 Token 数',
    maxItems: '数组采样条数上限',
    maxLogLines: '日志模板行数上限',
    contextCompressionHint:
      '内容超过字符与 Token 阈值才会压缩；压缩保留错误行与统计信息，比直接丢弃更完整。关闭后长工具结果将原样进入上下文。',
    contextCompressionInvalid: '压缩阈值必须为大于 0 的数值',
    compactBufferTokens: '分段压缩预留缓冲 (token)',
    segmentCloseMaxMessages: '关段消息数阈值（0=关闭）',
    segmentCloseMaxTokens: '关段 token 阈值（0=关闭）',
    segmentCloseMaxAgeHours: '关段空闲小时数（0=关闭）',
    segmentRecallScan: '跨段召回扫描段数',
    summaryMaxChars: '单段摘要最大字符数',
    rotationEnabled: '启用会话自动轮换',
    rotationMaxTurns: '轮换轮数阈值（0=关闭）',
    rotationIdleHours: '轮换空闲小时数（0=关闭）',
    microcompactKeepRecentGroups: '保留最近工具结果组数',
    checkpointTtlMinutes: 'Checkpoint 保留时长（分钟）',
    agentThoughtPromptDays: '思考全文瘦身天数',
    agentThoughtDays: '思考记录删除天数',
    contextBudgetHint:
      '关段可由消息数 / token / 空闲时间任一条件触发（0 表示关闭该条件）；跨段召回扫描越多越容易取到早期内容。会话自动轮换会把事实台账、最新摘要与设备绑定交接给新会话，用户无感知。思考全文先瘦身为空、再按删除天数物理清理。',
    contextBudgetInvalid: '上下文治理数值必须为大于 0 的整数',
    contextBudgetZeroInvalid: '关段/轮换阈值必须为大于等于 0 的整数',
    routeConfidenceThreshold: '自动续接置信度阈值（0-1）',
    routeLlmTimeoutMs: '精判超时（毫秒）',
    routeMaxCandidates: '候选会话数上限',
    routeThresholdInvalid: '主页路由置信度阈值必须在 0 到 1 之间',
    homeRoutingInvalid: '主页路由超时与候选数必须为大于 0 的整数',
    homeRoutingHint:
      '只有出现指代词（上次/之前/继续…）才会检索并精判；未绑定「主页会话路由」模型或超时时会转反问，不会静默跳错会话。',
    vectorRecallEnabled: '启用向量召回',
    vectorTopK: '候选缩窄条数上限 (top-k)',
    vectorRecallHint:
      '仅在走 LLM 语义选择时生效（关键词直接命中时零开销）；若发现想要的工具没被选到，可调大 top-k 或关闭该通道。',
    vectorTopKInvalid: '候选缩窄条数必须大于 0',
    autoPurgeEnabled: '启用自动清理',
    accountCapPercent: '上限占总容量比例 (%)',
    accountCapMaxGb: '单账号上限封顶 (GB)',
    accountCapMinGb: '单账号上限下限 (GB)',
    recycleBinHint:
      '上限 = min(总容量 × 比例, 封顶)，且不低于下限；仅统计用户删除与 Agent 代删的云端内容，本机文件不计入。关闭自动清理后只记录占用，不自动删除。',
    recycleBinInvalid: '回收站上限参数必须为大于 0 的数值',
    recycleBinRangeInvalid: '封顶必须不小于下限',
    lifecycleEnabled: '启用自动淘汰',
    lifecycleDryRun: '仅试跑（只统计不落库）',
    catalogStaleDays: '目录失效判定天数',
    maxProbeFailures: '实例连续失联次数上限',
    idleWarnDays: '零调用告警天数',
    idleRetireDays: '零调用下架天数',
    minSuccessSample: '成功率最小样本',
    minSuccessRate: '成功率门槛（0-1）',
    usageWarmupDays: '统计观察期（天）',
    toolLifecycleHint:
      '下架天数必须大于告警天数；系统级与平台级工具可自动下架，用户私有工具只告警。统计未满观察期时全部只告警。',
    mcpRegistryEnabled: '启用官方 MCP Registry',
    smitheryEnabled: '启用 Smithery 目录（参考用）',
    syncPageLimit: '单次同步页数上限',
    toolCatalogHint:
      '目录只存元数据，不安装、不连接第三方服务；安装必须经工具获取提案审批。',
    assistantFallbackTier: '主模型未绑定时的兜底档位',
    tierLight: '1 档 · 轻量省钱',
    tierStandard: '2 档 · 标准',
    tierStrong: '3 档 · 强模型',
    toolAwarenessEnabled: '向模型披露工具清单',
    toolAwarenessMaxTools: '工具清单初始行数（软预算）',
    toolAwarenessExpandFactor: '超出时自动扩展倍数',
    toolAwarenessHardCeiling: '安全上限（仅防撑爆上下文）',
    toolAwarenessDescChars: '每个工具用途的字数上限',
    modelRoutingHint:
      '主模型优先取「公共 AI 配置」里绑定的模型；未绑定时才按这里的兜底档位选。工具清单是**软预算**：超出初始行数会自动扩展到「初始 × 倍数」，只有超过安全上限才按整域摘要降级（不会把一个域切一半），因此初始值偏小也不会丢工具。建议初始 80–150 行、倍数 3、上限 400。',
    apiOrigin: '连接地址（API 服务器）',
    apiOriginPlaceholder: '如 http://127.0.0.1 或 https://your-domain.com',
    updateFeedUrl: '更新包地址',
    updateFeedUrlPlaceholder: '如 https://openllm.cloud/desktop-updates',
    updateFeedUrlHint:
      '打包产物（*.exe、latest.yml、*.blockmap）的托管目录；留空表示不启用自动更新。',
    updateEnabled: '向客户端推送更新',
    updateEnabledHint:
      '开启后客户端会检查新版本、弹窗展示更新历程并自动下载安装；关闭后客户端静默跳过检查。',
    checkUpdate: '检查更新',
    updateLatestVersion: '上游最新版本：{version}',
    updatePublishedAt: '发布时间：{date}',
    updateNotes: '更新内容',
    updateNotesEmpty: '该版本未填写更新说明',
    updateNoVersion: '上游未发现可用版本',
    updateCheckFailed: '检查更新失败，请确认更新包地址可访问',
    voiceEnabled: '启用实时语音',
    voiceProvider: '语音链路',
    voiceProviderPipeline: '串联管线（VAD + 识别 + Agent + 合成）',
    voiceProviderDoubao: '豆包端到端实时语音（全双工）',
    voiceApiKey: '语音控制台 API Key',
    voiceApiKeyConfigured: '已配置（留空保持不变）',
    voiceApiKeyPlaceholder: '粘贴语音控制台 API Key',
    voiceApiKeyClear: '清除已保存的 API Key',
    voiceSpeaker: '音色 ID',
    voiceModelVersion: '豆包实时语音版本',
    voiceModelScV2: 'SC2.0 · 角色扮演（推荐，支持角色音色）',
    voiceModelOV2: 'O2.0 · 通用（精品音色）',
    voiceBotName: '语音助手名称',
    voiceSystemRole: '人设设定（System Prompt）',
    voiceSpeakingStyle: '说话风格',
    voiceStrictAudit: '严格内容审核',
    voiceHint:
      '音色 ID 示例：saturn_zh_female_keainvsheng_tob（年轻少女）、ICL_zh_female_wenrouwenya_tob（温柔文雅）。音频全程 16kHz 上行、24kHz PCM 下行（浏览器内实时播放），断线会在下一帧自动重连。',
    voiceSave: '保存语音配置',
  },
}
