# Docker OOM / 前端全量 loading 排查（2026-11-20）

## 事件

用户快速切换桌面组件多个 tab 后，组件内与完整面板**全部一直加载中**；随后
`docker ps -a` 返回 500（daemon 抖动），怀疑 Docker 崩溃。

## 排查结论（按证据）

| 证据 | 结论 |
|---|---|
| `docker inspect llmops-api`：`OOMKilled=true`、`finished=2026-11-19T16:45:08Z`（本地 00:45）、`restarts=1`，全部容器 `StartedAt` 同为 00:45 | API 容器**被 OOM kill**，随后 Docker Desktop 整体重启（所有容器一起重启） |
| `docker info`：VM 内存 **5.79GiB**；`docker stats`：api 1.94G + celery 0.97G + neo4j 0.56G + redis 0.41G + 其他 ≈ **3.9G**（67%） | 容器总和已接近 6G 上限，API 是最大进程，OOM killer 首先选中它 |
| 宿主 31.8GB，**可用仅 2.9GB**；`vmmemWSL` 5.7G；**8 个残留 vite dev server 合计 ~4.6G**（默认端口 ×1、5174 ×2、5178、5199）；ZCode 2.3G、GamePP/QQ/Edge ~2.2G | 宿主内存被开发残留 + Docker VM + IDE/浏览器吃满，Docker VM 扩张受限、频繁 swap → 02:30–03:00 daemon 抖动（`docker ps -a` 500、init 日志轮转、`/stats` 请求堆积） |
| API 15 分钟日志：188 条请求，top 为 `running-tasks` 83、`healthz` 35、`tool-confirmations` 23、`notifications` 18、`devices/register` 16 | 绝对量不高（<15 RPS），**不是压垮 API 的主因**；但切页瞬间有多个视图并发拉取 |
| `devices/register` 约 1 次/分钟 | 当前只有 1 个桌面客户端在心跳（无多实例叠加） |

**根因排序**：宿主内存压力（dev server 残留 + VM 配额小）→ Docker VM/daemon 抖动 →
API 曾 OOM、请求超时 → 前端所有视图卡在 loading。前端轮询是**放大器**，不是根因。

## 隐藏的性能问题（已修）

1. **`running-tasks` 轮询始终 5s**（上一轮为展开态状态点改成常开）：收起 5s /
   展开 15s 分档——状态点 15s 足够，避免切页时每个入口都在高频拉取。
2. **切 tab 无节流**：会话/我的/审批三个视图每次 `visible` 变化都全量刷新
   （会话 3 个接口、我的 3 个、审批 2 个）。改为 **8s 内复用上次结果**，
   操作后的显式刷新（重命名/删除/审批确认）用 `force: true`，首屏 mount 强制加载。
3. **Redis healthcheck 噪音**：无密码环境仍带 `-a "$REDIS_PASSWORD"`，健康日志持续
   `AUTH <password> called without any password configured`（容器仍能 PONG，属误报）。
   已改为「有密码才带 `-a`」分支；下次 `compose up` 重建 redis 后生效。

## 已执行的环境处置

- 结束 8 个残留 `vite` dev server（历史会话遗留）：宿主可用内存 **2.9GB → 7.2GB**；
- 未重启任何业务容器（Docker 刚恢复，避免二次抖动）。

## 建议（需要用户/环境侧确认）

- Docker Desktop → Settings → Resources：内存从 6GB 调到 **10–12GB**（宿主 32GB）；
- 开发时按需启动 vite，不用时关闭（本次 8 个残留是主要占用）；
- 打包/更新前退出桌面客户端（安装器已内置 taskkill 守卫，见
  `desktop/build/installer.nsh`）。

## 验证

- 清理后宿主 free 7.2GB；Docker 11 容器全部 running（redis 显示 healthy）；
- 前端改动：`vue-tsc` / ESLint 通过；安装包 0.1.35 真机验证收起 5s、展开 15s 轮询。
