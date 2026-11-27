#!/usr/bin/env bash
# 生产部署：构建镜像 → 启动全栈 → 健康检查 → 冒烟。
#
# 前置：本机已执行 gen-production-env.sh；docker/.env 里设置 NGINX_DOMAIN_NAME 与端口；
#       SSL 证书已放到 docker/nginx/ssl/（或使用 80 端口临时验证）。
#
# 用法（仓库根目录）：
#   sudo bash docker/production/deploy.sh              # 全量构建并启动
#   sudo bash docker/production/deploy.sh --no-build   # 仅重启（镜像已构建）
#   sudo bash docker/production/deploy.sh --smoke-only # 只跑健康检查
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
COMPOSE="$ROOT/docker/docker-compose.yaml"
PROD_OVERRIDE="$ROOT/docker/docker-compose.api-prod.yaml"
ENV_FILE="$ROOT/api/.env"
DOCKER_ENV="$ROOT/docker/.env"

BUILD=1
SMOKE_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --no-build) BUILD=0 ;;
    --smoke-only) SMOKE_ONLY=1 ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

fail() { echo "❌ $*" >&2; exit 1; }
ok() { echo "✅ $*"; }

echo "== 0/6 前置检查 =="
# 兜底：从 Windows 复制过来的 .sh 可能是 CRLF，Linux 下会报 `pipefail`
find "$ROOT/docker" -name "*.sh" -type f -exec sed -i 's/$//' {} + 2>/dev/null || true
[ -f "$ENV_FILE" ] || fail "缺少 api/.env（先跑 gen-production-env.sh）"
command -v docker >/dev/null || fail "docker 未安装（先跑 bootstrap-server.sh）"
docker compose version >/dev/null || fail "docker compose v2 不可用"

# 生产必须有强密钥：占位值直接拒绝，避免把 dev 配置带上线
grep -q "your-random-secret-key-here-change-this" "$ENV_FILE" && fail "JWT_SECRET_KEY 仍是占位值"
grep -q "^POSTGRES_PASSWORD=your-secure-password-here" "$ENV_FILE" && fail "POSTGRES_PASSWORD 仍是占位值"
grep -q "^SERVICE_IP=your-server-ip" "$ENV_FILE" && fail "SERVICE_IP 仍是占位值"
ok "env 检查通过"

# 生产 UI 即主 compose 的 llmops-ui（ui/Dockerfile 多阶段 → nginx 镜像），
# 只有后端需要叠加 api-prod 覆盖（多 worker、关热重载）。
COMPOSE_ARGS=(-f "$COMPOSE" -f "$PROD_OVERRIDE")
docker compose "${COMPOSE_ARGS[@]}" config --quiet || fail "compose 配置无效"

if [ "$SMOKE_ONLY" -eq 0 ] && [ "$BUILD" -eq 1 ]; then
  echo "== 1/6 构建镜像（首次约 10-20 分钟）=="
  docker compose "${COMPOSE_ARGS[@]}" build
  ok "镜像构建完成"
fi

if [ "$SMOKE_ONLY" -eq 0 ]; then
  echo "== 2/6 启动全栈 =="
  # 改过 api/.env 或 docker/.env 后必须重建容器：`docker restart` 不会重读 env，
  # 表现为「域名还是 localhost / worker 说 token 未配置 / 镜像版本找不到」。
  IMAGE_VERSION="${IMAGE_VERSION:-1.0.0}" docker compose "${COMPOSE_ARGS[@]}" up -d --force-recreate
  ok "容器已（重建）启动"
fi

echo "== 3/6 等待 API 健康（最多 180s）=="
for i in $(seq 1 36); do
  if curl -fsS -m 3 http://127.0.0.1:5001/healthz >/dev/null 2>&1; then
    ok "API /healthz 正常（${i}0% 内）"
    break
  fi
  [ "$i" -eq 36 ] && fail "API 180s 内未就绪，请 docker logs llmops-api"
  sleep 5
done

echo "== 4/6 迁移状态 =="
docker exec llmops-api sh -lc "cd /app/api && PYTHONPATH=/app/api alembic -c internal/migration/alembic.ini current" 2>/dev/null | tail -2 || true

echo "== 5/6 容器状态 =="
docker compose "${COMPOSE_ARGS[@]}" ps

echo "== 6/6 冒烟测试 =="
SMOKE_OK=1
# 5-1 内部 API
curl -fsS -m 5 http://127.0.0.1:5001/healthz >/dev/null && ok "API healthz" || { echo "❌ API healthz"; SMOKE_OK=0; }
# 5-2 经 nginx 的页面
if curl -fsS -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1/ | grep -qE '200|301|302'; then
  ok "nginx 首页可访问"
else
  echo "❌ nginx 首页不可访问"; SMOKE_OK=0
fi
# 5-3 经 nginx 的 API
if curl -fsS -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1/api/healthz | grep -qE '200|404'; then
  ok "nginx /api 转发正常"
else
  echo "❌ nginx /api 转发异常"; SMOKE_OK=0
fi
# 5-4 关键容器在跑
for name in llmops-api llmops-celery llmops-db llmops-redis llmops-nginx llmops-ui; do
  state="$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)"
  [ "$state" = "running" ] && ok "$name running" || { echo "❌ $name=$state"; SMOKE_OK=0; }
done

[ "$SMOKE_OK" -eq 1 ] && echo "🎉 冒烟通过" || { echo "冒烟失败，请按上面 ❌ 项排查"; exit 1; }

cat <<'EOF'

后续：
  - HTTPS 证书更新后：docker restart llmops-nginx
  - 查看日志：docker logs -f llmops-api / llmops-celery
  - 切生产/开发套件：docker/api-prod.sh 与 docker/api-dev.sh（本脚本已用 prod 覆盖）
  - 备份：docker exec llmops-db pg_dump -U postgres llmops | gzip > backup-$(date +%F).sql.gz
EOF
