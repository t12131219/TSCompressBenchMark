"""Collect optional Linux hardware counters with perf stat."""

import os
import subprocess
import sys


EVENTS = ("cycles", "instructions", "branch-instructions", "branch-misses", "LLC-loads", "LLC-load-misses")


def parse_perf_stat(output, logical_value_bytes=None):
    """Parse perf stat -x ';' output, retaining None for unavailable events."""
    counts = dict.fromkeys(EVENTS)
    for line in output.splitlines():
        fields = line.split(";")
        if len(fields) < 3:
            continue
        event = fields[2].strip().split(":", 1)[0]
        if event not in counts:
            continue
        try:
            counts[event] = int(fields[0].strip())
        except ValueError:
            continue

    def ratio(numerator, denominator):
        value = counts[numerator]
        return value / denominator if value is not None and denominator and denominator > 0 else None

    return {"status": "ok" if any(value is not None for value in counts.values()) else "unavailable",
            "counters": counts, "ipc": ratio("instructions", counts["cycles"]),
            "branch_miss_rate": ratio("branch-misses", counts["branch-instructions"]),
            "llc_miss_per_byte": ratio("LLC-load-misses", logical_value_bytes)}


def run_perf_stat(command, *, logical_value_bytes=None, cpu=None, cwd=None):
    """Run a command under perf, optionally pinned to one CPU."""
    missing = parse_perf_stat("", logical_value_bytes)
    if not sys.platform.startswith("linux"):
        return dict(missing, reason="perf stat requires Linux")
    args = ["perf", "stat", "--no-big-num", "-x", ";", "-e", ",".join(EVENTS), "--", *map(str, command)]
    if cpu is not None:
        args = ["taskset", "-c", str(cpu), *args]
    try:
        result = subprocess.run(args, cwd=cwd, env={**os.environ, "LC_ALL": "C"}, text=True, capture_output=True)
    except OSError as exc:
        return dict(missing, reason=str(exc))
    parsed = parse_perf_stat(result.stderr, logical_value_bytes)
    if parsed["status"] == "unavailable":
        parsed["reason"] = result.stderr.strip() or "hardware events are unavailable"
    elif result.returncode:
        parsed.update(status="failed", reason=result.stderr.strip())
    return dict(parsed, returncode=result.returncode)
