# Agent 常驻工作环境（P0–P2）实施计划

> **状态：已落地（2026-12-10）**，归档留作调研与决策快照。
> 当前实现见 [docs/prd/modules/12-agent-workspace.md](../../prd/modules/12-agent-workspace.md)。
> 与计划的偏差：① 工作机端口由 8768 改为 **8790**（8768 被桌面端 worker 占用）；
> ② 「连续 3 次探活失败才标 offline」改为「探活即事实」（多副本下进程内计数不可靠）；
> ③ P2 的浏览器合并用「容器内常驻桥 + daemon exec 通道」实现，不新开端口。

> 日期：2026-12-10
> 前置决策（用户已确认）：
> 1. 全量实现 P0 → P2
> 2. P1 必须做**负载均衡分机**，扩展机器用**专用云服务器**，不与主项目混跑
> 3. 隔离方案参考业界实现后再定（已完成调研，见 §2）
> 4. 配额**只给会员**

## 1. 需求与边界

### 1.1 要解决的问题

| 问题 | 现状 | 目标 |
|---|---|---|
| 用户上传的第三方网站操作（小红书/视频号后台、企业微信） | ❌ 云端浏览器每次新 context，登录态丢失 | 登录一次，长期复用 |
| 24 小时待命（用户关电脑也要继续干） | ❌ 无持久执行环境 | 常驻 Linux 容器 + 持久文件系统 |
| 「下载→解压→处理→上传」这类串行任务 | ⚠️ 沙箱与浏览器是两个隔离环境，无法共享文件 | 同一容器内 shell + 浏览器 |
| 用户看不见机器，只要产物 | ✅ 已有 `user_progress` + artifacts | 保持 |

### 1.2 明确不做

- ❌ **GUI 云桌面（VNC / 远程 Windows）** —— 业界头部（Manus）也不做；远程 GUI 延迟与输入法体验撑不起日常；成本 ¥60–90/月还干不了重活
- ❌ **per-user 常驻 VM** —— 用容器（密度高 5–10 倍），不用 VM
- ❌ **免费开放** —— 仅会员（用户已确认）
- ❌ **让工作机能访问主项目内网** —— 单向：主项目 → 工作机，反向拒绝

### 1.3 业界硬证据（Manus 泄露的真实工具集）

来源：`davext/system-prompts-and-models-of-ai-tools` 的 `Prompt.txt` + `tools.json`（18KB 真实 schema）。

**它的系统提示词原文**：

> - Access a **Linux sandbox environment** with internet connection
> - Use **shell, text editor, browser**, and other software
> - Independently install required software packages and dependencies via shell
> - Deploy websites or applications and provide public access
> - **Suggest users to temporarily take control of the browser for sensitive operations when necessary**

**它 30 个工具的全部分类**：

| 类别 | 工具 | 数量 |
|---|---|---|
| 文件 | `file_read` / `file_write` / `file_str_replace` / `file_find_in_content` / `file_find_by_name` | 5 |
| Shell | `shell_exec` / `shell_view` / `shell_wait` / `shell_write_to_process` / `shell_kill_process` | 5 |
| 浏览器（**DOM 级**） | `browser_navigate` / `browser_view` / `browser_click` / `browser_input` / `browser_press_key` / `browser_scroll_up` / `browser_scroll_down` / `browser_select_option` / `browser_move_mouse` / `browser_console_exec` / `browser_console_view` / `browser_restart` | 12 |
| 部署 | `deploy_apply_deployment` / `deploy_expose_port` | 2 |
| 其它 | `info_search_web` / `make_manus_page` / `message_notify_user` / `message_ask_user` / `idle` | 5 |

**零 GUI 桌面工具**（无全屏截图/桌面鼠标/computer 工具/VNC）。

**它的 agent loop**：

> 4. Iterate: **Choose only one tool call per iteration**
> 6. **Enter Standby: Enter idle state** when all tasks are completed... and wait for new tasks

→ 验证了「纯 Linux 无图形化 + 长驻 + 单工具串行」是本领域的正确形态。

**它自己承认的短板（我们要超越的点）**：

> "Suggest users to **temporarily take control of the browser** for sensitive operations"

Manus 搞不定登录/验证码，只能让用户接管。**我们的 P0（持久登录态）正是补这个洞。**

### 1.4 成本反直觉结论（决定优先级）

| 成本项 | 30 分钟任务 | 占比 |
|---|---|---|
| 沙箱算力（E2B 2C4G ¥1.19/h） | ¥0.6 | 小 |
| **LLM token（20 轮 × 20k 输入）** | 国产模型 ¥0.1；Claude/GPT ¥10–30 | **大头** |

