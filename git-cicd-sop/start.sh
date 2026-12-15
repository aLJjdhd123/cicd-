#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PORT=8000
HEALTH_URL="http://127.0.0.1:${PORT}/api/health"

info() { printf '\033[36m==> %s\033[0m\n' "$1"; }
ok() { printf '\033[32m[OK] %s\033[0m\n' "$1"; }
fail() { printf '\033[31m[ERROR] %s\033[0m\n' "$1"; }

echo "============================================================"
echo " Git 分支与 CICD 上线流程 SOP - Linux/macOS 一键启动"
echo "============================================================"

command -v docker >/dev/null 2>&1 || { fail "未检测到 Docker，请先安装 Docker Engine 或 Docker Desktop"; exit 1; }
docker info >/dev/null 2>&1 || { fail "Docker 未运行，请先启动 Docker"; exit 1; }
docker compose version >/dev/null 2>&1 || { fail "未检测到 Docker Compose v2"; exit 1; }

info "构建镜像并启动容器（首次构建需要下载依赖）..."
docker compose up -d --build

info "等待服务健康检查..."
ready=0
for _ in $(seq 1 60); do
  if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done

if [ "$ready" -ne 1 ]; then
  fail "服务在 120 秒内未就绪，最近日志："
  docker compose logs --tail=50
  exit 1
fi

ok "服务已就绪：http://localhost:${PORT}"
docker compose ps

if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://localhost:${PORT}" >/dev/null 2>&1 || true
elif command -v open >/dev/null 2>&1; then
  open "http://localhost:${PORT}" || true
fi
