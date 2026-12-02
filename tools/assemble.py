"""Assemble a Linux x86-64 runtime on an Ubuntu 22.04 release host."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import sysconfig


ROOT = Path(__file__).resolve().parents[1]
GLIBC = {"ld-linux-x86-64.so.2", "libc.so.6", "libm.so.6", "libdl.so.2", "libpthread.so.0", "librt.so.1", "libutil.so.1", "libresolv.so.2", "libmvec.so.1"}
ZONEINFO = Path("/usr/share/zoneinfo")


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def tree(source, target, *patterns):
    shutil.copytree(source, target, ignore=shutil.ignore_patterns(*patterns), dirs_exist_ok=True)


def sample_data(destination):
    data = ROOT / "datasets"
    values = "codec-input-fixtures-v2"
    timed = values + "-with-timestamp"
    manifests = [json.loads((data / group / "manifest.json").read_bytes()) for group in (values, timed)]
    parts = {part: item["source_file"] for item in manifests[1]["datasets"] for part in item["files"]}
    keep = {"int32-1var-clean-05mb.csv", "int32-4var-clean-05mb.csv", "uint16-4var-clean-05mb.csv"}
    keep.update(f"float32-1var-clean-05mb.{ext}" for ext in ("csv", "txt", "npy"))
    for p in sorted((ROOT / "examples").glob("*.json")):
        entry = json.loads(p.read_bytes()).get("input", {})
        if "fixture" in entry:
            keep.add(entry["fixture"]["dataset"])
        time_axis = entry.get("time_axis") or {}
        inputs = [entry["source"]] if "source" in entry else []
        if time_axis.get("op") == "add_external":
            inputs.append(time_axis)
        for source in inputs:
            path = (p.parent / source["path"]).resolve()
            relative = path.relative_to(data.resolve())
            if relative.parts[0] in {values, timed}:
                keep.add(parts.get(path.name, path.name))
            else:
                copy(path, destination / relative)
    manifest_hash = None
    for index, group in enumerate((values, timed)):
        doc = manifests[index]
        files = [r for r in doc["files"] if r.get("source_file", r["file"]) in keep]
        doc.update(files=files, file_count=len(files), counts_by_format=dict(Counter(r["format"] for r in files)))
        if "total_data_bytes" in doc:
            doc["total_data_bytes"] = sum(r["bytes"] for r in files)
        if "total_rows" in doc:
            doc["total_rows"] = sum(r["rows"] for r in files)
        if index:
            datasets = [d for d in doc["datasets"] if d["source_file"] in keep]
            doc.update(datasets=datasets, logical_dataset_count=len(datasets),
                       partitioned_dataset_count=sum(len(d["files"]) > 1 for d in datasets))
            doc["source"]["manifest_sha256"] = manifest_hash
        for file in files:
            copy(data / group / file["file"], destination / group / file["file"])
        payload = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        (destination / group / "manifest.json").write_bytes(payload)
        if not index:
            manifest_hash = sha256(payload).hexdigest()


def common(destination):
    for name in ("basebench", "bin", "configs", "examples", "licenses", "docs"):
        if (ROOT / name).is_dir():
            tree(ROOT / name, destination / name, "__pycache__", "bundled-runtime")
    for name in ("experiments", "workflows"):
        tree(ROOT / "scripts" / name, destination / "scripts" / name)
    for name in ("README.md", "scripts/README.md"):
        if (ROOT / name).is_file():
            copy(ROOT / name, destination / name)
    sample_data(destination / "datasets")


def install_libraries(build, destination):
    libs = sorted(p for p in (build / "native/codecs").rglob("*.so*")
                  if p.name.endswith(".so") or ".so." in p.name)
    if not libs:
        raise RuntimeError(f"there are no shared codec libraries in {build}")
    names = {p.name for p in libs}
    if len(names) != len(libs):
        raise RuntimeError("more than one codec library has the same installed filename")
    for p in libs:
        copy(p, destination / p.name)
    return libs


def system_libraries(binaries, codec_libraries, destination):
    env = dict(os.environ, LC_ALL="C")
    env.pop("LD_LIBRARY_PATH", None)
    libraries = {}
    codecs = {path.name for path in codec_libraries}
    for binary in binaries:
        text = subprocess.check_output(["ldd", binary], env=env, text=True)
        for line in text.splitlines():
            name, arrow, target = line.partition(" => ")
            if not arrow:
                continue
            name = name.strip()
            if target.strip() == "not found":
                raise RuntimeError(f"{binary} requires {name}, which is not installed")
            if name in GLIBC or name in codecs:
                continue
            path = Path(target.strip().rsplit(" (", 1)[0])
            if name in libraries and libraries[name].resolve() != path.resolve():
                raise RuntimeError(f"multiple libraries resolve to {name}")
            libraries[name] = path
    for name, path in sorted(libraries.items()):
        copy(path, destination / name)
    return libraries.values()


def package_owner(path):
    # The loader may report /lib while dpkg records /usr/lib, or the reverse.
    paths = [path, path.resolve()]
    if path.is_relative_to("/usr/lib"):
        paths.append(Path("/lib") / path.relative_to("/usr/lib"))
    elif path.is_relative_to("/lib"):
        paths.append(Path("/usr") / path.relative_to("/"))
    for candidate in dict.fromkeys(paths):
        result = subprocess.run(["dpkg-query", "-S", candidate], capture_output=True, text=True)
        if result.returncode == 0:
            return result.stdout.splitlines()[0].split(": ", 1)[0].split(":", 1)[0]
    raise RuntimeError(f"no installed package owns {path}")


def runtime(destination, build):
    common(destination)
    target = destination / "runtime"
    python = Path(sys.executable).resolve()
    stdlib = Path(sysconfig.get_path("stdlib"))
    copy(python, target / "bin/python3")
    tree(stdlib, target / "lib" / stdlib.name, "*.pyc", "__pycache__",
         "site-packages", "dist-packages", "sitecustomize.py", "config-*")
    shutil.copytree(ZONEINFO, target / "share/zoneinfo", symlinks=True,
                    ignore=shutil.ignore_patterns("localtime"))
    libs = install_libraries(build, target / "lib")
    extensions = sorted((stdlib / "lib-dynload").glob("*.so"))
    external = system_libraries([python, *extensions, *libs], libs, target / "lib")
    packages = {package_owner(path) for path in (python, stdlib / "os.py", ZONEINFO, *external)}
    major, minor = sys.version_info[:2]
    packages.add(f"libpython{major}.{minor}-stdlib")
    for name in sorted(packages):
        copyright_file = Path("/usr/share/doc") / name / "copyright"
        copy(copyright_file, destination / "licenses/bundled-runtime" / f"{name}.txt")
    for directory in sorted((ROOT / "native/codecs").rglob("licenses")):
        if directory.parent.parent == ROOT / "native/codecs" or directory.parent.parent == ROOT / "native/codecs/xor":
            tree(directory, destination / "licenses/codecs" / directory.parent.name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--build-dir", type=Path, default=ROOT / "build")
    args = parser.parse_args()
    host = platform.freedesktop_os_release()
    if (os.uname().machine != "x86_64" or sys.version_info[:2] != (3, 10)
            or (host.get("ID"), host.get("VERSION_ID")) != ("ubuntu", "22.04")):
        parser.error("assemble the release on Ubuntu 22.04 x86-64 with system Python 3.10")
    destination = args.output.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    runtime(destination, args.build_dir.resolve())


if __name__ == "__main__":
    main()
