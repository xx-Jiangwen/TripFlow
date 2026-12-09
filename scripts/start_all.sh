#!/usr/bin/env bash
# 一键起 TripFlow 全栈：Docker 三件套 + 后端 FastAPI(8000) + 前端 Vite(5173)
#
# 用法：
#   ./scripts/start_all.sh          # 起全部，日志写到 logs/ 并在前台 tail
#   ./scripts/start_all.sh stop     # 停后端与前端（Docker 三件套保持运行）
#
# 与 dev_up.sh 的分工：dev_up.sh 负责**首次**准备（拉 IK 插件、构建 ES 镜像、
# 建索引），本脚本负责**日常启动**。已经跑过一次 dev_up.sh 的话，日常用这个。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

LOG_DIR="$ROOT/logs"
PID_DIR="$ROOT/logs"
BACKEND_LOG="$LOG_DIR/backend.log"
FRONTEND_LOG="$LOG_DIR/frontend.log"
BACKEND_PID="$PID_DIR/backend.pid"
FRONTEND_PID="$PID_DIR/frontend.pid"

# 本机 Node 装在 ~/.local/node（无 brew），非 login shell 时不在 PATH 上。
NODE_BIN="$HOME/.local/node/bin"
PY="$ROOT/.venv/bin/python"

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

[ -x "$PY" ] || { echo "[error] 找不到 $PY，先建虚拟环境" >&2; exit 1; }

if ! docker info >/dev/null 2>&1; then
  echo "[error] Docker 引擎没响应。先打开 Docker Desktop，等鲸鱼图标稳定。" >&2
  exit 1
fi

if [ ! -f "$ROOT/.env" ]; then
  echo "[error] 缺少 .env（存 DASHSCOPE_API_KEY 等）。参考 .env.example 补齐。" >&2
  exit 1
fi

# --- 1) Docker 三件套 ------------------------------------------------------
# 容器是 restart: unless-stopped：Docker Desktop 启动后会自动拉起，通常无需干预。
echo "==> 检查 Docker 三件套..."
docker compose up -d 2>&1 | tail -5

echo "==> 等待服务健康..."
for _ in $(seq 1 60); do
  unhealthy="$(docker compose ps --format json 2>/dev/null \
    | grep -c '"Health":"starting"' || true)"
  [ "$unhealthy" = "0" ] && break
  sleep 2
done
docker compose ps --format 'table {{.Name}}\t{{.Status}}'

# --- 2) 后端 --------------------------------------------------------------

if lsof -nP -iTCP:8000 -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "[warn] 8000 已被占用，先跑 ./scripts/start_all.sh stop" >&2
else
  echo "==> 启动后端 :8000 (日志 $BACKEND_LOG)"
  nohup "$PY" -m uvicorn src.api:app --port 8000 >"$BACKEND_LOG" 2>&1 &
  echo $! >"$BACKEND_PID"
  for _ in $(seq 1 30); do
    curl -fsS --noproxy '*' http://127.0.0.1:8000/api/health >/dev/null 2>&1 && break
    sleep 1
  done
  curl -fsS --noproxy '*' http://127.0.0.1:8000/api/health >/dev/null 2>&1 \
    && echo "    后端就绪" \
    || { echo "[error] 后端没起来，看 $BACKEND_LOG" >&2; exit 1; }
fi

# --- 3) 前端 --------------------------------------------------------------

if lsof -nP -iTCP:5173 -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "[warn] 5173 已被占用；若显示的不是 http://localhost:5173 而是 5174，"
  echo "       说明有个旧 Vite 还在跑，先 ./scripts/start_all.sh stop"
else
  echo "==> 启动前端 :5173 (日志 $FRONTEND_LOG)"
  PATH="$NODE_BIN:$PATH" nohup npm --prefix frontend run dev >"$FRONTEND_LOG" 2>&1 &
  echo $! >"$FRONTEND_PID"
  sleep 5
fi

cat <<EOF

────────────────────────────────────────
  TripFlow 已就绪

  界面    http://localhost:5173
  后端    http://127.0.0.1:8000
  后端日志 $BACKEND_LOG
  前端日志 $FRONTEND_LOG

  看实时日志：  tail -f logs/backend.log
  停止前后端：  ./scripts/start_all.sh stop
  （Docker 三件套不受 stop 影响，需要停用 docker compose down）

  一次行程约 2–4 分钟。
────────────────────────────────────────
EOF