→ **「按任务跑」时沙箱不是成本大头，token 才是。只有「常驻」才会让算力成为大项。**
这也是为什么必须做 P1 的「空闲 stop」：不 stop 的话常驻成本会失控。

## 2. 隔离方案选型

### 2.1 业界调研数据（2026-12-10 核实）

| 产品 | 隔离技术 | 启动 | 需要 KVM / 嵌套虚拟化 |
|---|---|---|---|
| **E2B** | Firecracker microVM（dedicated kernel） | 毫秒级（官方宣传） | ✅ 需要 |
| **Modal** | **gVisor 或 microVM（两种都在生产用）** | 快 | gVisor 不需要 |
| Fly.io / Vercel Sandbox | Firecracker | <125ms | ✅ 需要 |
| Google Cloud Run / GKE Sandbox | gVisor | 秒级（容器启动） | ❌ 不需要 |
| **Firecracker 官方** | 「Boot in <125ms」「<5MiB/VM 开销」 | | **明确要求 KVM + 硬件虚拟化** |

### 2.2 决策：gVisor 起步，预留 Firecracker 切换

**为什么 gVisor**：

| 理由 | 说明 |
|---|---|
| 不需要 KVM | 普通云主机（阿里云/腾讯云常规 ECS）多不开放嵌套虚拟化，Firecracker 跑不了 |
| OCI 兼容 | `runsc` 直接替换 `runc`，现有 Docker 镜像/编排不动 |
| 生产验证 | Modal、Cloud Run、GKE Sandbox 都在大规模用 |
| 权限模型可控 | 用户代码被拦截在用户态，不触碰宿主内核 |

**代价**：

- 性能损失约 10–20%（对「跑 shell / python / node」可接受；对 CPU 密集计算不友好 —— 但重活本来就走一次性沙箱）
- 少数 syscall 不支持（如部分 `io_uring`、某些 `perf_event`），需在镜像里规避

**预留升级路径**：若将来选用裸金属或支持嵌套虚拟化的实例（阿里云 g7/hfg7、腾讯云部分规格），可把工作机的运行时从 `runsc` 切到 Firecracker（调度层与容器接口不变，只换 daemon 的 runtime 后端）。

### 2.3 三道防线（不止隔离）

| 层 | 措施 | 防什么 |
|---|---|---|
| 1. 网络 | 工作机独立安全组：入站只接受主服务器内网 IP；容器出站走白名单代理 | 跳板、矿机、扫描内网 |
| 2. 隔离 | 每容器 gVisor（runsc）+ 只读根 + 独立可写卷 + 无 docker socket + 无宿主挂载 | 内核提权、逃逸、横向 |
| 3. 资源 | 每容器 cgroup 限额（CPU/内存/磁盘/进程数/网络带宽）+ 超限 kill | 单用户打爆整机 |

## 3. 总体架构

### 3.1 拓扑（主项目与工作机物理隔离）

```
┌──────────────────────────────────────────────────┐
│ 主项目集群（现有 docker：api / celery / db / redis）│
│                                                   │
│  AgentWorkspaceService  ← 唯一调用入口（会员校验） │
│  WorkspaceScheduler      ← 选机 + placement 表    │
└──────────────────────────────────────────────────┘
                    ↓ 内网 HTTPS + mTLS + 短时 token
        ┌───────────┴───────────┐
        ↓                       ↓
┌───────────────────┐  ┌───────────────────┐
│ 工作机 1（专用云机）│  │ 工作机 2（专用云机）│   ... N 台
│  agent-host :8790 │  │  agent-host :8790 │
│  ├ 容器 A（gVisor）│  │  ├ 容器 D          │
│  ├ 容器 B          │  │  ├ 容器 E          │
│  └ 容器 C          │  │  └ ...             │
│  本地卷池 /data     │  │  本地卷池 /data     │
└───────────────────┘  └───────────────────┘
        ↓ 定期快照
   对象存储（COS）—— 卷快照，用于故障恢复与跨机迁移
```

### 3.2 关键设计决策

| 决策 | 选择 | 理由 |
|---|---|---|
| 调度器形态 | **自研轻量调度器 + 每机 daemon**（非 Kubernetes） | 单机/少机（≤10 台）场景 K8s 运维成本过高；daemon 只需实现 create/start/stop/destroy/exec/list 六个接口；将来可迁移 |
| 用户粘性 | `account_id` 一致性哈希 → placement 表落库 | 卷在本机，用户必须回到同一台工作机 |
| 容量感知 | 每机最多 N 容器（按 1C1G 与宿主规格算），超容量不再分配 | 防打爆单机 |
| 健康检查 | 主项目每 30s 探活；连续 3 次失败标记不可用 | 故障隔离 |
| 故障恢复 | 容器销毁但**卷保留**；卷每小时快照到 COS | 工作机宕机时用户数据不丢（最多丢 1 小时增量） |
| 空闲回收 | 容器空闲 30min → `stop`（保留卷）；下次唤醒 <2s | 成本只跟活跃挂钩 |
| 跨机迁移 | 手工/定时任务：从 COS 恢复卷到新机 | 先做手工，自动迁移放 P2 之后 |

