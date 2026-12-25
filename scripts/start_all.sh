#!/usr/bin/env bash
# 一键起 TripFlow 全栈：MySQL / Redis + 已有 ES + 后端 FastAPI(8000) + 前端 Vite(5173)
#
# 用法：
#   ./scripts/start_all.sh          # 起全部，日志写到 logs/ 并在前台 tail
#   ./scripts/start_all.sh stop     # 停后端与前端（Docker 三件套保持运行）
#
# 与 dev_up.sh 的分工：dev_up.sh 负责准备依赖并决定复用已有 ES 还是启动项目 ES；
# 本脚本负责日常启动，并在后端 /api/ready 真正通过后才报告就绪。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# 本机 Node 装在 ~/.local/node 时，非 login shell 默认找不到 npm。
export PATH="$HOME/.local/node/bin:$PATH"

LOG_DIR="$ROOT/logs"
PID_DIR="$ROOT/logs"
BACKEND_LOG="$LOG_DIR/backend.log"
FRONTEND_LOG="$LOG_DIR/frontend.log"
BACKEND_PID="$PID_DIR/backend.pid"
FRONTEND_PID="$PID_DIR/frontend.pid"

PY="$ROOT/.venv/bin/python"
ENV_FILE="$ROOT/.env"

mkdir -p "$LOG_DIR"

stop_all() {
  for name in backend frontend; do
    pidfile="$PID_DIR/$name.pid"
    if [ -f "$pidfile" ]; then
      pid="$(cat "$pidfile")"
      if kill -0 "$pid" 2>/dev/null; then
        kill "$pid" && echo "已停止 $name (pid=$pid)"
      fi
      rm -f "$pidfile"
    fi
  done
  # 兜底：pid 文件丢了也要停，否则端口占着下次起不来。
  for port in 8000 5173; do
    pid="$(lsof -nP -iTCP:$port -sTCP:LISTEN -t 2>/dev/null | head -1 || true)"
    [ -n "$pid" ] && kill "$pid" 2>/dev/null && echo "已停止占用 $port 的进程 (pid=$pid)"
  done
  exit 0
}

[ "${1:-}" = "stop" ] && stop_all

# --- 前置检查 -------------------------------------------------------------

[ -x "$PY" ] || {
  echo "[error] 找不到 $PY。下一步：按 README 执行 uv venv --python 3.12 和 uv pip install -e \".[dev]\"。" >&2
  exit 1
}

if ! command -v npm >/dev/null 2>&1; then
  echo "[error] 找不到 npm。下一步：安装 Node，或确认 PATH=\"\$HOME/.local/node/bin:\$PATH\" 后重跑。" >&2
  exit 1
fi

for command_name in curl lsof; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    echo "[error] 找不到 $command_name，无法检查本地服务。下一步：安装 $command_name 后重跑。" >&2
    exit 1
  fi
done

if [ ! -f "$ENV_FILE" ]; then
  echo "[error] 缺少 .env。下一步：cp .env.example .env，并填写 ARK_API_KEY、DASHSCOPE_API_KEY、TRIPFLOW_SECRET_KEY（本地另设 TRIPFLOW_COOKIE_SECURE=0）。" >&2
  exit 1
fi

env_has_nonempty_value() {
  local name="$1"
  # Static scan only: never source .env and never print a value.
  grep -Eq \
    "^[[:space:]]*(export[[:space:]]+)?${name}[[:space:]]*=[[:space:]]*([^[:space:]#\"']|\"[^\"]*[^\"[:space:]]|'[^']*[^'[:space:]])" \
    "$ENV_FILE"
}

missing_env=""
for name in ARK_API_KEY DASHSCOPE_API_KEY TRIPFLOW_SECRET_KEY; do
  if ! env_has_nonempty_value "$name"; then
    missing_env="${missing_env:+${missing_env}、}${name}"
  fi
done
if [ -n "$missing_env" ]; then
  echo "[error] .env 缺少非空配置：$missing_env。下一步：参照 .env.example 补齐这些变量后重跑。" >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "[error] Docker 引擎没响应。下一步：打开 Docker Desktop，等鲸鱼图标稳定后重跑。" >&2
  exit 1
