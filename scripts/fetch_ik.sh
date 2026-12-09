#!/usr/bin/env bash
# 下载 IK 分词插件包到 docker/ik.zip —— 镜像构建时 COPY 进去用。
#
# 为什么单独一步：容器运行时装插件需要把 zip 从宿主机挂进去，而 macOS 的 /home
# 是只读 autofs，路径写死必挂不上；放到构建期后运行期零依赖。
#
# 用法：IK_VERSION=8.19.23 ./scripts/fetch_ik.sh
# 注意：IK 版本必须与 ES 版本一致（plugin-descriptor.properties 里写死了
#       elasticsearch.version），否则插件加载期报 "was built for ... version"。
set -euo pipefail

IK_VERSION="${IK_VERSION:-8.19.23}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/docker/ik.zip"
URL="https://get.infini.cloud/elasticsearch/analysis-ik/${IK_VERSION}"

case "$IK_VERSION" in
  8.19.23) EXPECT="53450ae33d9d19d544354c616fa43f32667af25874a95c76e145172b8e32f254" ;;
  8.19.13) EXPECT="56cb1f82e2dbec3d20b989f90df36ae156b00e1ff29c7125caffcced371001ec" ;;
  *)       EXPECT="" ;;
esac

sha256() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d' ' -f1
  else
    shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

mkdir -p "$ROOT/docker"

if [ -f "$DEST" ] && [ -n "$EXPECT" ] && [ "$(sha256 "$DEST")" = "$EXPECT" ]; then
  echo "docker/ik.zip 已存在且校验通过（IK ${IK_VERSION}），跳过下载"
  exit 0
fi

echo "下载 IK ${IK_VERSION}: $URL"
curl -fsSL --retry 5 --retry-delay 2 -o "$DEST.part" "$URL"

ACTUAL="$(sha256 "$DEST.part")"
if [ -n "$EXPECT" ] && [ "$ACTUAL" != "$EXPECT" ]; then
  rm -f "$DEST.part"
  echo "sha256 校验失败：期望 $EXPECT，实际 $ACTUAL" >&2
  exit 1
fi
if [ -z "$EXPECT" ]; then
  echo "未知版本 ${IK_VERSION}，未做校验（实际 sha256=$ACTUAL），请自行确认" >&2
fi

mv "$DEST.part" "$DEST"
echo "OK: docker/ik.zip  sha256=$ACTUAL"
