#!/usr/bin/env bash
set -euo pipefail

# 调用方须检出全部标签。按版本号排序，只保留稳定版 vX.Y.Z（可带构建元数据）。
number='(0|[1-9][0-9]*)'
stable="^v${number}[.]${number}[.]${number}([+][a-zA-Z0-9-]+([.][a-zA-Z0-9-]+)*)?$"
latest=$(git tag -l 'v*' --sort=version:refname | sed -En "/$stable/p" | tail -n 1)
if [[ -n "$latest" && "$1" == "$latest" ]]; then
  echo 'is_latest=true'
else
  echo 'is_latest=false'
fi
