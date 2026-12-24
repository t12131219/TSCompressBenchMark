from __future__ import annotations
import gzip, json, shutil, tarfile
from pathlib import Path

_MODES = {"inspect", "archive-and-prune", "prune-verified"}

def _valid_header(path):
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8") as handle: return bool(handle.readline().strip())
        with path.open(encoding="utf-8") as handle: return bool(handle.readline().strip())
    except (OSError, gzip.BadGzipFile): return False

def _verified(runs):
    parent = runs.parent
    for path in (parent / "chunk.csv", parent / "chunk_wide.csv"):
        if path.is_file() and path.stat().st_size > 0 and _valid_header(path): return True
    grand = parent.parent
    for path in grand.glob("*_wide.csv.gz"):
        if path.stat().st_size > 0 and _valid_header(path): return True
    for path in grand.glob("*.csv.gz"):
        if path.stat().st_size > 0 and _valid_header(path): return True
    return False

def _group(runs):
    parent = runs.parent
    if parent.name.startswith("chunk_") and any(parent.parent.glob("*.csv.gz")):
        return parent.parent
    return parent

def _failed_records(runs):
    for path in sorted(runs.glob("case-*/row.json")):
        try: saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError): continue
        if saved.get("row", {}).get("status") == "failed": yield saved

def compact_directory(input_dir: Path, *, mode: str = "inspect", yes: bool = False) -> dict:
    if mode not in _MODES: raise ValueError(f"unsupported compaction mode: {mode}")
    root = Path(input_dir); runs_dirs = sorted(p for p in root.rglob("*_runs") if p.is_dir()); verified = [p for p in runs_dirs if _verified(p)]; unverified = [p for p in runs_dirs if p not in verified]
    groups = {}
    for path in verified: groups.setdefault(str(_group(path)), []).append(path)
    reclaim = sum(sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) for path in verified)
    report = {"status": "passed", "mode": mode, "dry_run": mode == "inspect" or not yes, "modified": False, "input": str(root), "runs_dirs_total": len(runs_dirs), "verified_runs_dirs": len(verified), "unverified_runs_dirs": len(unverified), "approx_case_dirs": sum(sum(1 for _ in p.glob("case-*")) for p in runs_dirs), "reclaimable_bytes": reclaim, "groups": [{"path": key, "runs_dirs": len(value)} for key, value in groups.items()], "unverified_paths": [str(p) for p in unverified]}
    if report["dry_run"]: return report
    if mode == "archive-and-prune":
        for group_name, paths in groups.items():
            group = Path(group_name); group.mkdir(parents=True, exist_ok=True); members = []
            archive = group / f"{group.name}_runs_archive.tar.gz"; tmp = archive.with_name(archive.name + ".tmp")
            with tarfile.open(tmp, "w:gz") as tar:
                for runs in paths:
                    for file in runs.rglob("*"):
                        if file.is_file(): tar.add(file, arcname=str(file.relative_to(group))); members.append(file)
            with tarfile.open(tmp, "r:gz") as tar:
                if members and not tar.getmembers(): raise RuntimeError(f"archive verification failed: {tmp}")
            tmp.replace(archive)
            records = [record for runs in paths for record in _failed_records(runs)]
            if records:
                target = group / "failed_cases.jsonl.gz"; tmpf = target.with_name(target.name + ".tmp")
                with gzip.open(tmpf, "wt", encoding="utf-8") as handle:
                    for record in records: handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                tmpf.replace(target)
            for runs in paths: shutil.rmtree(runs)
    else:
        for group_name, paths in groups.items():
            group = Path(group_name)
            records = [record for runs in paths for record in _failed_records(runs)]
            if records:
                group.mkdir(parents=True, exist_ok=True)
                target = group / "failed_cases.jsonl.gz"
                existing = []
                if target.is_file():
                    try:
                        with gzip.open(target, "rt", encoding="utf-8") as handle:
                            existing = [line for line in handle if line.strip()]
                    except (OSError, EOFError, gzip.BadGzipFile):
                        existing = []
                seen = set(existing)
                tmp = target.with_name(target.name + ".tmp")
                with gzip.open(tmp, "wt", encoding="utf-8") as handle:
                    for line in existing:
                        handle.write(line)
                    for record in records:
                        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
                        if line not in seen:
                            handle.write(line)
                            seen.add(line)
                tmp.replace(target)
            for runs in paths:
                shutil.rmtree(runs)
    report["modified"] = True; report["dry_run"] = False
    return report
