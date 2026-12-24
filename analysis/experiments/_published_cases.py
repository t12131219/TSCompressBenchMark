"""Select canonical experiment records and align their parent windows."""

from collections import Counter, defaultdict, deque
import json

import numpy as np

SUITES = ("Standard-Full", "Modeling-Suite", "Missing-Suite", "Precision-Suite")


def _track(row):
    field_tracks = {"scientific_field": "scientific_field", "3d_temporal_tensor": "temporal_tensor"}
    if row["layout"] in field_tracks:
        return field_tracks[row["layout"]]
    if row["time_semantics"] in {"non_temporal", "shuffled_index"}:
        return "non_temporal"
    if row["representation"] == "tv":
        return "TV"
    return "V-single" if len(row["columns"]) == 1 else "V-multi"


def _standard(rows):
    unique = {}
    for row in sorted(rows, key=lambda r: (-r["row_count"], r["dataset_id"])):
        if row["view"] != "natural_continuous" or row["has_missing"] or row["missing_policy"] != "none":
            continue
        track = _track(row)
        if track in {"V-multi", "TV"} and len(row["columns"]) > 1 and (
                row["columns"] == ["elapsed_ms", "heart_rate"] or
                row["source_dir"] == "TFB-Monash" and row["time_semantics"] == "implicit_uniform_index"):
            continue
        parent = row.get("parent_entity_id") or row["entity_id"]
        source = row["source_dir"]
        bucket = row["size_tier"], row["dtype"], row["numeric_origin"]
        fields = tuple(row["columns"]), tuple(row.get("field_shape") or ())
        unique.setdefault((track, source, parent, fields, bucket), row)
    tracks = defaultdict(lambda: defaultdict(lambda: defaultdict(deque)))
    for (track, source, parent, _, bucket), row in sorted(unique.items(), key=lambda pair: pair[1]["dataset_id"]):
        subject = (row.get("downstream_meta") or {}).get("subject_id") if source == "PAMAP2" else None
        tracks[track, source][bucket][str(subject), parent].append(row)
    for (track, _), buckets in sorted(tracks.items()):
        if track not in {"V-single", "V-multi", "TV"}:
            yield from (row for parents in buckets.values() for queue in parents.values() for row in queue)
            continue
        parent_limit, record_limit = (512, 768) if track == "V-single" else (128, None)
        selected, count = set(), 0
        turns = Counter()
        while buckets and (record_limit is None or count < record_limit):
            for bucket in sorted(buckets):
                parents = buckets[bucket]
                eligible = [p for p in parents if p in selected or len(selected) < parent_limit]
                if not eligible:
                    del buckets[bucket]
                    continue
                parent = min(eligible, key=lambda p: (turns[bucket, p[0]] if p[0] != "None" else 0,
                                                      turns[bucket, p], p))
                turns[bucket, parent[0]] += 1
                turns[bucket, parent] += 1
                selected.add(parent)
                yield parents[parent].popleft()
                count += 1
                if not parents[parent]:
                    del parents[parent]
                if not parents:
                    del buckets[bucket]
                if count == record_limit:
                    break


def _modeling(rows):
    layers = defaultdict(list)
    sources, groups, regimes = Counter(), Counter(), Counter()
    for row in rows:
        if _track(row) == "V-single":
            layers[tuple(row[k] for k in ("domain", "size_tier", "dtype", "numeric_origin"))].append(row)
    remaining = Counter(row["dtype"] for layer in layers.values() for row in layer)
    seen_types = set()

    def eligible(row):
        return sources[row["source_dir"]] < 48 and groups[row["split_group"]] < 4

    def regime(row):
        acf = row.get("acf1")
        return row.get("zero_run_regime"), None if acf is None else int(np.searchsorted((-.5, 0, .5, .9), acf))

    def rank(row):
        return sources[row["source_dir"]], groups[row["split_group"]], regimes[regime(row)], row["dataset_id"]

    def take(key, row):
        layers[key].remove(row)
        sources[row["source_dir"]] += 1
        groups[row["split_group"]] += 1
        regimes[regime(row)] += 1
        seen_types.add(row["dtype"])
        return row

    for dtype in sorted(remaining, key=lambda d: (remaining[d], d)):
        candidates = [(key, row) for key, layer in layers.items() if key[2] == dtype for row in layer if eligible(row)]
        if candidates and dtype not in seen_types:
            yield take(*min(candidates, key=lambda pair: rank(pair[1])))
    while layers and sum(sources.values()) < 512:
        for key in sorted(layers):
            candidates = [row for row in layers[key] if eligible(row)]
            if not candidates:
                del layers[key]
                continue
            yield take(key, min(candidates, key=rank))
            if sum(sources.values()) == 512:
                return


def select_rows(rows, suite):
    if suite in {"Standard-Full", "Modeling-Suite"}:
        standard = _standard(rows)
        return list(_modeling(standard) if suite == "Modeling-Suite" else standard)
    if suite == "Missing-Suite":
        return [row for row in rows if row["pool"] == "missing_suite"]
    if suite == "Precision-Suite":
        return [row for row in rows if row["view"] == "precision_control"]
    return rows


def manifest_rows(manifest):
    return json.loads(manifest.read_text(encoding="utf-8"))["datasets"]
