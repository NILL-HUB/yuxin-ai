# 生产部署手册（腾讯云 CVM + 域名 + HTTPS）

本手册只描述**在云服务器上把本项目跑起来**的最短路径。所有步骤都基于仓库现有资产
（`docker/docker-compose.yaml` + `docker-compose.api-prod.yaml` + `docker-compose.ui-prod.yaml`
+ `docker/nginx`），没有第二套编排。

---

## 0. 服务器规格建议

| 项目 | 建议 | 说明 |
|---|---|---|
| CPU / 内存 | **≥ 4C / 8G** | 11 个容器（api/celery×2/beat/ui/nginx/db/redis/neo4j + 可选 worker）+ PG + Redis + Neo4j；2C4G 会在镜像构建与 Celery 并发时 OOM |
| 磁盘 | ≥ 60G SSD | 镜像约 8-12G，PG/Neo4j 数据与上传文件持续增长 |
| 系统 | Ubuntu 22.04 / 24.04 LTS | `bootstrap-server.sh` 按 Debian 系编写 |
| 安全组 | 放行 **22 / 80 / 443** | 内部服务端口全部绑定 `127.0.0.1`，不需要对外 |

> 腾讯云控制台的**安全组**与系统内 `ufw` 是两层，两者都要放行 80/443，否则域名打不开。

---

## 1. 上传代码

推荐 `git clone`（便于后续更新）：

```bash
sudo mkdir -p /opt/openagent && sudo chown "$USER" /opt/openagent
git clone <你的仓库地址> /opt/openagent
cd /opt/openagent
```

无仓库时用 rsync 从开发机推送（**排除**本地 env 与数据卷）：

```bash
rsync -avz --exclude 'api/.env' --exclude 'docker/volumes' --exclude 'node_modules' --exclude 'ui/node_modules' \
  ./ user@<服务器IP>:/opt/openagent/
```

---

**部署前跑一次换行守卫（两次事故的固化）**：

```bash
python api/scripts/check_shell_line_endings.py         # 期望 SHELL_LF_OK
python api/scripts/check_shell_line_endings.py --fix   # 有 CRLF 时就地修
```

**手工 tar 上传时必须先转 LF（2026-11-28 实测事故）**：Windows 工作区的 `docker/**/*.sh`
可能带 CRLF，直接打包上传后容器启动报 `set: illegal option -` / `line 2: 
: not found`，
nginx 进入重启循环、整站 502。上传前在本机执行：

```bash
for f in $(grep -rlI $'
' docker --include="*.sh"); do sed -i 's/
$//' "$f"; done
```

或在服务器解压后立刻 `find docker -maxdepth 2 -name "*.sh" -exec sed -i 's/
$//' {} +`
（`deploy.sh` 开头已内置该兜底，只有手工 tar 流程会绕过它）。

## 2. 生成生产配置

```bash
cd /opt/openagent
sudo bash docker/production/gen-production-env.sh --domain your-domain.com --server-ip <公网IP>
```

该脚本会从 `api/.env.example` 复制并替换为**强随机值**：

| 键 | 处理 |
|---|---|
| `JWT_SECRET_KEY` | 64 位十六进制随机 |
| `POSTGRES_PASSWORD` | 40 位随机 |
| `REDIS_PASSWORD` | 40 位随机 |
| `BROWSER_AUTOMATION_TOKEN` / `COMPUTER_CONTROL_TOKEN` | 各 40 位随机（worker 空值会 fail-fast 拒绝启动） |
| `MODEL_KEY_ENCRYPTION_KEY` | Fernet 密钥（44 字符 urlsafe base64）。**缺它会在启动迁移 `encrypt_historical_tool_credentials` 时直接抛错退出**（2026-11-27 实测）；该值同时用于运行时模型 KEY 加解密，**必须长期保持不变** |
| `SERVICE_IP` | 你的公网 IP |
| `VITE_API_PREFIX` | `/api`（生产由外层 nginx 同源代理，前端不直连 5001） |

**仍需人工补的键**（模型/工具凭证按需）：`api/.env` 里各供应商 `*_API_KEY`、支付/邮件/短信配置等，
也可部署后在管理后台对应板块配置（推荐，走 admin 而非 env）。

