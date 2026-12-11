const { contextBridge, ipcRenderer } = require('electron')

let desktopConfig = null
try {
  const syncResult = ipcRenderer.sendSync('desktop:get-config-sync')
  if (syncResult && typeof syncResult === 'object') {
    desktopConfig = syncResult
  }
} catch {
  desktopConfig = null
}
contextBridge.exposeInMainWorld('__DESKTOP_CONFIG__', desktopConfig)

contextBridge.exposeInMainWorld('yujianwoDesktop', {
  workersStatus: () => ipcRenderer.invoke('workers:status'),
  recycleList: (payload) => ipcRenderer.invoke('recycle:list', payload),
  recycleRestore: (payload) => ipcRenderer.invoke('recycle:restore', payload),
  browserAction: (payload) => ipcRenderer.invoke('browser:action', payload),
  computerControl: (payload) => ipcRenderer.invoke('computer:control', payload),
  wakeStatus: () => ipcRenderer.invoke('wake:status'),
  cuaStatus: () => ipcRenderer.invoke('cua:status'),
  /** 开启唤醒词（可带自定义唤醒词；默认「小钰小钰」）。返回最新状态。 */
  wakeEnable: (keyword) => ipcRenderer.invoke('wake:enable', { keyword }),
  wakeDisable: () => ipcRenderer.invoke('wake:disable'),
  /** 只改唤醒词（不改变开关状态）；运行中会重启监听。 */
  wakeConfigure: (keyword) => ipcRenderer.invoke('wake:configure', { keyword }),
  /** 探测唤醒就绪（引擎/模型/依赖缺失原因），供设置页显示「未就绪」原因。 */
  wakeProbe: () => ipcRenderer.invoke('wake:probe'),
  /** 声纹：本机提取向量（录入）/ 缓存云端向量 / 清除 / 试比对 */
  voiceprintStatus: () => ipcRenderer.invoke('voiceprint:status'),
  voiceprintEnroll: (wav) => ipcRenderer.invoke('voiceprint:enroll', { wav }),
  voiceprintCache: (embedding) => ipcRenderer.invoke('voiceprint:cache', { embedding }),
  voiceprintClearLocal: () => ipcRenderer.invoke('voiceprint:clear-local'),
  voiceprintVerify: (wav) => ipcRenderer.invoke('voiceprint:verify', { wav }),
  /** 唤醒事件：渲染层据此启动实时语音（组件与完整面板都会收到）。 */
  onWake: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('desktop:wake', listener)
    return () => ipcRenderer.removeListener('desktop:wake', listener)
  },
  openExternal: (url) => ipcRenderer.invoke('shell:openExternal', url),
  /**
   * 取用户选中文件的真实本地路径（桌面端附件就地解析用；浏览器端无此方法）。
   * 调用方需判空：为空表示走普通上传链路。
   */
  getPathForFile: (file) => ipcRenderer.invoke('desktop:get-path-for-file', file),
  /**
   * 保存网络文件到本机（下载附件）：主进程弹系统「另存为」，流式写盘。
   * 返回 { ok, path?, cancelled?, error? }；进度经 onSaveProgress 推送。
   */
  saveFile: (payload) => ipcRenderer.invoke('desktop:save-file', payload),
  onSaveProgress: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('desktop:save-progress', listener)
    return () => ipcRenderer.removeListener('desktop:save-progress', listener)
  },
  /**
   * 电脑接管（按需降级 + 幽灵光标，2026-12-10）。
   *
   * 开关只决定「允不允许 Agent 在后台控制做不到时自动降级到前台 GUI」；
   * 覆盖层不由开关控制——它在前台动作开始时自动出现、操作结束空闲 4s 自动消失。
   * 覆盖层自己走独立的 computer-overlay-preload.js（最小暴露面）。
   */
  computerForeground: {
    get: () => ipcRenderer.invoke('computer:foreground-get'),
    set: (mode) => ipcRenderer.invoke('computer:foreground-set', mode),
    /** 立即停止当前前台操作（结束 GUI 会话并收掉覆盖层） */
    stop: () => ipcRenderer.invoke('computer:gui-stop'),
    onStateChange: (callback) => {
      if (typeof callback !== 'function') return () => {}
      const listener = (_event, payload) => callback(payload)
      ipcRenderer.on('computer:foreground-state', listener)
      return () => ipcRenderer.removeListener('computer:foreground-state', listener)
    },
  },
  onDesktopConfigChanged: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, config) => callback(config)
    ipcRenderer.on('desktop:config-changed', listener)
    return () => ipcRenderer.removeListener('desktop:config-changed', listener)
  },
  getDesktopConfig: () => ipcRenderer.invoke('desktop:get-config'),
  getCredential: () => ipcRenderer.invoke('desktop:get-credential'),
  setCredential: (token) => ipcRenderer.invoke('desktop:set-credential', token),
  clearCredential: () => ipcRenderer.invoke('desktop:clear-credential'),
  registerDevice: () => ipcRenderer.invoke('desktop:register-device'),
  // 目录选择器（创建本机知识库时选存储目录）
  pickDirectory: () => ipcRenderer.invoke('desktop:pick-directory'),
  // 本机文件中心/本机知识库：文件真实路径、目录浏览、本地复制与打开
  pickFiles: () => ipcRenderer.invoke('desktop:pick-files'),
  listLocalFiles: (payload) => ipcRenderer.invoke('desktop:list-local-files', payload),
  copyLocalFile: (payload) => ipcRenderer.invoke('desktop:copy-local-file', payload),
  copyLocalKbFile: (payload) => ipcRenderer.invoke('desktop:copy-local-kb-file', payload),
  openLocalPath: (payload) => ipcRenderer.invoke('desktop:open-local-path', payload),
  revealLocalPath: (payload) => ipcRenderer.invoke('desktop:reveal-local-path', payload),
  deleteLocalPath: (payload) => ipcRenderer.invoke('desktop:delete-local-path', payload),
  // 平台登录态（小红书等）：扫码窗口采集 → 服务端加密存储；后续任务带登录态执行
  // wait=false：打开即返回，调用方改为轮询登录态/二维码（对话内动作卡用）
  platformLogin: (platform, options) =>
    ipcRenderer.invoke('platform:login', { platform, wait: !(options && options.wait === false) }),
  platformLogout: (platform) => ipcRenderer.invoke('platform:logout', { platform }),
  platformSessions: () => ipcRenderer.invoke('platform:list'),
  // 登录终态推送（登录成功 / 用户关闭窗口）：轮询看不到「窗口已关闭」这个终态
  onPlatformLoginResult: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('platform:login-result', listener)
    return () => ipcRenderer.removeListener('platform:login-result', listener)
  },
  getWorkerVersions: () => ipcRenderer.invoke('desktop:worker-versions'),
  setLaunchAtLogin: (enabled) => ipcRenderer.invoke('desktop:set-launch-at-login', enabled),
  getLaunchAtLogin: () => ipcRenderer.invoke('desktop:get-launch-at-login'),
  // PC 客户端形态（完整面板 ↔ 组件，互斥）：渲染进程只调这一组，不各自 hide/show
  getAppMode: () => ipcRenderer.invoke('app:get-mode'),
  switchAppMode: (mode) => ipcRenderer.invoke('app:switch-mode', mode),
  completeAppOnboarding: (payload) => ipcRenderer.invoke('app:complete-onboarding', payload),
  setWidgetExpanded: (expanded) => ipcRenderer.invoke('widget:set-expanded', expanded),
  /** 组件窗口置顶开关（右下角铆钉）；返回主进程落定后的状态。 */
  setWidgetPinned: (pinned) => ipcRenderer.invoke('widget:set-pinned', pinned),
  /** 组件背景填充不透明度（0=纯毛玻璃 · 1=完整底色）；返回主进程钳位后的落定值。 */
  setWidgetBackground: (value) => ipcRenderer.invoke('widget:set-background', value),
  /** 收起态状态栏悬停时临时加高窗口（0=恢复胶囊高度）。 */
  setWidgetStatusPeek: (height) => ipcRenderer.invoke('widget:set-status-peek', height),
  openInFullPanel: (target) => ipcRenderer.invoke('widget:open-in-full', target),
  onAppModeChanged: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('app:mode-changed', listener)
    return () => ipcRenderer.removeListener('app:mode-changed', listener)
  },
  onReplayTutorial: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = () => callback()
    ipcRenderer.on('app:replay-tutorial', listener)
    return () => ipcRenderer.removeListener('app:replay-tutorial', listener)
  },
  onNavigate: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('app:navigate', listener)
    return () => ipcRenderer.removeListener('app:navigate', listener)
  },
  checkForUpdates: () => ipcRenderer.invoke('desktop:check-for-updates'),
  quitAndInstall: () => ipcRenderer.invoke('desktop:quit-and-install'),
  onUpdateStatus: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, payload) => callback(payload)
    ipcRenderer.on('desktop:update-status', listener)
    return () => ipcRenderer.removeListener('desktop:update-status', listener)
  },
})

contextBridge.exposeInMainWorld('yujianwoClipboard', {
  // file:// 加载的窗口不是安全上下文，navigator.clipboard 会被拒绝；
  // 统一走主进程 Electron clipboard（2026-11-22 实测：组件里复制按钮点了没反应）。
  writeText: (text) => ipcRenderer.invoke('clipboard:write', String(text ?? '')),
  readText: () => ipcRenderer.invoke('clipboard:read'),
})

// 自绘标题栏窗口控制（titleBarStyle:hidden，无系统 overlay；按钮由 renderer 画成胶囊）
contextBridge.exposeInMainWorld('windowControls', {
  minimize: () => ipcRenderer.send('window:minimize'),
  toggleMaximize: () => ipcRenderer.send('window:toggle-maximize'),
  close: () => ipcRenderer.send('window:close'),
  isMaximized: () => ipcRenderer.invoke('window:is-maximized'),
  onMaximizedChanged: (callback) => {
    if (typeof callback !== 'function') return () => {}
    const listener = (_event, isMaximized) => callback(isMaximized)
    ipcRenderer.on('window:maximized-changed', listener)
    return () => ipcRenderer.removeListener('window:maximized-changed', listener)
  },
})
