#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
exec /usr/bin/python3 -I -S -B "$root/tools/assemble.py" \
    --build-dir "${BUILD_DIR:-$root/build}" --output "${1:-$root/dist/local-linux-x86_64}"