### 3.3 数据模型（新增 3 张表）

```sql
-- 工作机注册表（admin 维护 + 心跳自动更新）
agent_host (
  id, name, endpoint,          -- https://10.0.0.11:8790
  region,                      -- 便于按地域就近分配
  cpu_total, mem_total_mb, disk_total_gb,
  max_containers,              -- 容量上限
  container_count,             -- 实时（心跳上报）
  status,                      -- healthy / draining / offline
  last_heartbeat_at,
  created_at, updated_at
)

-- 用户工作区（一个会员一个）
agent_workspace (
  id, account_id UNIQUE,
  host_id,                     -- 当前所在工作机
  container_id,                -- 工作机上的容器标识
  container_name,
  status,                      -- provisioning / running / stopped / error
  vcpu, mem_mb, disk_gb,       -- 规格（默认 1/1024/10）
  last_active_at,
  -- P2 合并浏览器后同容器持 profile
  created_at, updated_at
)

-- 卷快照记录（故障恢复用）
agent_volume_snapshot (
  id, workspace_id, host_id,
  object_key,                  -- COS 上的快照
  size_bytes, created_at
)
```

### 3.4 调用链（单一入口）

```
Agent 工具 host_workspace（新 builtin 工具）
  → AgentWorkspaceService（会员校验 + 唯一入口）
    → WorkspaceScheduler（选机/粘性/容量）
      → AgentHostClient（HTTP + mTLS）
        → 工作机 agent-host daemon
          → runsc 容器（gVisor）
```

**不新增第二个执行入口**：现有 `code_interpreter` / `skill_exec` / `workflow_code` 保持走沙箱（一次性）；常驻工作区是新能力，走新工具 `host_workspace`。两者边界写进工具 description 与文档，避免 Agent 误用。

## 4. P0：持久登录态云端浏览器

> 不依赖云资源，可在本机/现有 docker 完成。成本 ¥3/月/活跃用户。

### 4.1 现状

`api/scripts/browser_automation_worker.py`：

```python
SESSION_IDLE_SECONDS = 10 * 60     # 空闲 10 分钟回收
MAX_SESSIONS = 8                   # 每 worker 最多 8 会话
context = await self._browser.new_context(...)   # ❌ 无 user_data_dir，登录态每次丢失
```

### 4.2 改造

| 改动 | 具体做法 |
|---|---|
| 持久 profile | `new_context(storage_state=...)` 或 `launch_persistent_context(user_data_dir=...)`，每账号一个目录 |
| 加密存储 | profile（cookies/localStorage）含凭证 → 用现有 `tool_credential_encryptor`（Fernet）加密落盘 |
| 空闲回收改为快照 | 空闲 10min → `context.storage_state()` → 加密存盘 → 关 context（不丢登录态） |
| 登录流程 | 新增工具 `browser_login`：返回一个临时可视窗口 URL（工作台上的浏览器面板），用户在浏览器里完成扫码/密码登录；完成后自动提取 storage_state 加密保存 |
| 账号隔离 | profile 目录按 `account_id` 哈希分片；不同账号绝不共享 context |
| 失效检测 | 每次使用前探测关键 cookie 是否过期；过期提示用户重新登录 |

### 4.3 验收

- [ ] 用户在小红书扫码登录一次 → 关闭浏览器 → 30 分钟后重新打开 → **仍是登录态**
- [ ] 两个不同账号的 profile 完全隔离（A 的 cookie 在 B 的 context 里不可见）
- [ ] profile 文件落盘为密文（`openssl` 验证不可读）
- [ ] 空闲 10min 后 context 关闭，但下次唤醒能恢复登录态

## 5. P1：常驻 Linux 容器 + 工作机集群

### 5.1 工作机镜像（`api/docker/Dockerfile.agent-host`）

```
ubuntu:24.04
+ python3.12 / node 20 / git / ripgrep / ffmpeg / unzip / curl
+ playwright chromium（headless，供 P2）
+ gVisor runsc（官方 apt 源）
+ agent-host daemon（Python，:8790）
```

