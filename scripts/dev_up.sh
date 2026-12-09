#!/usr/bin/env bash
# 一条命令起本地依赖：拉 IK → 构建 ES 镜像 → 起三件套 → 等健康 → 建索引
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

./scripts/fetch_ik.sh
docker compose up -d --build

echo "等待 ES 健康检查（最长 180s）..."
for _ in $(seq 1 90); do
  if curl -fsS "http://localhost:9200/_cluster/health?wait_for_status=yellow&timeout=3s" >/dev/null 2>&1; then
    echo "ES 就绪"
    break
  fi
  sleep 2
done

if ! curl -fsS http://localhost:9200 >/dev/null 2>&1; then
  echo "[error] ES 180s 内没起来，看日志：docker compose logs --tail=100 es" >&2
  exit 1
fi

PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"
"$PY" scripts/init_es.py

echo
docker compose ps
echo
echo "Redis  localhost:6379"
echo "MySQL  localhost:3306 (root/tripflow, db=tripflow)"
echo "ES     localhost:9200"
