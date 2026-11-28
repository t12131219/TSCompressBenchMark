#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)
out=${1:-"$root/runs/values-v2/sprintz"}
config=${2:-"$root/examples/sprintz-delta-u16.json"}
"$root/bin/basebench" check --config "$config"
exec "$root/bin/basebench" run --config "$config" --output "$out"
