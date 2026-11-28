#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out=${1:-"$root/runs/qabba"}
"$root/bin/basebench" train --config "${2:-"$root/examples/qabba-train.json"}" --output "$out/model"
exec "$root/bin/basebench" run --config "${3:-"$root/examples/qabba-model-f64.json"}" --model "$out/model/model.bin" --output "$out/inference"
