#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
repo_root="$(cd -- "$script_dir/.." && pwd -P)"
target="$repo_root/data/xhs_travel_dataset"

if [[ -e "$target" || -L "$target" ]]; then
  echo "跳过：$target 已存在"
  exit 0
fi

source_path="${TRIPFLOW_XHS_DATASET_SOURCE:-${TRIPFLOW_XHS_DIR:-}}"
if [[ -z "$source_path" ]]; then
  common_dir="$(
    git -C "$repo_root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true
  )"
  if [[ -z "$common_dir" ]]; then
    echo "无法定位主检出；请设置 TRIPFLOW_XHS_DATASET_SOURCE" >&2
    exit 1
  fi
  main_root="$(cd -- "$common_dir/.." && pwd -P)"
  source_path="$main_root/data/xhs_travel_dataset"
fi

if [[ ! -d "$source_path" ]]; then
  echo "数据集目录不存在：$source_path" >&2
  exit 1
fi
source_path="$(cd -- "$source_path" && pwd -P)"

mkdir -p "$repo_root/data"
ln -s "$source_path" "$target"
echo "已创建软链：$target -> $source_path"
