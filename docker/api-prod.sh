#!/bin/bash
# 后端生产模式：显式关闭 DEV_RELOAD（多 worker、进程稳定，改代码不再自动重启）
# 与前端 docker/ui-prod.sh 对称；切回生产只走本脚本。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SERVICES=(llmops-api llmops-celery llmops-celery-memory llmops-celery-beat)
COMPOSE_PROFILE_ARGS=()
if docker ps --format '{{.Names}}' | grep -qx 'llmops-render-worker'; then
  SERVICES+=(llmops-render-worker)
  COMPOSE_PROFILE_ARGS=(--profile cloud-render)
fi

docker compose \
  "${COMPOSE_PROFILE_ARGS[@]}" \
  -f "$SCRIPT_DIR/docker-compose.yaml" \
  -f "$SCRIPT_DIR/docker-compose.api-prod.yaml" \
  up -d "${SERVICES[@]}"

# API 容器重建后 IP 会变化：UI 生产镜像内部 nginx 缓存旧上游，不重启 UI 会
# 让 3000 端口的 /api 返回 502（2026-11-14 实测）。重启 UI 只刷新代理，不重建镜像。
docker restart llmops-ui >/dev/null 2>&1 || true

echo ""
echo "后端生产模式已启用（DEV_RELOAD=0）："
echo "  API:  uvicorn 多 worker（ASGI_WORKER_AMOUNT，默认 2）"
echo "  Celery / Beat / 记忆 worker: 无 watchfiles 托管，进程不随代码变更重启"
echo "  改代码后需重启对应容器才生效；继续开发请运行 docker/api-dev.sh"
