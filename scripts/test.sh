#!/bin/sh
set -eu
root=$(CDPATH= cd -- "${0%/*}/.." && pwd)
if [ -n "${BUILD_DIR:-}" ]; then
    BUILD_DIR=$(CDPATH= cd -- "$BUILD_DIR" && pwd)
    export BUILD_DIR
fi
cd "$root"
exec python3 -E -S -B -m unittest discover -s tests -t . "$@"