### 5.2 agent-host daemon 接口（六个）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/v1/workspaces` | 创建容器（分配卷，限额，启动） |
| POST | `/v1/workspaces/{id}/start` | 唤醒（stop → start，<2s） |
| POST | `/v1/workspaces/{id}/stop` | 休眠（保留卷） |
| DELETE | `/v1/workspaces/{id}` | 销毁（可选保留卷快照） |
| POST | `/v1/workspaces/{id}/exec` | 执行命令（流式返回 stdout/stderr） |
| GET | `/v1/hosts/self` | 上报自身状态（容量/负载/容器列表） |

**鉴权**：`X-Agent-Host-Token`（每机独立，admin 配置）+ 来源 IP 白名单（只允许主服务器内网）。

### 5.3 容器运行时参数

```bash
runsc --network=host-sandbox \
      --cpu=1000 --memory=1024 \
      --rootfs-readonly \
      --volume=/data/ws/<workspace_id>:/work \
      --tmpfs=/tmp:100MB \
      --pids-limit=256 \
      --no-new-privileges \
      <image>
```

| 参数 | 值 | 理由 |
|---|---|---|
| CPU | 1（可升配 2/4） | shell/python/node 够用 |
| 内存 | 1 GiB | 同上；重活走一次性沙箱 |
| 卷 | 10 GB（可升） | 持久文件系统 |
| 根 | 只读 | 防篡改 |
| pids | 256 | 防 fork 炸弹 |
| 出网 | 白名单代理（允许 pip/npm/github/常见 CDN，拒绝挖矿池/内网） | 防滥用 |

### 5.4 负载均衡与容量

| 项 | 规则 |
|---|---|
| 选机 | ① 优先用户已有 placement（粘性）② 同地域 ③ `container_count < max_containers` ④ 负载最低 |
| 容量上限 | 每机按宿主规格算：16C64G 宿主 → `max_containers = 12`（1C1G × 12，留余量给 daemon 与突发） |
| 超容量 | 返回「工作区容量已满，请稍后」；admin 可扩容加机 |
| 心跳 | daemon 每 30s 上报；主项目连续 3 次探测失败 → `status=offline`，新请求不再分配，存量用户提示「环境临时不可用」 |
| 排空 | admin 把某机置 `draining` → 不再分配新用户；存量用户下次空闲 stop 时可以迁走（P2 之后做自动迁移） |

### 5.5 会员配额（用户已确认：只给会员）

| 项 | 默认值 | 可调 |
|---|---|---|
| 谁能用 | `membership_resolver` 判定为有效会员（复用既有单一权威） | — |
| 规格 | 1C1G/10GB | admin 可按会员等级给 2C2G/4C8G |
| 空闲 stop | 30 分钟 | admin 全局配置 |
| 沉睡回收 | 连续 30 天未使用 → 销毁容器，卷保留（可恢复） | admin |
| 并发 | 每会员 1 个工作区 | 不开放多开 |

### 5.6 成本与部署

| 项 | 估算 |
|---|---|
| 单工作机（16C64G，¥500/月量级）承载 | 12 个会员工作区 |
| 单会员分摊 | ≈ ¥42/月（满载） |
| 卷快照 COS 存储（10GB × 每小时一次增量） | ≈ ¥3/月/会员 |
| 建议会员定价门槛 | ≥ ¥99/月（留毛利），或作为高阶会员权益 |

**起步部署**：1 台工作机（16C64G，独立安全组），验证后按 `container_count` 水位扩到 2–3 台。

## 6. P2：浏览器合并进容器

### 6.1 为什么合并

Manus 的工具集里 shell 与 browser 是**同一个环境**里的两组工具 —— 于是「shell 下载文件 → 浏览器上传文件」可以串起来。我们当前 `browser-worker` 与沙箱是两个隔离环境，文件过不去。

### 6.2 方案

| 步骤 | 做法 |
|---|---|
| 1 | 工作区容器内起 headless Chromium（Playwright，已装进镜像） |
| 2 | `browser_action` 增加执行目标分支：当执行目标是「用户工作区」时，走容器内浏览器（同 workspace 的 profile 目录） |
| 3 | 用户 profile 从 P0 的密文存储迁移到工作区卷（`/work/.browser-profile`），P0 的 worker 保留为「无工作区会员」的降级通道 |
| 4 | `browser_login` 的临时可视窗口指向工作区容器的浏览器（通过工作台面板代理 CDP） |

### 6.3 验收

- [ ] 同一工作区内：`shell_exec` 下载文件 → `browser_action` 上传该文件成功
- [ ] 登录态在容器 stop/start 后仍保留（profile 在持久卷）
- [ ] 无工作区的用户仍可用 P0 的云端浏览器（降级不报错）

