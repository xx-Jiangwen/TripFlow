#!/usr/bin/env bash
# 准备本地依赖：优先复用 localhost:9200 上已有健康 ES；否则启动项目自带 ES。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Docker Desktop 的 CLI 在 app 包内，首次安装若没完成"管理员授权"这一步，
# /usr/local/bin/docker 软链不会被创建。这里兜一手，免得误报"没装 docker"。
DOCKER_APP_BIN="/Applications/Docker.app/Contents/Resources/bin"
if ! command -v docker >/dev/null 2>&1 && [ -x "$DOCKER_APP_BIN/docker" ]; then
  export PATH="$DOCKER_APP_BIN:$PATH"
fi

if ! command -v docker >/dev/null 2>&1; then
  cat >&2 <<'EOF'
[error] 没找到 docker。
        这台机器目前没有容器运行时。装 Docker Desktop（macOS arm64）后重跑本脚本：
        https://desktop.docker.com/mac/main/arm64/Docker.dmg
        装完打开 Docker.app 等鲸鱼图标稳定，再执行一次 docker info 确认可用。
EOF
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  cat >&2 <<'EOF'
[error] docker 命令在，但引擎没响应（Docker Desktop 首次启动没走完）。
        切到 Docker.app 窗口，依次完成：接受服务条款 → 输入管理员密码
        （安装 com.docker.vmnetd / com.docker.socket 特权 helper）→ 等鲸鱼图标稳定。
        然后重新执行本脚本。可用 docker info 自检。
EOF
  exit 1
fi

docker compose version >/dev/null 2>&1 || {
  echo "[error] docker compose v2 不可用；Docker Desktop 自带，请确认已启动" >&2
  exit 1
}

if ! command -v curl >/dev/null 2>&1; then
  echo "[error] 没找到 curl，无法探测或等待 ES。先安装 curl 后重跑本脚本。" >&2
  exit 1
fi

es_healthy() {
  curl -fsS --max-time 3 \
    "http://localhost:9200/_cluster/health?wait_for_status=yellow&timeout=1s" \
    2>/dev/null | grep -Eq '"status":"(green|yellow)"'
}

service_health() {
  local service="$1"
  local container_id
  container_id="$(docker compose ps -q "$service" 2>/dev/null || true)"
  if [ -z "$container_id" ]; then
    printf 'missing'
    return 0
  fi
  docker inspect --format \
    '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
    "$container_id" 2>/dev/null || printf 'unknown'
}

wait_for_service_health() {
  local service="$1"
  local attempts="${2:-60}"
  local status=""
  for _ in $(seq 1 "$attempts"); do
    status="$(service_health "$service")"
    if [ "$status" = "healthy" ]; then
      return 0
    fi
    case "$status" in
      unhealthy|exited|dead)
        return 1
        ;;
    esac
    sleep 2
  done
  return 1
}

if es_healthy; then
  ES_MODE="external"
  echo "==> 检测到 localhost:9200 上已有健康 ES；复用 localhost:9200 上已有 ES，不启动或构建项目自带的 es。"
  if ! docker compose up -d --build mysql redis; then
    echo "[error] MySQL / Redis 启动失败。下一步：docker compose logs --tail=100 mysql redis" >&2
    exit 1
  fi
else
  ES_MODE="project"
  echo "==> localhost:9200 没有健康 ES；使用 legacy-es profile 启动项目自带的 MySQL、Redis、Elasticsearch。"
  if ! ./scripts/fetch_ik.sh; then
    echo "[error] IK 插件准备失败。下一步：检查网络后重跑 ./scripts/dev_up.sh" >&2
    exit 1
  fi
  if ! docker compose --profile legacy-es up -d --build; then
    echo "[error] MySQL / Redis / Elasticsearch 启动失败。下一步：docker compose --profile legacy-es logs --tail=100 es" >&2
    exit 1
  fi
fi

echo "==> 等待 MySQL 健康检查（最长 120s）..."
if ! wait_for_service_health mysql; then
  echo "[error] MySQL 未通过健康检查。下一步：docker compose logs --tail=100 mysql" >&2
  exit 1
fi

echo "==> 等待 Redis 健康检查（最长 120s）..."
if ! wait_for_service_health redis; then
  echo "[error] Redis 未通过健康检查。下一步：docker compose logs --tail=100 redis" >&2
  exit 1
fi

if [ "$ES_MODE" = "project" ]; then
  echo "==> 等待项目 ES 健康检查（最长 180s）..."
  es_ready=false
  for _ in $(seq 1 90); do
    if es_healthy; then
      es_ready=true
      break
    fi
    sleep 2
  done
  if [ "$es_ready" != "true" ]; then
    echo "[error] ES 在 180s 内未就绪。下一步：docker compose --profile legacy-es logs --tail=100 es" >&2
    exit 1
  fi
fi

echo "==> ES 已健康，初始化 TripFlow 索引..."
PY="$ROOT/.venv/bin/python"
if [ ! -x "$PY" ]; then
  if command -v python3 >/dev/null 2>&1; then
    PY="python3"
  else
    echo "[error] 没找到可用的 Python。下一步：按 README 创建 .venv 并安装依赖后重跑。" >&2
    exit 1
  fi
fi
if ! "$PY" scripts/init_es.py; then
  echo "[error] ES 索引初始化失败。下一步：确认 .venv 已安装项目依赖，并按 README 检查 ES 与 IK 后重跑。" >&2
  exit 1
fi

echo
docker compose ps
if [ "$ES_MODE" = "project" ]; then
  docker compose --profile legacy-es ps
fi
echo
echo "Redis  localhost:6379"
echo "MySQL  localhost:3306 (root/tripflow, db=tripflow)"
if [ "$ES_MODE" = "external" ]; then
  echo "ES     localhost:9200 (复用已有 ES)"
else
  echo "ES     localhost:9200 (项目 legacy-es)"
fi
