"""Select available Linux CPUs and convert CPU affinity specifications."""

from collections.abc import Sequence
import os
from pathlib import Path
import re


_CPU_SYSFS = Path("/sys/devices/system/cpu")


def select_physical_cores(count: int, *, socket: int = 0) -> tuple[int, ...]:
    """Select one allowed logical CPU per physical core on the given socket."""
    if count < 1:
        raise ValueError("count must be positive")
    allowed = sorted(os.sched_getaffinity(0))
    selected = {}
    try:
        for cpu in allowed:
            topology = _CPU_SYSFS / f"cpu{cpu}" / "topology"
            package = int((topology / "physical_package_id").read_text())
            core = int((topology / "core_id").read_text())
            if package == socket:
                selected.setdefault(core, cpu)
            if len(selected) == count:
                return tuple(selected.values())
    except (OSError, ValueError):
        if len(allowed) >= count:
            return tuple(allowed[:count])
    raise ValueError(f"fewer than {count} physical cores available on socket {socket}")


def select_physical_core_groups(count: int, *, group_size: int = 1,
                                socket: int | None = None) -> tuple[tuple[int, ...], ...]:
    """Select disjoint groups of allowed physical cores, preferring single-socket placement.

    One logical CPU is chosen per physical core so sibling hyperthreads never share
    a group or collide across workers. If ``socket`` is given, that socket is used
    first before overflowing to other allowed sockets.
    """
    if count < 1 or group_size < 1:
        raise ValueError("count and group_size must be positive")
    allowed = sorted(os.sched_getaffinity(0))
    by_socket: dict[int, dict[int, int]] = {}
    try:
        for cpu in allowed:
            topology = _CPU_SYSFS / f"cpu{cpu}" / "topology"
            package = int((topology / "physical_package_id").read_text())
            core = int((topology / "core_id").read_text())
            by_socket.setdefault(package, {}).setdefault(core, cpu)
        socket_order = sorted(by_socket)
        if socket is not None and socket in by_socket:
            socket_order = [socket, *(pkg for pkg in socket_order if pkg != socket)]
        groups: list[tuple[int, ...]] = []
        remainder: list[int] = []
        for pkg in socket_order:
            cpus = list(by_socket[pkg].values())
            full = (len(cpus) // group_size) * group_size
            for start in range(0, full, group_size):
                groups.append(tuple(cpus[start:start + group_size]))
                if len(groups) == count:
                    return tuple(groups)
            remainder.extend(cpus[full:])
        for start in range(0, (len(remainder) // group_size) * group_size, group_size):
            groups.append(tuple(remainder[start:start + group_size]))
            if len(groups) == count:
                return tuple(groups)
        total = sum(len(cores) for cores in by_socket.values())
    except (OSError, ValueError):
        total = len(allowed)
        needed = count * group_size
        if total >= needed:
            return tuple(tuple(allowed[i:i + group_size]) for i in range(0, needed, group_size))
    raise ValueError(f"need {count * group_size} physical cores ({count}x{group_size}), found {total}")


def parse_affinity_spec(spec: str | None) -> tuple[int, ...] | None:
    """Parse a comma-separated list of CPU numbers or inclusive ranges."""
    if spec is None:
        return None
    cores = set()
    for part in spec.split(","):
        match = re.fullmatch(r"([0-9]+)(?:-([0-9]+))?", part.strip())
        if match is None:
            raise ValueError(f"invalid CPU affinity: {spec!r}")
        first = int(match[1])
        last = int(match[2]) if match[2] is not None else first
        if last < first:
            raise ValueError(f"invalid CPU affinity range: {part!r}")
        cores.update(range(first, last + 1))
    return tuple(sorted(cores))


def format_affinity(cores: Sequence[int] | None) -> str | None:
    """Format a CPU set with inclusive ranges for consecutive CPU numbers."""
    if cores is None:
        return None
    parts = []
    for cpu in sorted(set(cores)):
        if parts and parts[-1][1] + 1 == cpu:
            parts[-1][1] = cpu
        else:
            parts.append([cpu, cpu])
    return ",".join(str(first) if first == last else f"{first}-{last}" for first, last in parts)