脚本会**同时写入 `docker/.env`**（`NGINX_DOMAIN_NAME` / `IMAGE_VERSION` / 两个 worker token）。
注意：compose 的 `${VAR}` 插值只读 `docker/.env`，**不是** `api/.env` —— 只写后者会导致
`browser-worker` 以「BROWSER_AUTOMATION_TOKEN 未配置」fail-fast 退出（实测踩过）。

如需手工覆盖域名：

```bash
# docker/.env 已由脚本生成，改域名直接编辑该文件
sed -i 's/^NGINX_DOMAIN_NAME=.*/NGINX_DOMAIN_NAME=your-domain.com/' docker/.env
docker restart llmops-nginx
```

---

## 3. HTTPS 证书

两种方式二选一。

### A. 已有证书（腾讯云 SSL 申请或购买）

放到 `docker/nginx/ssl/`，文件名与 `docker/nginx/entrypoint.sh` 的默认值一致（或用 `NGINX_SSL_*` 覆盖）：

```bash
mkdir -p docker/nginx/ssl
# 将证书与私钥分别放为：
#   docker/nginx/ssl/cert.pem
#   docker/nginx/ssl/key.pem
chmod 600 docker/nginx/ssl/key.pem
```

> 证书需包含**完整链**（服务器证书 + 中间证书），否则部分安卓/iOS 会报不受信任。

### B. Let's Encrypt（免费，自动续期）

```bash
sudo apt-get install -y certbot
sudo certbot certonly --standalone -d your-domain.com   # 需先停用 80 端口占用（或首次未启动 nginx）
sudo cp /etc/letsencrypt/live/your-domain.com/fullchain.pem docker/nginx/ssl/cert.pem
sudo cp /etc/letsencrypt/live/your-domain.com/privkey.pem   docker/nginx/ssl/key.pem
```

续期后需 `docker restart llmops-nginx`（可加到 cron）。

---

## 4. 部署

```bash
# 首次：初始化服务器（Docker、swap、防火墙、时区）
sudo bash docker/production/bootstrap-server.sh

# 构建 + 启动 + 健康检查 + 冒烟
sudo bash docker/production/deploy.sh
```

冒烟通过会打印 `🎉 冒烟通过`，包括：API `/healthz`、nginx 首页、nginx `/api` 转发、
6 个关键容器 `running`。

后续更新：

```bash
git pull
sudo bash docker/production/deploy.sh            # 重建并滚动重启
sudo bash docker/production/deploy.sh --no-build # 仅重启（镜像未变）
sudo bash docker/production/deploy.sh --smoke-only
```

---

## 5. 域名解析

在域名 DNS 添加 A 记录指向 CVM 公网 IP：

| 主机记录 | 类型 | 值 |
|---|---|---|
| `@` | A | `<公网IP>` |
| `www` | A | `<公网IP>`（可选） |

解析生效后（`dig your-domain.com +short` 能看到 IP）再申请证书/访问。

---

## 6. 部署后必做

1. **首次登录后台**：`https://your-domain.com/admin/login`，创建第一个管理员账号（若 seed 未初始化）。
2. **改默认凭据**：任何 `admin/Root123456` 一类测试账号必须在生产改掉或禁用。
3. **删测试数据**：本地那套 `QC-*` 测试数据不要带到生产（用干净库）。
4. **模型/工具凭证**：走管理后台（`/admin/models`、`/admin/tools`、`/admin/public-ai-features`），
   不要写进 env 后提交。
5. **备份**：
   ```bash
   docker exec llmops-db pg_dump -U postgres llmops | gzip > backup-$(date +%F).sql.gz
   ```
   建议 cron 每日 + 保留 7 天。
