#!/bin/bash
# 后端开发模式：打开 DEV_RELOAD（API / Celery / Beat / 记忆 worker 改 .py 即生效）
# 与前端 docker/ui-dev.sh 对称；切换只走本脚本，禁止再建第二个 dev 覆盖。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SERVICES=(llmops-api llmops-celery llmops-celery-memory llmops-celery-beat)
COMPOSE_PROFILE_ARGS=()
# 云端渲染 worker 是 profile 服务（默认关闭）；已启用时一并切换，避免模式不一致。
if docker ps --format '{{.Names}}' | grep -qx 'llmops-render-worker'; then
  SERVICES+=(llmops-render-worker)
  COMPOSE_PROFILE_ARGS=(--profile cloud-render)
fi

docker compose \
  "${COMPOSE_PROFILE_ARGS[@]}" \
  -f "$SCRIPT_DIR/docker-compose.yaml" \
  -f "$SCRIPT_DIR/docker-compose.api-dev.yaml" \
  up -d "${SERVICES[@]}"

# API 容器重建后 IP 会变化：UI 生产镜像内部 nginx 缓存旧上游，不重启 UI 会
# 让 3000 端口的 /api 返回 502（2026-11-14 实测）。重启 UI 只刷新代理，不重建镜像。
docker restart llmops-ui >/dev/null 2>&1 || true

echo ""
echo "后端开发模式已启动（DEV_RELOAD=1）："
echo "  API:  uvicorn --reload（强制单 worker）"
echo "  Celery / Beat / 记忆 worker: watchfiles 托管，改 .py 自动重启"
echo "  ⚠️ 长任务（视频渲染 / 数字人口播 / 批处理）验收前请先切生产：docker/api-prod.sh"
echo "  依赖或 entrypoint 变更仍需重建镜像：docker compose -f docker/docker-compose.yaml build llmops-api"
