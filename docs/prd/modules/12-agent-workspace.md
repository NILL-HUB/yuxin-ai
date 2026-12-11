# 会员常驻工作区（Agent Workspace）

> 状态：**P0/P1/P2 已落地（2026-12-10）**，本机单机全链路实测通过。生产工作机（独立云服务器）与 gVisor 需要在部署环境验证。
> 实现计划与调研快照：[docs/archive/superpowers-plans/2026-12-10-agent-workspace-p0-p2.md](../../archive/superpowers-plans/2026-12-10-agent-workspace-p0-p2.md)

## 1. 这个模块解决什么问题

| 问题 | 现状（本模块之前） | 目标 |
|---|---|---|
| 第三方站点操作（小红书/视频号后台等） | 云端浏览器每次新 context，登录态一回收就丢 | 登录一次，长期复用 |
| 24 小时待命（用户关电脑后继续干） | 无持久执行环境 | 常驻 Linux 容器 + 持久卷 |
| 「下载 → 解压 → 处理 → 上传」 | 沙箱与浏览器是两个隔离环境，文件过不去 | 同一容器内 shell + 浏览器 |
| 用户看不见机器，只要产物 | 已有 `user_progress` + artifacts | 保持 |

**明确不做**：GUI 云桌面（VNC/远程 Windows）、per-user 常驻 VM、免费开放。

## 2. 三个能力阶段（都已落地）

| 阶段 | 交付 | 关键入口 |
|---|---|---|
| **P0** 持久登录态 | 账号级 Playwright `storage_state` 加密落库；`browser_action` 新增 `save_login` / `clear_login`；worker 新建 context 时注入 | `browser_profile` 表、`BrowserProfileService`、worker `save_profile` 动作 |
| **P1** 常驻工作区 | 专用工作机 daemon + 调度器 + 会员配额 + `host_workspace` 工具 + admin 运维页 | 见 §3/§4 |
| **P2** 浏览器合并进容器 | 容器内常驻浏览器桥（persistent profile 在 `/work/.browser-profile`），shell 与浏览器共享文件 | `browser_action` 工作区分支、`agent_workspace_browser.py` |

## 3. 架构

```
host_workspace 工具 / browser_action（工作区分支）/ admin / Celery 回收
  → AgentWorkspaceService（唯一入口：会员校验 + 状态机 + 落库）
    → WorkspaceScheduler（粘性 / 容量 / 健康 / stop 唯一入口）
      → AgentHostClient（内网 HTTP + 每机 token，token 落库为 Fernet 密文）
        → 工作机 agent-host daemon（独立云服务器，:8790）
          → docker + runsc（gVisor）容器（只读根、cap-drop ALL、持久卷 /work）
            → 容器内浏览器桥（127.0.0.1:9222，仅经 daemon exec 访问）
```

**物理隔离**：工作机是独立云服务器（独立安全组），主项目只通过内网 + 每机 token 调用它；工作机不反向访问主项目内网。daemon 是**单文件、只依赖标准库**的独立部署单元（`api/scripts/agent_host_daemon.py`），不 import 主项目。

## 4. 关键契约

### 4.1 daemon 六接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/v1/workspaces` | 创建（幂等：已存在则返回现有并确保 running） |
| POST | `/v1/workspaces/{id}/start` | 唤醒（实测 ~160ms） |
| POST | `/v1/workspaces/{id}/stop` | 休眠（保留卷） |
| DELETE | `/v1/workspaces/{id}` | 销毁；`?purge_volume=1` 才删卷 |
| POST | `/v1/workspaces/{id}/exec` | 执行命令（超时如实返回 `timed_out`） |
| GET | `/v1/hosts/self` | 容量 / 负载 / 容器清单 |

鉴权：`X-Agent-Host-Token`（每机独立）+ 可选 `AGENT_HOST_ALLOWED_IPS`（内网 CIDR）。

### 4.2 数据模型

| 表 | 关键列 | 约束 |
|---|---|---|
| `agent_host` | name / endpoint（唯一）/ auth_token（密文）/ max_containers / container_count / status(healthy/draining/offline) / last_heartbeat_at / enabled | `container_count` 存 **assigned**（含 stopped），防超分配 |
| `agent_workspace` | account_id（唯一）/ host_id（粘性）/ container_id / status(provisioning/running/stopped/error/destroyed) / vcpu / mem_mb / disk_gb / workdir / last_active_at / last_error | 一个会员一个工作区，不开放多开 |

迁移：`za0b1c2d3e4f5_agent_workspace.py`。
P0 的 `browser_profile` 表：`z9b0c1d2e3f4_browser_profile.py`。

### 4.3 容器红线

