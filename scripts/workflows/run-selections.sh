#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output="$root/runs/selections"
config="$root/configs/suites/selections.json"
if [ "$#" -gt 0 ] && [ "${1#--}" = "$1" ]; then
    output=$1
    shift
fi
if [ "$#" -gt 0 ] && [ "${1#--}" = "$1" ]; then
    config=$1
    shift
fi
exec "$root/bin/basebench" suite --config "$config" --output "$output" "$@"