6. **监控**：`docker stats`、`docker logs -f llmops-api`；路由质量/工具诊断在 admin「观测中心」。
7. **结构漂移检查**（必做）：迁移到 head 后再跑一次，确认 ORM 定义与库实际列一致：
   ```bash
   docker exec -e PYTHONPATH=/app/api llmops-api python /app/api/scripts/verify_schema_drift.py
   # 期望输出：SCHEMA_ALIGNED
   ```
   本仓库多次出现「本机开发库手工加过列、迁移链从未记录」的缺口（历史案例：
   `account.deleted_at`、`model_provider_config.is_full_url`），新环境迁到 head 后接口才 500
   （`psycopg2.errors.UndefinedColumn`）。发现漂移应**补 alembic 迁移**，不要手改库。

### 6.0.3 生产 COS 存储（独立桶，不与开发混用）

生产用**独立的 COS 桶**，避免和本地开发/测试桶共用（对象混在一起、
误删影响生产、配额互相挤占）：

| 项 | 值 |
|---|---|
| 桶 | `yujianwo-prod-1351299461`（ap-guangzhou，与服务器同地域） |
| 权限 | `public-read`（安装包/头像/素材需匿名可读；写仍需密钥） |
| CORS | 允许 `*` 的 GET/HEAD/PUT/POST（前端直传与预览） |
| 访问域名 | `https://yujianwo-prod-1351299461.cos.ap-guangzhou.myqcloud.com` |
| 凭据 | 写入 `api/.env` 的 `COS_SECRET_ID/KEY/BUCKET/REGION/DOMAIN`（密钥不入库） |
| switch | `storage_config` 的 `cos` 行为 `is_active=true`，其余两行保持 `{}` |

**切换后必须 `--force-recreate`**（`docker restart` 不重读 env）：

```bash
docker compose --env-file docker/.env -f docker/docker-compose.yaml   up -d --force-recreate --no-build llmops-api llmops-celery llmops-celery-memory llmops-celery-beat
```

**验证不要只看配置**，跑一次真实上传+读回（探针用完即删）：

```bash
docker exec -e PYTHONPATH=/app/api llmops-api python /tmp/verify_cos_prod.py
# 期望：active backend: cos / readback OK (200) / probe deleted
```

**关于自定义域名 `cos.yjwai.cn`（当前未启用，可后续再接）**：
CNAME 与 COS 域名绑定都已配好（`put_bucket_domain` 生效，HTTP 能取到对象），
但**HTTPS 证书未生效**——COS 返回的仍是 `*.cos.ap-guangzhou.myqcloud.com`
默认证书，浏览器会报 `Hostname mismatch`。
已申请到覆盖该域名的免费证书（证书 ID `clAxoCNN`，有效期至 2027-02-28），
但 S3 兼容接口 `put_bucket_domain_certificate` 对该桶恒返回 `InvalidArgument`
（多种 XML 结构与 `CertType` 取值均试过），账户也**未开通 CDN**（CDN 域名数 0），
因此无法走 CDN 侧挂证书。
结论：域名映射的 HTTPS 需要在 **COS 控制台 → 域名与传输管理 → 自定义 CDN 加速域名**
手动完成（控制台会引导开通 CDN 并挂证书）。在那之前，生产继续用 COS 默认域名
（已验证可用），`COS_DOMAIN` 不要指向 `cos.yjwai.cn`，否则上传成功但读回会
`SSL: CERTIFICATE_VERIFY_FAILED`。

### 6.0.2 从本地搬 admin 业务配置（换环境免重配）

```bash
# 源环境（本机容器）导出 —— 文件含**明文凭据**，用完即删
docker exec -e PYTHONPATH=/app/api llmops-api   python /app/api/scripts/admin_config_transfer.py export /tmp/cfg.json
docker cp llmops-api:/tmp/cfg.json ./cfg.json

# 目标环境：先备份再导入
docker exec llmops-db pg_dump -U postgres -d llmops   -t global_control_config -t public_ai_feature_config -t model_provider_config   -t model_pool_config -t model_key_config -t model_tier_policy -t sandbox_config   -t tool_governance_policy -t sub_pool_definition -t cli_provider   > ~/backup-config-$(date +%s).sql
docker cp ./cfg.json llmops-api:/tmp/cfg.json
docker exec -e PYTHONPATH=/app/api llmops-api   python /app/api/scripts/admin_config_transfer.py import /tmp/cfg.json
docker exec llmops-api rm -f /tmp/cfg.json   # 清掉明文
docker restart llmops-api llmops-celery llmops-celery-memory llmops-celery-beat
```

