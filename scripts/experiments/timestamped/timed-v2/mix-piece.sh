#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)
out=${1:-"$root/runs/timed-v2/mix-piece"}
config=${2:-"$root/examples/mix-piece-unit-timestamp-f64.json"}
"$root/bin/basebench" check --config "$config"
exec "$root/bin/basebench" run --config "$config" --output "$out"
