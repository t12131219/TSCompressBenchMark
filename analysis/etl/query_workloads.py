"""Generate repeatable row-index queries for long published series."""

from collections import defaultdict, deque
import json
from pathlib import Path

import numpy as np


_SELECTIVITIES = (0.001, 0.01, 0.10)
_AGGREGATIONS = ('MIN', 'MAX', 'AVG', 'SUM')


def generate(root, entries, *, seed=42):
    """Write zero-based point queries and half-open row windows [start, stop)."""
    rng = np.random.default_rng(seed)
    groups = defaultdict(deque)
    seen = set()
    for entry in sorted(entries, key=lambda e: (e['dataset_id'], e['representation'])):
        rep = entry['representation']
        if (rep not in ('v', 'tv') or entry['size_tier'] not in ('S3_long', 'S4_ultralong')
                or entry.get('pool', 'main') != 'main' or entry['row_count'] < 1):
            continue
        key = (entry['dataset_id'], rep)
        if key not in seen:
            groups[rep, entry['domain'], entry['dtype']].append(entry)
            seen.add(key)
    # Alternate representations and visit distinct domains and dtypes before repeats.
    queues = {}
    for rep in ('v', 'tv'):
        keys = sorted(k for k in groups if k[0] == rep)
        queues[rep] = deque(groups[keys[i]] for i in rng.permutation(len(keys)))
    workloads = []
    while len(workloads) < 24 and any(queues.values()):
        for queue in queues.values():
            if not queue or len(workloads) == 24:
                continue
            group = queue.popleft()
            entry = group.popleft()
            if group:
                queue.append(group)
            n = entry['row_count']

            def windows(selectivity, count):
                width = max(1, round(n * selectivity))
                starts = rng.integers(0, n - width + 1, size=count).tolist()
                return [dict(start=start, stop=start + width) for start in starts]

            ranges = {str(p): windows(p, 20) for p in _SELECTIVITIES}
            aggregations = [dict(window, operation=op) for op in _AGGREGATIONS for window in windows(0.01, 5)]
            workloads.append(dict(dataset_id=entry['dataset_id'], representation=entry['representation'],
                                  path=entry.get('path'), row_count=n, domain=entry['domain'], dtype=entry['dtype'],
                                  point_indices=rng.choice(n, size=100, replace=n < 100).tolist(),
                                  range_windows=ranges, aggregation_windows=aggregations))
    path = Path(root) / 'query_workloads.json'
    path.write_text(json.dumps(dict(seed=seed, workloads=workloads), indent=2) + '\n', encoding='utf-8')
    return path