**会搬**：模型池（供应商/档位/模型/KEY）、公共 AI 配置、沙箱配置（含加密凭据）、
工具治理策略、子池定义、CLI 工具来源、`prompt_template` 的 `source=custom` 记录、
`global_control_config` 的除 `site_filing` 外全部 section。
KEY/凭据在源端**解密**、目标端用**目标环境自己的 `MODEL_KEY_ENCRYPTION_KEY`**
重新加密（两个环境的加密密钥不同，不能直接搬密文）。

**不会搬**（环境专用，覆盖会坏事）：
| 项 | 原因 |
|---|---|
| `desktop_client_config` | 下载直链/更新源必须是**该环境自己的域名**；本机的 `127.0.0.1` 覆盖到生产会让客户端连错后端 |
| `global_control_config.site_filing` | 备案号是主体/网站真实信息，各环境不同 |
| `storage_config` | 本机 cos、生产 local（生产 COS 凭据为空），搬过去上传全挂 |
| `account` / `admin_user` | 生产有自己的管理员 |

**验证导入是否真的可用**（不只是行数对）：
```bash
# 沙箱凭据能否连上真实服务
curl -s -X POST http://127.0.0.1:5001/admin/sandbox/probe   -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json'   -d '{"capability":"code_interpreter"}'
# 期望 {"ok": true}
```

### 6.0.1 移动端 App 发布（Android）

**前提（必须理解，否则装上去连不上）**：Capacitor App 的 WebView origin 是
`https://localhost`。Web 版产物用相对 API 前缀 `/api/`，装进 App 后请求会打到
`https://localhost/api` —— 手机上没有这个服务端，表现为「页面能打开、所有请求失败」。
因此 App 必须用 **mobile 构建模式**（2026-11-29 修复）：

```bash
cd ui && npx vite build --mode mobile          # → ui/dist-mobile（base './' + 绝对 API）
cd ../mobile && npx cap sync android
cd android && ./gradlew assembleRelease        # → app/build/outputs/apk/release/app-release.apk
```

- `ui/.env.mobile` 提供 `VITE_MOBILE_BUILD=1` 与 `VITE_API_PREFIX=https://<域名>/api`；
  vite 在 mobile 模式下强制校验该前缀是**绝对地址**，否则构建直接失败（防止再打出连不上服务端的包）。
- `mobile/capacitor.config.ts` 的 `webDir` 指向 `../ui/dist-mobile`（不是 Web 的 `ui/dist`）。
- 签名依赖 `mobile/android/keystore.properties` + `*.keystore`（均 gitignore，不入库）；
  缺文件时 gradle 降级为未签名包，安装会被系统拒绝。

**发布到服务器（当前用 nginx 静态，因生产 COS 凭据未配置）**：

```bash
# 本机：产物 + 清单
cp mobile/android/app/build/outputs/apk/release/app-release.apk desktop-updates/app-releases/yujianwo-latest.apk
# latest.json 必须写真实 size / sha256（App 更新校验用）
scp desktop-updates/app-releases/* <server>:~/openagent/desktop-updates/app-releases/

# 服务器：写 admin 配置（下载直链 + 更新渠道）
docker exec -e PYTHONPATH=/app/api llmops-api python /tmp/set_prod_client_config.py
```

- 分发路径 `/app-releases/`（nginx `entrypoint.sh` 两个 server 块都有），
  与桌面 `/desktop-updates/` 同挂载根但路径独立。
- 校验：`curl -s https://<域名>/api/app-update-manifest` 的 `size`/`sha256`
  必须与下载到的文件一致；`/api/client-downloads` 的 android 应 `available: true`。
- **不要**把 APK 提交进仓库（`.gitignore` 已排除 `*.apk`；仓库只存 Capacitor 工程）。

---

### 6.0 从本地迁移模型池配置

换环境不必手配模型/KEY：本机导出 → 目标环境导入（KEY 在源端解密、目标端用**该环境自己的**
`MODEL_KEY_ENCRYPTION_KEY` 重新加密，明文只在临时 JSON 里停留）。

