#!/usr/bin/env bash
# 在可联网的 Linux 机器上打包全部依赖，供医院内网离线安装。
# 需在与医院主机相同的操作系统、CPU 架构和 Python 版本上执行，pip 才会下到可用的 wheel。
# 用法：bash deploy/fetch_wheels.sh [输出目录，默认 deploy/wheels]
set -euo pipefail

cd "$(dirname "$0")"
if [ -z "${PYTHON:-}" ]; then
  if command -v python3 >/dev/null 2>&1; then PYTHON=python3; else PYTHON=python; fi
fi
OUT=${1:-wheels}
MIRROR=${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple}

"$PYTHON" -m pip download -r requirements.txt -d "$OUT" -i "$MIRROR"

echo
echo "已下载到 $(pwd)/$OUT"
echo "医院主机上执行："
echo "  $PYTHON -m pip install --no-index --find-links $OUT -r requirements.txt"