| 项 | 值 | 为什么 |
|---|---|---|
| 运行时 | 生产 `runsc`（gVisor），本机 `runc` | 普通云主机多不开放嵌套虚拟化，Firecracker 跑不了；Modal/Cloud Run 均在用 gVisor |
| 缺失 runsc | **明确告警** `runtime_degraded=true` 并回退 runc | 不能静默降级让人误以为有隔离 |
| capability | `--cap-drop=ALL` | 用户代码不能提权 |
| 根文件系统 | `--read-only` + tmpfs（/tmp /run /var/tmp /root） | 防篡改 |
| 资源 | `--cpus` / `--memory`+`--memory-swap` / `--pids-limit=256` | 单用户不得打爆整机 |
| 挂载 | 只有该会员的持久卷 `/work`，**绝不挂 docker.sock** | 防逃逸 |
| 安装前缀 | `HOME` / `PYTHONUSERBASE` / `NPM_CONFIG_PREFIX` / `PIP_CACHE_DIR` 全部指到 `/work` | 只读根下 pip/npm 仍可用且重启不丢 |

### 4.4 调度与回收

| 规则 | 实现 |
|---|---|
| 粘性 | 已有 `host_id` 且该机 healthy → 回原机（卷在那台机器上） |
| 容量 | 只分配给 enabled + healthy + `container_count < max_containers`，按负载升序 |
| 健康 | 「探活即事实」：连上=healthy、失败=offline；不做进程内 N 次计数（多副本不可靠）；每 2 分钟全量探活自动恢复 |
| 并发创建 | `agent_workspace.account_id` 唯一索引兜底，冲突后重读；`provisioning` 卡住可幂等重试 |
| 空闲休眠 | 默认 30 分钟（admin 可调）→ `stop`（保留卷，唤醒 ~160ms） |
| 沉睡回收 | 默认 30 天未使用 → 销毁容器但**保留卷**（会员回来可恢复） |
| 浏览器 flush | 停容器前先 `close` 让 chromium 把 cookie/localStorage 落盘（否则休眠后登录态丢失——实测） |

### 4.5 会员配额

由 `membership_resolver.has_active_membership` 判定（唯一权威），`members_only` 默认 `true`（用户明确要求「配额只给会员」）。非会员调用返回 `membership_required` + 降级提示（改用 `execute_code`）。

规格默认 1C1G/10GB，admin 在「全局控制配置 → 会员常驻工作区」按需调整，`enabled` **默认关闭**（没部署工作机时开启会让每次调用都失败）。

### 4.6 工作机网络加固（生产必做）

工作区容器与 daemon **同机**：如果 daemon 监听 `0.0.0.0`，用户容器就能访问 daemon 端口
（拿不到 token 也足以探测/DoS）。生产必须同时做三件事：

| 层 | 做法 | 验证方式 |
|---|---|---|
| 云安全组 | 入站只放主项目内网网段访问 8790；出站按需（pip/npm/github/CDN） | 从主项目 `curl` 通、从其他机器不通 |
| daemon 绑定 | `AGENT_HOST_BIND=<内网管理网卡 IP>`（**不要 0.0.0.0**），systemd unit 已按此参数化 | `ss -lntp \| grep 8790` 只显示管理 IP |
| 工作机防火墙 | 拒绝**工作区网桥**访问 daemon 端口与主项目网段 | 容器内 `curl <管理IP>:8790` 超时 |

```bash
# 工作机（Ubuntu）示例：workspace 网桥为 agent-ws（daemon 的 AGENT_HOST_NETWORK）
iptables -I INPUT -i agent-ws -p tcp --dport 8790 -j DROP
iptables -I FORWARD -i agent-ws -d <主项目内网网段> -j DROP
# 持久化：netfilter-persistent save
```

**本地 Docker 模拟的能力边界（2026-12-10 实测）**：

| 能模拟 | 不能模拟 |
|---|---|
| 多机调度（粘性/容量/draining/故障 offline）、跨机工作区互不可达（Docker 自带 bridge 隔离） | 安全组级别的「工作区 → 主项目网段」隔离：Docker Desktop 跨 bridge 经宿主转发可路由，且 `docker-desktop` WSL 无 iptables 控制权 |
| daemon 六接口与容器红线（只读根/cap-drop/pids/内存） | 「工作区容器 → 同机 daemon 端口」：本地容器/宿主网络模型与生产不同，既不能证明安全也不能证明不安全 |

> 结论：**隔离的最终验收必须在真实工作机上做**；本地模拟只覆盖调度与容器内安全。

## 5. P2 文件互通

`browser_action` 与工作台（`BrowserSessionService`）检测到账号有 `running`/`stopped` 工作区且 `browser_in_workspace` 开启时，经 daemon 的 `exec` 通道调容器内桥（`curl http://127.0.0.1:9222/act`，不新开端口映射）：

- **通道单一入口**：`internal/service/workspace_browser_client.py` 负责会员/开关/冷却判定、exec 调用与取消；工具与工作台共用，禁止复制第二份命令。
- **按会话分页**：桥共享一个 persistent context，每个 `session_id` 一个 page（最多 4 页）；两个会话各自导航互不影响。此前所有会话共用同一页面（2026-12-11 修复）。
- `upload_file`：把 `/work` 下的文件设置到页面文件框（返回 `input.files` 作为证据；headless 不派发 change 事件，页面预览文案不可靠）
- `download_file`：点击下载并保存到 `/work`，随后可被 shell 处理或上传别处
- **云端/桌面模式不依赖 /work**（2026-12-12）：`upload_file` 用 `file_url`（API 下载后
  base64 → worker `set_input_files` buffer）；`download_file` 的 base64 由 API 落文件中心
  产物，结果只返回 `artifact`；工作区仍保持 `/work` 共享语义。