```bash
# 源环境（本机容器）
docker exec -e PYTHONPATH=/app/api llmops-api   python /app/api/scripts/export_model_pool.py /tmp/model-pool.json
docker cp llmops-api:/tmp/model-pool.json ./model-pool.json   # 含明文 KEY，用完即删

# 目标环境（生产）
docker cp ./model-pool.json llmops-api:/tmp/model-pool.json
docker exec -e PYTHONPATH=/app/api llmops-api   python /app/api/scripts/import_model_pool.py /tmp/model-pool.json
docker exec llmops-api rm -f /tmp/model-pool.json
# 校验
docker exec -e PYTHONPATH=/app/api llmops-api python /tmp/verify_model_pool.py  # 或看 admin /admin/models
```

覆盖表：`model_provider_config` / `model_tier_policy` / `model_pool_config` /
`model_key_config` / `public_ai_feature_config`（整表替换，导入前会 `DELETE FROM`）。
脚本优先用 `POSTGRES_USER/PASSWORD/DB` 分段拼接连库；`SQLALCHEMY_DATABASE_URI` 里若还是
`.env.example` 占位符密码会认证失败（`gen-production-env.sh` 已同步写入同一密码）。

---

## 6.1 磁盘与内存预算（实测）

| 项 | 实测占用 | 说明 |
|---|---|---|
| Docker 镜像 | **~9.3 GB** | api 4.9G（含 ffmpeg/fonts/Chromium 层）+ worker 2.52G + neo4j 1.05G + pgvector 657M + redis 174M + nginx 102M + ui 160M，`docker system df` 已按共享层去重 |
| volumes | ~650 MB | neo4j 517M + PG 132M + redis/app 少量 |
| 桌面更新源 | ~434 MB | `desktop-updates/` 里的安装包 |

**UI 镜像重建（2026-11-27 实测）**：`docker compose build llmops-ui` 在服务器上会因
`docker/volumes/db/data`（PG 数据目录 root:0700）报 `failed to solve: error from sender: ...
permission denied`——UI 的 build context 是仓库根，`.dockerignore` 的 `docker/volumes/`
在 BuildKit 的 sender 阶段不足以阻止遍历。可用方案（按推荐顺序）：
1. **本机构建 dist + 服务器叠加层**（最快，实测 20 秒）：
   ```bash
   # 本机
   cd ui && npm run build && tar -czf /tmp/ui-dist.tgz -C . dist
   scp /tmp/ui-dist.tgz <server>:/tmp/
   # 服务器
   mkdir -p /tmp/ui-dist-layer && tar -xzf /tmp/ui-dist.tgz -C /tmp/ui-dist-layer
   cat > /tmp/ui-dist-layer/Dockerfile <<'EOF'
   FROM llmops-ui:1.0.0
   RUN rm -rf /usr/share/nginx/html/*
   COPY dist /usr/share/nginx/html
   EOF
   cd /tmp/ui-dist-layer && docker build --no-cache -t llmops-ui:1.0.0 .
   cd ~/openagent && docker compose --env-file docker/.env -f docker/docker-compose.yaml      up -d --force-recreate --no-build llmops-ui && docker restart llmops-nginx
   ```
   注意 `COPY` 是**叠加**语义，不先 `rm -rf` 会新旧 chunk 共存（实测旧 index 仍指向旧 chunk 时页面报
   `Failed to fetch dynamically imported module`）。
2. 本机 `docker compose build llmops-ui` → `docker save | gzip` → scp → 服务器 `docker load` → `up -d`。
3. 根治（未做）：给 UI 单独 build context（只需 `ui/` + `api/.env`），避免把整个仓库当 context。

