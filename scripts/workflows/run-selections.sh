#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
exec "$root/bin/basebench" suite --config "${2:-"$root/configs/suites/selections.json"}" --output "${1:-"$root/runs/selections"}"
