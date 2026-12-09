export default {
  title: 'Global Control Config',
  description:
    'Centralized management of platform-wide behavior: model runtime fallback, external media fetching, conversation checkpoints, approval suspend & resume, skill catalog sync, image request policy, vision fallback model, routing confidence gating, and desktop client connection and update pushing.',
  loadFailed: 'Failed to load global control config',
  saved: 'Global control config saved',
  saveFailed: 'Failed to save global control config',
  save: 'Save All Config',
  nav: {
    groups: {
      overview: 'Overview',
      execution: 'Chat & Execution',
      model: 'Models & Routing',
      media: 'Media & Voice',
      tools: 'Tools & Skills',
      system: 'System & Client',
    },
    searchPlaceholder: 'Search settings (title / keyword)',
    searching: 'Search results: {count}',
    noResults: 'No matching settings — try another keyword',
  },
  sections: {
    runtimeFallback: {
      title: 'Model Runtime Fallback',
      description: 'Controls automatic retry behavior when model requests fail.',
    },
    mediaFetch: {
      title: 'External Media Fetching',
      description: 'Controls fetching external images and other media in conversations, plus the estimated size cap when none is reported.',
    },
    agentCheckpoint: {
      title: 'Conversation Checkpoint',
      description: 'Controls whether conversation-level checkpoints are enabled for saving and restoring conversation state.',
    },
    approvalSuspendResume: {
      title: 'Approval Suspend & Resume',
      description:
        'When enabled, a high-risk tool that waits past a short grace period suspends the turn (releasing execution resources) and the agent resumes automatically after you confirm in the Approval Center; when disabled, the original blocking wait is kept.',
    },
    skillCatalogSync: {
      title: 'Skill Catalog Sync',
      description: 'Controls whether the skill catalog is auto-synced to the knowledge base on startup.',
    },
    imageRequestPolicy: {
      title: 'Image Request Policy',
      description: 'Controls how image generation requests are handled when the bound model is unavailable.',
    },
    visionFallback: {
      title: 'Vision Fallback Model',
      description: 'Sets the fallback model for vision understanding, used when the primary model is unavailable.',
    },
    modelKeyPool: {
      title: 'Model key pool',
      description: 'Controls the circuit-breaker threshold and cooldown recovery for model keys.',
    },
    routingConfidence: {
      title: 'Routing Confidence Gating',
      description:
        'Falls back to a conservative path when LLM routing/classification confidence is below the threshold (task classification falls back to keyword decision; intent recognition falls back to the default intent).',
    },
    runtimeLimits: {
      title: 'Runtime Limits & Scheduling',
      description:
        'Agent event-listen timeout, approval wait window and redirect validity, stale scheduled-run threshold, and the scheduling timezone (cron is interpreted in it).',
    },
    contextCompression: {
      title: 'Tool Result Compression',
      description:
        "Compression applied before long tool results enter the conversation context: oversized JSON arrays are sampled structurally, logs are folded by template, and overlong text is head/tail truncated. Prevents the context from being blown up by large results. Enabled by default.",
    },
    homeRouting: {
      title: 'Home session routing',
      description:
        'Decides whether a home-screen message continues an old session or starts a new one. Precision first: ask the user when unsure; plain new topics pay no extra latency.',
    },
    contextBudget: {
      title: 'Session Context Governance',
      description:
        'Segment compaction buffer, number of recent tool-result groups kept, checkpoint retention, and request-level snapshot slimming/deletion days. Long-session performance is controlled here.',
    },
    modelRouting: {
      title: 'Model routing & tool disclosure',
      description: 'Fallback tier for the main model and the tool catalog budget shown to the model',
    },
    toolSelector: {
      title: 'Tool Selector (Vector Recall)',
      description:
        "Before the LLM picks tools, vector similarity narrows the candidate set to a configured size; fewer candidates make the model choose more accurately and cheaply. Enabled by default; falls back to the full candidate set when embeddings are unavailable.",
    },
    recycleBin: {
      title: 'Recycle Bin Capacity',
      description:
        'Account-level recycle bin cap with oldest-first auto-purge. When the cap is reached, the oldest items are destroyed first to make room; an item that exceeds the cap by itself is permanently deleted immediately.',
    },
    toolLifecycle: {
      title: 'Tool Lifecycle Retirement',
      description:
        'Daily sweep thresholds for stale catalog entries, repeatedly unreachable MCP instances, long-idle tools and low success rates. Until usage data reaches the warmup period, the sweep only warns.',
    },
    toolCatalog: {
      title: 'External Tool Catalog Sources',
      description:
        'Sources synced hourly. The official Registry explicitly allows downstream aggregation; Smithery terms are unconfirmed and its entries are reference-only, so it is disabled by default.',
    },
    agentWorkspace: {
      title: 'Member always-on workspace',
      description:
        'A headless Linux workspace per member with a persistent filesystem (no GUI). Tasks keep running after the user closes their laptop, and files survive across days. Keep disabled until a worker host is registered.',
    },

    realtimeVoice: {
      title: 'Realtime Voice',
      description:
        'Voice conversation path: the pipeline (VAD → ASR → Agent → TTS) or Doubao end-to-end realtime voice (full-duplex with barge-in). The API key is write-only; after saving only "configured" is shown.',
    },
    desktopClient: {
      title: 'Desktop Client',
      description:
        'Sets the desktop client API server address, update pushing, and web download entries (desktop installer / Android APK).',
    },
    siteFiling: {
      title: 'Site Filing',
      description:
        'ICP filing and public security filing shown on every first-screen footer (user login, mobile, admin login, home). Prefix and number are separate; clear the number to hide that filing.',
    },
  },
  fields: {
    enabled: 'Enabled',
    icpLabel: 'ICP filing prefix',
    icpLabelPlaceholder: 'e.g. 赣ICP备',
    icpNumber: 'ICP filing number',
    icpNumberPlaceholder: 'e.g. 2024039481 (number only, without the trailing 号)',
    icpSequence: 'ICP sequence suffix (optional)',
    icpSequencePlaceholder: 'e.g. -5 (5th site under this entity); leave empty if none',
    icpUrl: 'ICP filing lookup URL',
    icpUrlPlaceholder: 'e.g. https://beian.miit.gov.cn',
    publicSecurityLabel: 'Public security filing prefix',
    publicSecurityLabelPlaceholder: 'e.g. 桂公网安备',
    publicSecurityNumber: 'Public security filing number',
    publicSecurityNumberPlaceholder: 'e.g. 45010202000868 (number only)',
    publicSecurityUrl: 'Public security filing lookup URL',
    publicSecurityUrlPlaceholder:
      'e.g. http://www.beian.gov.cn/portal/registerSystemInfo?recordcode=…',
    siteFilingHint:
      'Applies to every first-screen footer (user login, mobile, admin login, home) on next load. ' +
      'The number allows 4-32 digits/letters; the sequence looks like -5; URLs must start with http(s)://. ' +
      'Rendered as 赣ICP备2024039481号-5 / 赣公网安备36050202000674号.',
    approvalSuspendResumeHint:
      'Recommended together with Conversation Checkpoint (resume without replaying completed tools). A turn suspends after at most 30 seconds of waiting for confirmation.',
    retryAttempts: 'Retry attempts',
    retryAttemptsHint: 'Times to retry failed model requests. Default: 5. Must be greater than 0.',
    retryAttemptsInvalid: 'Retry attempts must be greater than 0',
    maxBytesMb: 'Media size cap (MB)',
    maxBytesMbHint: 'Estimated media size limit when the source reports none. Default: 512 MB. Must be greater than 0.',
    maxBytesMbInvalid: 'Media size cap must be greater than 0',
    policy: 'Request Policy',
    policyHint: 'strict: use the bound model only; auto_upgrade: automatically upgrade to a higher tier model when the bound model is unavailable.',
    policyStrict: 'Strict (strict)',
    policyAutoUpgrade: 'Auto Upgrade (auto_upgrade)',
    provider: 'Provider',
    providerPlaceholder: 'e.g. openai',
    model: 'Model',
    modelPlaceholder: 'e.g. gpt-4o',
    failureThreshold: 'Failure threshold (times)',
    failureThresholdHint: 'A key is tripped after this many consecutive failures. Default 3, must be greater than 0.',
    failureThresholdInvalid: 'Failure threshold must be greater than 0',
    cooldownSeconds: 'Cooldown recovery (seconds)',
    cooldownSecondsHint: 'A tripped key recovers automatically after this duration. Default 300 seconds.',
    taskClassificationMinConfidence: 'Task classification minimum confidence',
    intentRecognitionMinConfidence: 'Intent recognition minimum confidence',
    routingConfidenceHint:
      'Range 0~1; 0 disables gating (keeps existing behavior). LLM results below the threshold are no longer trusted and fall back to the conservative path.',
    routingConfidenceInvalid: 'Confidence threshold must be between 0 and 1',
    agentListenTimeoutSeconds: 'Agent listen timeout (seconds)',
    agentMaxIterations: 'Max steps per turn',
    agentMaxIterationsLimit: 'Adjustable cap (steps)',
    agentMaxIterationsInvalid: 'Max steps per turn cannot exceed the adjustable cap',
    agentHardRuntimeSeconds: 'Absolute hard cap (seconds; 0 = none)',
    agentStallWarningSeconds: 'No-progress warning threshold (seconds)',
    autoResumeLostSubtasks: 'Auto-resume interrupted sub-tasks after a restart',
    toolConfirmationWaitSeconds: 'Approval wait window (seconds)',
    midturnRedirectTtlSeconds: 'Redirect message TTL (seconds)',
    scheduleStaleRunHours: 'Stale run threshold (hours)',
    deviceBackgroundMaxTimeoutSeconds: 'Device background task limit (seconds)',
    deviceBackgroundMaxTimeoutSecondsHint: 'Max runtime for one long device task (video breakdown / render / batch); default 14400 (4h), takes effect immediately',
    deviceBackgroundSoftBudgetSeconds: 'Device background soft budget (seconds)',
    deviceBackgroundSoftBudgetSecondsHint: 'After this, the card only shows "running longer than expected"; the task keeps running. Default 1800 (30 min)',
    deviceDefragMaxTimeoutSeconds: 'Disk defrag limit (seconds)',
    deviceDefragMaxTimeoutSecondsHint: 'Full-disk defrag on large HDDs can take hours; default 14400 (4h), can be raised',
    deviceMoverTimeoutSeconds: 'App mover limit (seconds)',
    deviceMoverTimeoutSecondsHint: 'Moving millions of small files can exceed the default; default 7200 (2h), max 14400',

    appTimezone: 'Scheduling timezone',
    appTimezonePlaceholder: 'e.g. Asia/Shanghai',
    runtimeLimitsHint:
      'Max steps per turn caps how many tool rounds one task may run (default 60); the administrator decides the adjustable cap and actual steps are clamped to it. Max runtime per turn force-stops stuck tasks by wall clock (default 1800 seconds). The approval wait window doubles as the validity of in-execution redirect messages; the stale-run threshold marks scheduled runs still running beyond it as failed.',
    runtimeLimitInvalid: 'Runtime limits must be numbers greater than 0',
    appTimezoneInvalid: 'Timezone must be an IANA name containing a slash, e.g. Asia/Shanghai',
    minChars: 'Min chars to trigger compression',
    minTokens: 'Min tokens to trigger compression',
    maxItems: 'Array sample item cap',
    maxLogLines: 'Log template line cap',
    contextCompressionHint:
      'Compression runs only when content exceeds both the char and token thresholds; error lines and statistics are preserved, which keeps more information than dropping content outright. When off, long tool results enter the context as-is.',
    contextCompressionInvalid: 'Compression thresholds must be numbers greater than 0',
    compactBufferTokens: 'Compaction buffer (tokens)',
    segmentCloseMaxMessages: 'Segment close: message threshold (0 = off)',
    segmentCloseMaxTokens: 'Segment close: token threshold (0 = off)',
    segmentCloseMaxAgeHours: 'Segment close: idle hours (0 = off)',
    segmentRecallScan: 'Segments scanned for recall',
    summaryMaxChars: 'Max characters per segment summary',
    rotationEnabled: 'Enable automatic conversation rotation',
    rotationMaxTurns: 'Rotation: turn threshold (0 = off)',
    rotationIdleHours: 'Rotation: idle hours (0 = off)',
    microcompactKeepRecentGroups: 'Recent tool-result groups to keep',
    checkpointTtlMinutes: 'Checkpoint retention (minutes)',
    agentThoughtPromptDays: 'Thought prompt slimming days',
    agentThoughtDays: 'Thought record deletion days',
    contextBudgetHint:
      'A segment can close on any of: message count, tokens, or idle hours (0 disables that condition). A larger recall scan makes earlier content easier to retrieve. Automatic rotation hands off the fact ledger, latest summary and device binding to the new conversation without the user noticing. Thought prompts are slimmed to empty first, then deleted after the retention period.',
    contextBudgetInvalid: 'Context governance values must be integers greater than 0',
    contextBudgetZeroInvalid: 'Segment/rotation thresholds must be integers greater than or equal to 0',
    routeConfidenceThreshold: 'Auto-resume confidence threshold (0-1)',
    routeLlmTimeoutMs: 'Judge timeout (ms)',
    routeMaxCandidates: 'Max candidate sessions',
    routeThresholdInvalid: 'Home routing confidence threshold must be between 0 and 1',
    homeRoutingInvalid: 'Home routing timeout and candidate count must be integers greater than 0',
    homeRoutingHint:
      'Only reference phrases (last time / earlier / continue...) trigger retrieval and judging. If the routing model is unbound or times out, the user is asked to pick a candidate instead of silently jumping.',
    vectorRecallEnabled: 'Enable vector recall',
    vectorTopK: 'Candidate cap after narrowing (top-k)',
    vectorRecallHint:
      'Applies only when the LLM semantic selection runs (keyword hits cost nothing extra). If a wanted tool is missed, increase top-k or disable this channel.',
    vectorTopKInvalid: 'The candidate cap must be greater than 0',
    autoPurgeEnabled: 'Enable auto-purge',
    accountCapPercent: 'Cap as % of total quota',
    accountCapMaxGb: 'Per-account cap ceiling (GB)',
    accountCapMinGb: 'Per-account cap floor (GB)',
    recycleBinHint:
      'Cap = min(total quota × percent, ceiling), and never below the floor. Only cloud content deleted by the user or an Agent counts; local files are excluded. When auto-purge is off, usage is recorded but nothing is deleted automatically.',
    recycleBinInvalid: 'Recycle bin cap values must be greater than 0',
    recycleBinRangeInvalid: 'The ceiling must not be lower than the floor',
    lifecycleEnabled: 'Enable automatic retirement',
    lifecycleDryRun: 'Dry run only (count, no writes)',
    catalogStaleDays: 'Catalog stale days',
    maxProbeFailures: 'Max consecutive probe failures',
    idleWarnDays: 'Idle warning days',
    idleRetireDays: 'Idle retirement days',
    minSuccessSample: 'Minimum success sample',
    minSuccessRate: 'Minimum success rate (0-1)',
    usageWarmupDays: 'Usage warmup days',
    toolLifecycleHint:
      'Retirement days must exceed warning days. System/platform tools may be retired automatically; user-owned tools are only warned. Until the warmup period completes, the sweep only warns.',
    mcpRegistryEnabled: 'Enable official MCP Registry',
    smitheryEnabled: 'Enable Smithery catalog (reference only)',
    syncPageLimit: 'Max pages per sync',
    toolCatalogHint:
      'The catalog stores metadata only: it never installs or connects to third parties. Installation always goes through tool acquisition proposal approval.',
    agentWorkspaceEnabled: 'Enable member workspaces',
    agentWorkspaceMembersOnly: 'Members only',
    agentWorkspaceVcpu: 'vCPU per workspace',
    agentWorkspaceMemMb: 'Memory per workspace (MB)',
    agentWorkspaceDiskGb: 'Disk per workspace (GB)',
    agentWorkspaceIdleStop: 'Idle sleep (minutes)',
    agentWorkspaceDormantDestroy: 'Dormant reclaim (days)',
    agentWorkspaceHint:
      'Limits apply per member container, not per host. Idle sleep keeps files (wake in about a second); dormant reclaim removes the container but keeps the volume so members can restore it. Register and probe hosts on the Member hosts page; with no healthy host the tool reports capacity full instead of overloading a machine.',
    assistantFallbackTier: 'Fallback tier when no main model is bound',
    tierLight: 'Tier 1 · lightweight',
    tierStandard: 'Tier 2 · standard',
    tierStrong: 'Tier 3 · strong',
    toolAwarenessEnabled: 'Disclose the tool catalog to the model',
    toolAwarenessMaxTools: 'Initial catalog lines (soft budget)',
    toolAwarenessExpandFactor: 'Auto-expand factor when exceeded',
    toolAwarenessHardCeiling: 'Safety ceiling (context protection only)',
    toolAwarenessDescChars: 'Max description characters per tool',
    modelRoutingHint:
      'The main model uses the binding from Public AI Features when present; this fallback tier applies only when unbound. The catalog is a **soft budget**: when it exceeds the initial line count it auto-expands up to initial × factor, and only beyond the safety ceiling does it degrade to per-domain summaries (a domain is never cut in half), so an initially small value loses nothing. Recommended: 80–150 lines, factor 3, ceiling 400.',
    apiOrigin: 'Connection Address (API Server)',
    apiOriginPlaceholder: 'e.g. http://127.0.0.1 or https://your-domain.com',
    updateFeedUrl: 'Update package address',
    updateFeedUrlPlaceholder: 'e.g. https://openllm.cloud/desktop-updates',
    updateFeedUrlHint:
      'Directory hosting the build artifacts (*.exe, latest.yml, *.blockmap). Leave empty to disable auto-update.',
    updateEnabled: 'Push updates to clients',
    updateEnabledHint:
      'When on, clients check for new versions, show release notes in a dialog, and download/install automatically. When off, clients skip the check silently.',
    downloadSectionTitle: 'Client download entries',
    downloadEnabled: 'Show download entries on the web',
    desktopDownloadUrl: 'Desktop installer direct URL',
    desktopDownloadUrlPlaceholder: 'Leave empty to resolve from latest.yml in the update feed',
    desktopVersion: 'Desktop version (optional)',
    androidDownloadUrl: 'Android APK direct URL',
    androidDownloadUrlPlaceholder: 'Leave empty to hide the Android download',
    androidVersion: 'Android version (optional)',
    versionPlaceholder: 'e.g. 0.1.51',
    downloadHint:
      'Download entries appear on the login page, user/admin sidebars, and mobile H5. Platforms without a URL are hidden. When the desktop URL is empty, the backend reads latest.yml from the update feed (5-minute cache).',
    appUpdateSectionTitle: 'App update channel (independent of desktop)',
    appUpdateEnabled: 'Push updates to the app',
    appUpdateFeedUrl: 'App release directory',
    appUpdateFeedUrlPlaceholder: 'https://…/app/releases/android (needs latest.json inside)',
    releaseNotes: 'Release notes (optional)',
    releaseNotesPlaceholder: 'Shown in the app update prompt, e.g. Fixed occasional scan failures',
    appUpdateHint:
      'App and desktop update independently: turning this off only stops app updates. The release directory must contain latest.json (version/path/size/sha256/notes).',
    iconSectionTitle: 'Client icons (per-platform)',
    desktopIconUrl: 'Desktop icon URL (optional)',
    appIconUrl: 'App icon URL (optional)',
    iconUrlPlaceholder: 'Leave empty to use the built-in icon',
    iconHint:
      'Icons are decoupled from installers: changing an icon here does not require rebuilding. The Android launcher icon still ships inside the APK.',
    checkUpdate: 'Check for updates',
    updateLatestVersion: 'Latest upstream version: {version}',
    updatePublishedAt: 'Published at: {date}',
    updateNotes: "What's new",
    updateNotesEmpty: 'This version has no release notes.',
    updateNoVersion: 'No version found upstream',
    updateCheckFailed: 'Check failed. Verify the update package address is reachable.',
    voiceEnabled: 'Enable realtime voice',
    voiceProvider: 'Voice path',
    voiceProviderPipeline: 'Pipeline (VAD + ASR + Agent + TTS)',
    voiceProviderDoubao: 'Doubao end-to-end realtime voice (full-duplex)',
    voiceApiKey: 'Speech console API key',
    voiceApiKeyConfigured: 'Configured (leave empty to keep)',
    voiceApiKeyPlaceholder: 'Paste the speech console API key',
    voiceApiKeyClear: 'Clear the saved API key',
    voiceSpeaker: 'Speaker ID',
    voiceModelVersion: 'Doubao realtime model version',
    voiceModelScV2: 'SC2.0 · role-play (recommended, supports character voices)',
    voiceModelOV2: 'O2.0 · general (premium voices)',
    voiceBotName: 'Assistant name',
    voiceSystemRole: 'Persona (system prompt)',
    voiceSpeakingStyle: 'Speaking style',
    voiceStrictAudit: 'Strict content moderation',
    voiceHint:
      'Speaker examples: saturn_zh_female_keainvseng_tob (young girl), ICL_zh_female_wenrouwenya_tob (gentle and refined). Audio is 16 kHz uplink and 24 kHz PCM downlink played in the browser; a dropped connection reconnects on the next audio frame.',
    voicePersonaHint:
      'System role and speaking style only affect casual chat on the Doubao end-to-end voice path; they do not read the system prompt library or system knowledge base. Task requests are handed off to the Agent (with the full system prompt and knowledge base). Keep this persona in sync with the one in the system knowledge base if you want voice and text to feel like the same person.',
    voicePreview: 'Preview voice',
    voicePreviewFailed: 'Voice preview failed',
    voiceSave: 'Save voice settings',
  },
}