**桌面端发版检查（2026-11-27 实测踩坑）**：`latest.yml` 的 `path` / `files[].url` 必须与
`desktop-updates/` 里实际的安装包文件名**逐字一致**（`curl -s <domain>/desktop-updates/latest.yml`
核对），否则客户端拼出的下载地址 404；`sha512` 必须是该文件的 base64 摘要
（`openssl dgst -sha512 -binary <exe> | base64 -w0`），与 `latest.yml` 不一致时更新包校验失败。
另注意 electron-builder 先写安装包、**最后才写 latest.yml**——批量脚本复制产物要等 latest.yml
mtime 也更新，否则拷到的是上一轮（可能是开发版）的清单。
| 系统 | ~3.3 GB | Ubuntu 24.04 + Docker |
| **40G 盘结论** | 用 ~24G，余 15G | 可跑，但上传素材/日志增长快，长期建议 80G+ |

**swap 说明**：`bootstrap-server.sh` 在 <8G 内存时创建 **8G `/swapfile`（磁盘上的交换文件，不是物理内存）**。
它是构建期与峰值余量，常态用量应接近 0（实测 4G 物理内存下 `Swap used = 0`）；若长期大量 swap，说明内存不足，应升配而不是依赖它。

## 7. 常见问题

| 现象 | 原因与处理 |
|---|---|
| 域名打不开、IP 能开 | 安全组未放行 80/443；或 DNS 未生效（`dig`） |
| 改了 `api/.env` 或 `docker/.env` 却不生效 | **`docker restart` 不会重读 env**，必须 `docker compose up -d --force-recreate <服务>`（deploy.sh 已内置 `--force-recreate`）。实测踩过：域名仍 `localhost`、worker 报 token 未配置、`No such image: llmops-api:0.1.0` |
| 构建报 `docker/volumes/db/data: permission denied` | `llmops-ui` 的构建上下文是仓库根，必须保证**根目录 `.dockerignore` 存在且含 `docker/volumes/`**（否则 PG 数据目录被当上下文，root 属主直接失败） |
| 磁盘被占满后文件变空 | 40G 盘在磁盘 100% 时，`sed`/重定向会**静默写出 0 字节文件**（实测 `docker-compose.yaml`、`Dockerfile`、`docker/.env` 被清空）。留 ≥10G 余量；怀疑时 `wc -l` 校验关键文件 + `docker builder prune -af` |
| 首页 502 | `llmops-ui` 或 `llmops-api` 未就绪；`docker ps` 看状态，`docker logs llmops-ui` |
| `/api` 502 | UI 内部 nginx 上游缓存旧 IP；`docker restart llmops-ui`（脚本已内置，Docker 整体重启后需手动） |
| 容器反复重启 | 多为 env 缺项 fail-fast：`docker logs <容器>` 会给出缺失键名 |
| 构建 OOM | 内存 < 8G：`bootstrap-server.sh` 已加 4G swap；仍失败则先 `docker compose build llmops-api` 分批构建 |
| 迁移没生效 | 迁移只在容器启动时跑一次：`docker restart llmops-api`；务必确认 `alembic_version` 与唯一 head 一致 |
| `llmops-nginx` 状态 Created 未启动 | compose 依赖 `service_healthy` 未满足时只创建不启动；`docker start llmops-nginx` 即可（后续 up 会自动修正） |
| browser-worker 反复退出（exit 1） | `docker logs llmops-browser-worker` 若报 token 未配置 → 说明只写了 `api/.env`，需在 `docker/.env` 补 `BROWSER_AUTOMATION_TOKEN` |
| api 反复重启、日志停在 alembic | 多为迁移缺 env（如 `MODEL_KEY_ENCRYPTION_KEY`）；按报错补齐后重启，迁移会从断点继续 |
| Celery 任务一直 queued | `docker logs llmops-celery`；Redis 满/连不上时先 `docker restart llmops-redis llmops-celery` |

---

## 8. 安全红线

- `api/.env` 含全部密钥，**禁止**提交到 git、上传到工单/聊天、打进镜像。仓库 `.gitignore` 已忽略。
- 云厂商 SecretId/SecretKey **不要**写进任何仓库文件或脚本；仅在部署机本地注入。
- 生产必须 `APP_ENV=production` / `APP_DEBUG=0`（模板已默认），否则 dev 端点（`/openapi.json`、`/api-docs`）会暴露。
- 若密钥曾以明文出现在聊天/文档/提交中，**视为已泄露并立即轮换**（腾讯云控制台 → 访问管理 → API 密钥管理）。