fi
docker compose version >/dev/null 2>&1 || {
  echo "[error] docker compose v2 不可用。下一步：确认 Docker Desktop 已启动并重跑。" >&2
  exit 1
}

for port in 8000 5173; do
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1; then
    echo "[error] 端口 $port 已被占用。下一步：运行 ./scripts/start_all.sh stop 后再启动。" >&2
    exit 1
  fi
done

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

# --- 1) MySQL / Redis 与 ES 检查 -------------------------------------------

echo "==> 启动 MySQL / Redis..."
if ! docker compose up -d; then
  echo "[error] MySQL / Redis 启动失败。下一步：运行 ./scripts/dev_up.sh 或查看 docker compose logs。" >&2
  exit 1
fi

if ! es_healthy; then
  echo "[error] localhost:9200 没有健康的 ES，不能继续报告就绪。下一步：先运行 ./scripts/dev_up.sh 启动项目 ES，或启动外部 ES 后重跑。" >&2
  exit 1
fi
echo "==> 复用 localhost:9200 上的健康 ES"

echo "==> 等待 MySQL / Redis 健康检查..."
if ! wait_for_service_health mysql; then
  echo "[error] MySQL 未通过健康检查。下一步：docker compose logs --tail=100 mysql" >&2
  exit 1
fi
if ! wait_for_service_health redis; then
  echo "[error] Redis 未通过健康检查。下一步：docker compose logs --tail=100 redis" >&2
  exit 1
fi

# --- 2) 后端 --------------------------------------------------------------

echo "==> 启动后端 :8000 (日志 $BACKEND_LOG)"
nohup "$PY" -m uvicorn src.api:app --port 8000 >"$BACKEND_LOG" 2>&1 &
backend_pid=$!
echo "$backend_pid" >"$BACKEND_PID"

backend_ready=false
for _ in $(seq 1 60); do
  if ! kill -0 "$backend_pid" 2>/dev/null; then
    break
  fi
  if curl -fsS --max-time 3 --noproxy '*' \
    http://127.0.0.1:8000/api/ready >/dev/null 2>&1; then
    backend_ready=true
    break
  fi
  sleep 1
done

if [ "$backend_ready" != "true" ]; then
  echo "[error] 后端未通过 /api/ready，MySQL / Redis / Elasticsearch 至少一项未就绪。" >&2
  echo "[error] 请查看 $BACKEND_LOG，末尾 100 行如下：" >&2
  tail -n 100 "$BACKEND_LOG" 2>/dev/null || true
  exit 1
fi
echo "    后端就绪（/api/ready = 200）"

# --- 3) 前端 --------------------------------------------------------------

echo "==> 启动前端 :5173 (日志 $FRONTEND_LOG)"
PATH="$HOME/.local/node/bin:$PATH" \
  nohup npm --prefix frontend run dev >"$FRONTEND_LOG" 2>&1 &
frontend_pid=$!
echo "$frontend_pid" >"$FRONTEND_PID"

frontend_ready=false
for _ in $(seq 1 30); do
  if lsof -nP -iTCP:5173 -sTCP:LISTEN -t >/dev/null 2>&1 \
    && curl -fsS --max-time 2 --noproxy '*' \
      http://localhost:5173/ >/dev/null 2>&1; then
    frontend_ready=true
    break
  fi
  if ! kill -0 "$frontend_pid" 2>/dev/null; then
    break
  fi
  sleep 1
done

if [ "$frontend_ready" != "true" ]; then
  echo "[error] 前端未在 127.0.0.1:5173 就绪。请查看 $FRONTEND_LOG，末尾 100 行如下：" >&2
  tail -n 100 "$FRONTEND_LOG" 2>/dev/null || true
  exit 1
fi

cat <<EOF

────────────────────────────────────────
  TripFlow 已就绪（后端 /api/ready 已通过）

  界面    http://localhost:5173
  后端    http://127.0.0.1:8000
  后端日志 $BACKEND_LOG
  前端日志 $FRONTEND_LOG

  看实时日志：  tail -f logs/backend.log
  停止前后端：  ./scripts/start_all.sh stop
  （MySQL / Redis 等依赖不受 stop 影响，停止方式按 dev_up.sh 的 ES 路径处理）

  一次行程约 2–4 分钟。
────────────────────────────────────────
EOF
