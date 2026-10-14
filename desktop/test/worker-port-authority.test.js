const { test } = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const path = require('node:path')

// worker 端口卫生守卫（2026-10-13 实测缺陷：残留 worker 占住首选端口时，
// 本地 IPC 读 env/默认值会打到**别的实例的孤儿 worker**（旧 token）→ 全部 401，
// 而云端经桥调用却正常，用户侧表现为「本机能力时好时坏」）。
// main.js 依赖 electron 无法直接 require，这里对源码做接线断言。

const source = fs.readFileSync(path.join(__dirname, '..', 'main.js'), 'utf-8')

test('本地 IPC 的 worker 端口读 workerPorts，不读 env/默认值', () => {
  for (const legacy of [
    "process.env.OS_AUTOMATION_PORT || '8765'",
    "process.env.BROWSER_AUTOMATION_PORT || '8766'",
    "process.env.COMPUTER_CONTROL_PORT || '8767'",
  ]) {
    assert.ok(
      !source.includes(legacy),
      `main.js 仍有旧写法「${legacy}」——本地 IPC 必须读本次运行实际端口 workerPorts`,
    )
  }
  for (const portRef of ['workerPorts.os', 'workerPorts.browser', 'workerPorts.computer']) {
    assert.ok(source.includes(portRef), `main.js 缺少 ${portRef} 引用`)
  }
})

test('workerPorts 由探测结果赋值（单一权威）', () => {
  for (const assignment of [
    'workerPorts.os = osPort',
    'workerPorts.browser = browserPort',
    'workerPorts.computer = computerPort',
    'workerPorts.render = renderPort',
  ]) {
    assert.ok(source.includes(assignment), `main.js 缺少端口赋值：${assignment}`)
  }
})

test('设备心跳对瞬时失败安排快速重试（timeout/network_error）', () => {
  assert.ok(source.includes('DEVICE_HEARTBEAT_RETRY_MS'), 'main.js 缺少快速重试间隔常量')
  assert.ok(source.includes('scheduleDeviceHeartbeatRetry'), 'main.js 缺少快速重试调度')
  assert.ok(
    source.includes("new Set(['timeout', 'network_error'])"),
    '快速重试必须只覆盖瞬时原因（401/无凭证重试无意义）',
  )
})

test('设备注册由桥绑定成功驱动（不得早于 listen 回调）', () => {
  // 历史缺陷（2026-10-14 实测）：注册用 setImmediate 触发，早于 listen 回调 →
  // 被 bridge_not_bound 守卫静默拦下且无重试 → 服务端一直持有上一轮旧 bridge token，
  // 本机能力整条不可用。注册必须写在 listen 回调内。
  const listenIndex = source.indexOf("bridgeServer.listen(")
  const registerIndex = source.indexOf("void registerThisDevice()", listenIndex)
  assert.ok(listenIndex > -1, 'main.js 找不到 bridgeServer.listen')
  assert.ok(registerIndex > listenIndex, '设备注册必须位于 bridgeServer.listen 之后')
  const listenBlock = source.slice(listenIndex, source.indexOf("})", registerIndex))
  assert.ok(
    listenBlock.includes('bridgeBound = true'),
    '注册必须与 bridgeBound = true 同在 listen 回调内（绑定成功才注册）',
  )
  assert.ok(
    !source.includes('setImmediate(() => {\n    void registerThisDevice()'),
    '不得保留早于 listen 回调的 setImmediate 注册触发',
  )
})

test('平台登录接线：IPC + preload 暴露 + 持久分区（缺一即断链）', () => {
  // 只写逻辑不接线是本仓库的高发失效模式：登录窗口能力必须能从 renderer 触发、
  // 且分区名必须走 resolvePlatformPartition（persist: 前缀，否则重启后登录态丢失）。
  const preload = fs.readFileSync(path.join(__dirname, '..', 'preload.js'), 'utf-8')
  assert.ok(source.includes("ipcMain.handle('platform:login'"), 'main.js 缺少 platform:login IPC')
  assert.ok(source.includes("ipcMain.handle('platform:logout'"), 'main.js 缺少 platform:logout IPC')
  assert.ok(source.includes('openPlatformLoginWindow'), 'main.js 未接 openPlatformLoginWindow')
  assert.ok(source.includes('clearPlatformSession'), 'main.js 未接 clearPlatformSession')
  assert.ok(
    source.includes("partition,") || source.includes('partition:'),
    '登录窗口必须绑定持久分区（否则登录态不落盘、无法复用）',
  )
  assert.ok(preload.includes('platformLogin:'), 'preload.js 未暴露 platformLogin')
  assert.ok(preload.includes('platformLogout:'), 'preload.js 未暴露 platformLogout')
  assert.ok(preload.includes('platformSessions:'), 'preload.js 未暴露 platformSessions')
})
