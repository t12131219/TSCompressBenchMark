#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
exec "$root/bin/basebench" recover --run "${1:?run directory required}" --output "${2:?output path required}"
