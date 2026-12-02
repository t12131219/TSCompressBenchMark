#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
mode=$1
shift
suite_args=()
report_args=()
output=${BASEBENCH_OUTPUT:-}
report_output=${BASEBENCH_REPORT_OUTPUT:-}
preview=false
configured=false
selection_set=false
has_type=false
has_processing=false
metrics=${BASEBENCH_METRICS:-}
sort_by=${BASEBENCH_SORT_BY:-}
group_by=${BASEBENCH_GROUP_BY:-}
format=${BASEBENCH_FORMAT:-csv}
format_set=${BASEBENCH_FORMAT:+true}
format_set=${format_set:-false}
while (($#)); do
    option=${1%%=*}
    case $option in
        --metrics|--sort-by|--group-by|--format|--report-output|--output)
            if [[ $1 == *=* ]]; then
                value=${1#*=}
            else
                if (($# < 2)); then
                    printf '%s requires a value\n' "$option" >&2
                    exit 2
                fi
                value=$2
                shift
            fi
            case $option in
                --output) output=$value ;;
                --report-output) report_output=$value ;;
                --metrics) metrics=$value ;;
                --sort-by) sort_by=$value ;;
                --group-by) group_by=$value ;;
                --format) format=$value; format_set=true ;;
            esac
            ;;
        *)
            case $option in
                --preview) preview=true ;;
                --config) configured=true ;;
                --all|--selection) selection_set=true ;;
                --type) has_type=true ;;
                --processing-input) has_processing=true ;;
            esac
            suite_args+=("$1")
            ;;
    esac
    shift
done
if ! "$configured"; then
    case $mode in
        all)
            if ! "$selection_set" && [[ -z ${BASEBENCH_SELECTION:-}${BASEBENCH_ALL:-} ]]; then
                suite_args+=(--all)
            fi ;;
        lossy|lossless)
            if ! "$has_type" && [[ -z ${BASEBENCH_TYPE:-} ]]; then
                suite_args+=(--type "$mode")
            fi ;;
        stream)
            if ! "$has_processing" && [[ -z ${BASEBENCH_PROCESSING_INPUT:-} ]]; then
                suite_args+=(--processing-input stream)
            fi ;;
    esac
fi
if [[ -n $output ]]; then
    suite_args+=(--output "$output")
fi
[[ -z $metrics ]] || report_args+=(--metrics "$metrics")
[[ -z $sort_by ]] || report_args+=(--sort-by "$sort_by")
[[ -z $group_by ]] || report_args+=(--group-by "$group_by")
if "$format_set"; then
    report_args+=(--format "$format")
fi
new_output=false
if [[ -n $output && ! -e $output ]]; then
    new_output=true
fi
status=0
"$root/bin/basebench" suite "${suite_args[@]}" || status=$?
if ! "$preview" && "$new_output" && [[ -f $output/records.json ]] && ((${#report_args[@]} || ${#report_output})); then
    "$root/bin/basebench" report --run "$output" --output "${report_output:-$output/compare.$format}" "${report_args[@]}" || status=$?
fi
exit "$status"