- profile 在 `/work/.browser-profile`（持久卷），容器 stop/start 后登录态仍在
- 桥不可用（旧镜像/内存不足）→ **静默降级** P0 云端浏览器，并冷却 5 分钟
- 验证码护栏在工作区模式同样生效（不因换环境绕过）；用户在**工作台**上可直接点击画面、
  输入文字、按 Enter/Escape/Tab（`click_xy` / `type_text` / `press_key`），不再只能换桌面端
- **工作区结果走统一后处理**：workbench 声明、`screenshot_b64` 剥离、取消看门狗、
  错误分类与预算提醒与 P0 共用；工作台截图轮询不刷新空闲计时，浏览器仍会按真实动作
  空闲回收（2026-12-11 修复）
- **会话策略**：只读/域名白名单与 P0 共用 `scripts/browser_policy.py`，桥按会话页面
  保存并逐动作校验（`policy_blocked`）；工作台快照返回 `policy` 并显示标签。
- **多标签**：P0 worker 支持同会话多 tab（`tab` / `tabs` / `close_tab`）；工作区桥
  以「一个会话一个页面」呈现为单标签，暂不支持同会话多 tab（`tabs` 返回单条）。

**线程模型**：Playwright sync API 绑定线程，桥必须单线程（`HTTPServer`，非 `ThreadingHTTPServer`）；同一会员的浏览器操作天然串行。启动前清理 `SingletonLock/Cookie/Socket`（docker stop 是 SIGKILL）。

## 6. 运维入口

| 操作 | 入口 |
|---|---|
| 登记 / 探活 / 排空 / 启停 / 删除工作机 | 管理端「资源池治理 → 会员工作机」（`/admin/agent-hosts`） |
| 看会员工作区、强制休眠/销毁 | 同页「会员工作区」页签 |
| 规格 / 配额 / 空闲 / 沉睡 / 浏览器开关 | 管理端「全局控制配置 → 会员常驻工作区」 |
| daemon 部署 | `api/docker/agent-host.service` + `/etc/agent-host/agent-host.env` |
| 工作区镜像 | `api/docker/agent-workspace.Dockerfile` |

权限：`agent_host:read` / `agent_host:manage`。所有写操作写审计（`resource_type=agent_host|agent_workspace`）。

## 7. 验证现状（2026-12-10 本机单机实测）

| 场景 | 结果 |
|---|---|
| 创建 → exec → 只读根/零 capability → stop → exec 自动唤醒且文件持久 → destroy 保留卷 | 全部通过（daemon 直连） |
| 服务层 → HTTP → daemon → 容器（真实链路） | 6/6 通过 |
| shell 写文件 → 浏览器上传（文件互通正向） | 通过（`input.files` 回读 upload.txt 16 字节） |
| 浏览器下载 → shell 读回（反向） | 通过 |
| 设置登录态 → 休眠 → 唤醒 → 仍登录 | 通过 |
| 单测 | daemon 30 + 服务/调度 35 + P2 23 + P0 14 |
| **分机模拟（3 台 daemon + 3 张隔离网络，共享本机 Docker）** | 探活/首次分配/**粘性回原机**/容量满换机/draining 不分配/全满可读错误/单机挂掉标 offline/**已绑故障机报错而非静默换机**/跨机容器互不可达 全部通过；安全组级隔离与「容器→同机 daemon」本地无法证明（见 §4.6）。该轮实测暴露并修复 6 个缺陷：静默换机、DB running 过期、多机共享 engine 容量失真、容量满卡 provisioning、页面数据解包错误、admin 路由全局权限映射漏写 |
| **admin 页面实测（Playwright + 真实 JWT）** | `/admin/agent-hosts` 11/11：标题/双页签/统计卡/表格数据/健康状态/操作列/token 不回显/工作区页签/配置区块与四个开关/无 JS 错误 |

**未在真实生产环境验证**：gVisor `runsc`（本机只有 runc）、多工作机负载均衡（单机实测粘性）、卷快照到 COS、自动跨机迁移（**未实现**，计划为 P2 之后）。

## 8. 与其它模块的边界

| 模块 | 边界 |
|---|---|
| `10-sandbox-runtime.md`（一次性沙箱） | 沙箱任务结束即销毁、每次全新文件系统；工作区常驻、`/work` 永久。工具描述里写明分工，避免模型混用 |
| `08-os-automation.md`（设备 Agent） | 设备在用户自己的电脑上；工作区在云端容器里。执行目标由 `ExecutionTarget` 决定，互不回退 |
| `05-security-risk-decisions.md` | `host_workspace` 为 medium 风险，只读动作豁免确认；容器边界承担安全，不靠字符串过滤 |
