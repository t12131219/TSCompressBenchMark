#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)
out=${1:-"$root/runs/values-v2/elf"}
config=${2:-"$root/examples/elf-f32.json"}
"$root/bin/basebench" check --config "$config"
exec "$root/bin/basebench" run --config "$config" --output "$out"