## 7. 安全红线（不可违反）

| 红线 | 检查方式 |
|---|---|
| 工作机不得访问主项目内网 | 安全组 + 容器出网白名单；`curl <主项目内网IP>` 必须超时 |
| 容器内无宿主敏感挂载 | `mount` 输出不得出现 `/var/run/docker.sock`、`/etc`、`/proc/sys` 可写 |
| profile 必须密文落盘 | `file` 命令识别为不可读；`strings` 无 cookie 明文 |
| 用户代码不能提权 | 容器内 `sudo` 不可用；`capsh --print` 无 CAP_SYS_ADMIN |
| 单用户不得打爆整机 | 压测：容器内 `:(){ :|:& };:` 被 pids-limit 拦住；`dd` 填盘被卷配额拦住 |
| 会员校验不可绕过 | 非会员调用工具返回明确「需要会员」提示；服务层二次校验（不信任 Agent 传参） |

## 8. 验收标准（分阶段）

### P0

- 登录态跨会话持久（上述 4 条）
- 单测：profile 加解密、账号隔离、空闲快照/恢复
- 实测：Playwright 脚本，登录 → 关闭 → 重开 → 仍在登录态

### P1

- 单机：创建/唤醒/休眠/销毁/执行 五个接口全通
- 粘性：同一 account 连续 5 次请求都落到同一台（单机时必过；多机时用 placement 断言）
- 空闲 stop 生效（30min 后容器 `stop`，`docker ps` 看不到 CPU 占用）
- 唤醒 <2s（实测）
- 压测：单机 12 容器满载，宿主 CPU/内存不超 80%
- 故障：kill 一个容器，用户下次请求自动重建（卷不丢）
- 会员校验：非会员拒绝；会员放行

### P2

- 文件在 shell 与浏览器之间可传递（下载→上传）
- 登录态在容器重启后保留

## 9. 需要的资源（请提供）

| 项 | 规格 | 数量 | 用途 |
|---|---|---|---|
| 工作机云服务器 | 16C64G / 500GB SSD / 独立安全组 | **1 台起步**（验证后扩 2–3 台） | 跑 agent-host + 用户容器 |
| 内网互通 | 主项目 → 工作机 内网 IP 可达（同 VPC 或对等连接） | — | 调度 |
| 对象存储 | 复用现有 COS（新增 `agent-workspace-snapshots/` 前缀） | — | 卷快照 |
| 域名/证书 | 工作机可用自签或内网 CA | — | mTLS |

**没有真实工作机时**：P1 的 daemon 与调度逻辑可在本机用 Docker 验证（`agent-host` 直接跑在本机 Docker 上，调度器连 `127.0.0.1:8790`），仅 gVisor 需要在支持的内核上验证（Ubuntu 24.04 默认支持）。

## 10. 实施顺序与提交

| # | 任务 | 提交 |
|---|---|---|
| 1 | P0：browser profile 持久化 + 加密 + 登录工具 | `feat(browser): 云端浏览器持久登录态` |
| 2 | P1-a：`agent-host` daemon + 容器生命周期接口 | `feat(workspace): agent-host daemon 与容器生命周期` |
| 3 | P1-b：`agent_host` / `agent_workspace` 表 + 迁移 | `feat(workspace): 工作机与工作区数据模型` |
| 4 | P1-c：`WorkspaceScheduler` + `AgentWorkspaceService` + 会员校验 | `feat(workspace): 调度器与会员配额` |
| 5 | P1-d：`host_workspace` builtin 工具（exec / 文件） | `feat(tools): host_workspace 工具` |
| 6 | P2：浏览器合并进工作区容器 | `feat(browser): 工作区内浏览器与文件互通` |
| 7 | 文档同步（`docs/prd/modules/` + `docs/README.md`） | `docs(workspace): ...` |

## 11. 风险与回滚

| 风险 | 缓解 |
|---|---|
| gVisor 性能损失影响体验 | 先只在工作区用；一次性任务继续走沙箱；实测后调规格 |
| 工作机被打爆 | cgroup 限额 + pids-limit + 容量上限 + 心跳 |
| 用户把工作区当矿机 | 出网白名单 + CPU 持续 100% 告警 + 超阈值自动 stop |
| 卷数据丢失 | 每小时 COS 快照 + 会员可手动导出 |
| 调度器成单点 | 无状态（placement 在 DB），可多副本；首版单副本 + 依赖 DB 可用性 |
| 成本失控 | 只给会员 + 空闲 stop + 沉睡回收 + admin 看板（容器数/CPU 时） |
