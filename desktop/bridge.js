const http = require('http')

function createBridge(options = {}) {
  const bridgeToken = options.token || process.env.DESKTOP_BRIDGE_TOKEN || ''
  // 统一 OS worker token：所有转发到 8765 的 target 都应使用同一个 OS_AUTOMATION_TOKEN。
  // 历史缺陷（2026-11-21 实测）：main.js 只显式传了 file/recycle/snapshot/exec 的 token，
  // /system、/cleanup、/mover、/defrag 回退到主进程 env（Electron 主进程没有该 env）→
  // 转发时 Authorization 为空 → worker 401，用户侧「看下电脑状态/清垃圾」直接失败。
  const osToken = options.osToken || process.env.OS_AUTOMATION_TOKEN || ''
  const targets = options.targets || {
    '/file': {
      port: Number(options.filePort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.fileToken || osToken,
      path: '/file',
    },
    '/recycle': {
      port: Number(options.recyclePort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.recycleToken || osToken,
      path: '/recycle',
    },
    '/snapshot': {
      port: Number(options.snapshotPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.snapshotToken || osToken,
      path: '/snapshot',
    },
    '/exec': {
      port: Number(options.execPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.execToken || osToken,
      path: '/exec',
    },
    // 终端增量输出（NDJSON）：与 /exec 同一执行语义，额外边跑边回传 stdout/stderr。
    // 独立路由保证旧客户端/旧桥对未知 purpose 的兼容行为不变（旧桥会 404，工具回退 /exec）。
    '/exec_stream': {
      port: Number(options.execPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.execToken || osToken,
      path: '/exec_stream',
    },
    // 后台任务：启动即返回 task_id / 状态查询 / 终止（同一 os worker）
    '/exec_background': {
      port: Number(options.execPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.execToken || osToken,
      path: '/exec_background',
    },
    '/exec_status': {
      port: Number(options.execPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.execToken || osToken,
      path: '/exec_status',
    },
    '/exec_kill': {
      port: Number(options.execPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.execToken || osToken,
      path: '/exec_kill',
    },
    '/system': {
      port: Number(options.systemPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.systemToken || osToken,
      path: '/system',
    },
    '/cleanup': {
      port: Number(options.cleanupPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.cleanupToken || osToken,
      path: '/cleanup',
    },
    '/mover': {
      port: Number(options.moverPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.moverToken || osToken,
      path: '/mover',
    },
    '/defrag': {
      port: Number(options.defragPort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.defragToken || osToken,
      path: '/defrag',
    },
    // 按需提权（2026-12-03）：转发给普通权限 worker，由它经 ShellExecuteW "runas"
    // 拉起短命管理员子进程执行单个 purpose。与 /defrag 同端口同 token。
    '/elevate': {
      port: Number(options.elevatePort || process.env.OS_AUTOMATION_PORT || 8765),
      token: options.elevateToken || osToken,
      path: '/elevate',
    },
    '/browser': {
      port: Number(options.browserPort || process.env.BROWSER_AUTOMATION_PORT || 8766),
      token: options.browserToken || process.env.BROWSER_AUTOMATION_TOKEN || '',
      path: '/browser',
    },
    '/control': {
      port: Number(options.computerPort || process.env.COMPUTER_CONTROL_PORT || 8767),
      token: options.computerToken || process.env.COMPUTER_CONTROL_TOKEN || '',
      path: '/control',
    },
    '/render': {
      port: Number(options.renderPort || process.env.RENDER_WORKER_PORT || 8768),
      token: options.renderToken || process.env.RENDER_WORKER_TOKEN || '',
      path: '/render',
    },
    '/artifact': {
      port: Number(options.renderPort || process.env.RENDER_WORKER_PORT || 8768),
      token: options.renderToken || process.env.RENDER_WORKER_TOKEN || '',
      path: '/artifact',
    },
  }

  // 进程内处理器路由：需要 Electron 能力（登录态分区）的抓取由主进程处理，不转发 worker。
  if (typeof options.platformHandler === 'function') {
    targets['/platform'] = { handler: options.platformHandler }
  }
  // 本地知识库文件：产物落稳定目录 / 解析按需读取 / 删除移入回收站
  if (typeof options.localFileHandler === 'function') {
    targets['/localfile'] = { handler: options.localFileHandler }
  }
  // 唤醒词事件：wake worker 检测到「小钰小钰」后 POST 到这里，
  // 主进程再把当前窗口拉到前台并通知渲染层启动实时语音（2026-12-10）。
  if (typeof options.wakeHandler === 'function') {
    targets['/wake'] = { handler: options.wakeHandler }
  }
  // 电脑接管：computer worker 每执行一个动作就 POST 轨迹到这里，
  // 主进程转给覆盖层画幽灵光标（2026-12-10）。worker 是独立进程、
  // 拿不到 Electron 渲染层，所以必须经主进程中转。
  if (typeof options.computerActivityHandler === 'function') {
    targets['/computer-activity'] = { handler: options.computerActivityHandler }
  }
  // computer worker 执行前台（真实鼠标）动作前先查「是否允许降级到前台 GUI」：
  // 用户关闭了该能力就必须拒绝，不能静默抢焦点。
  if (typeof options.computerForegroundQueryHandler === 'function') {
    targets['/computer-foreground'] = { handler: options.computerForegroundQueryHandler }
  }

  return http.createServer((req, res) => {
    const target = targets[req.url && req.url.split('?')[0]]
    if (!target) {
      res.writeHead(404, { 'Content-Type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify({ ok: false, error: 'not_found' }))
      return
    }
    const auth = String(req.headers.authorization || '')
    const supplied = auth.toLowerCase().startsWith('bearer ') ? auth.slice(7).trim() : ''
    if (!bridgeToken || supplied !== bridgeToken) {
      res.writeHead(401, { 'Content-Type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify({ ok: false, error: 'unauthorized' }))
      return
    }
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', async () => {
      const body = Buffer.concat(chunks)
      // 进程内处理器：需要 Electron 能力（如带登录态分区打开平台页面）的路由由主进程直接处理，
      // 不转发给 worker——worker 是独立进程，拿不到 Electron 的 persist 分区。
      if (typeof target.handler === 'function') {
        let payload = {}
        try {
          payload = body.length ? JSON.parse(body.toString('utf-8')) : {}
        } catch (error) {
          res.writeHead(400, { 'Content-Type': 'application/json; charset=utf-8' })
          res.end(JSON.stringify({ ok: false, error: 'invalid_json' }))
          return
        }
        try {
          const result = await target.handler(payload)
          res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' })
          res.end(JSON.stringify(result == null ? { ok: true } : result))
        } catch (error) {
          res.writeHead(500, { 'Content-Type': 'application/json; charset=utf-8' })
          res.end(
            JSON.stringify({
              ok: false,
              error: error && error.message ? error.message : 'handler_failed',
            }),
          )
        }
        return
      }
      const upstream = http.request(
        {
          host: '127.0.0.1',
          port: target.port,
          path: target.path,
          method: 'POST',
          headers: {
            'Content-Type': req.headers['content-type'] || 'application/json; charset=utf-8',
            'Content-Length': body.length,
            Authorization: `Bearer ${target.token}`,
          },
        },
        (upstreamRes) => {
          // 原样转发上游 Content-Type：/exec_stream 是 NDJSON 流，不能统一标成 JSON
          res.writeHead(upstreamRes.statusCode || 500, {
            'Content-Type':
              upstreamRes.headers['content-type'] || 'application/json; charset=utf-8',
          })
          upstreamRes.pipe(res)
        },
      )
      upstream.on('error', (error) => {
        res.writeHead(502, { 'Content-Type': 'application/json; charset=utf-8' })
        res.end(JSON.stringify({ ok: false, error: `本地 worker 不可用: ${error.message}` }))
      })
      upstream.end(body)
    })
  })
}

function startBridge(options = {}) {
  const server = createBridge(options)
  const port = Number(options.port || process.env.DESKTOP_BRIDGE_PORT || 9876)
  const host = options.host || process.env.DESKTOP_BRIDGE_HOST || '127.0.0.1'
  server.listen(port, host, () => {
    console.log(`[bridge] local capability bridge listening on ${host}:${port}`)
  })
  return server
}

module.exports = { createBridge, startBridge }

if (require.main === module) {
  startBridge()
}
