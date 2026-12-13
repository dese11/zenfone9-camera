#!/bin/sh
# Create the Python venv used by replay/validate/metrics (host: Mesa EGL + GLES2 libraries).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${ZF9_ROOT:-$(git -C "$HERE" rev-parse --path-format=absolute --git-common-dir | sed 's#/\.git$##')}
V=$ROOT/.local/venv-isp-bench
python3 -m venv "$V"
"$V/bin/pip" install -q -r "$HERE/requirements.txt"
echo "venv ready: $V"
