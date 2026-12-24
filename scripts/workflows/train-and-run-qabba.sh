#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out=${1:-"$root/runs/qabba"}
"$root/bin/tscb" train --config "${2:-"$root/examples/qabba-train.json"}" --output "$out/model"
exec "$root/bin/tscb" run --config "${3:-"$root/examples/qabba-model-f64.json"}" --model "$out/model/model.bin" --output "$out/inference"
