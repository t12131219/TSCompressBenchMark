#!/usr/bin/env python3
"""Build the isolated shared libraries from local sources and unified diffs."""

import os
from pathlib import Path
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
NATIVE = HERE.parents[1] / "native" / "codecs"
FAMILIES = {
    "plr": {"patched": "optimal_plr_ldouble"},
    "neats": {"patched": "neats_leats_int64"},
    "mixsim": {"patched": "mixsim_double_eps"},
    "timeseries": {"patched": "pmcmr_swing_f64"},
    "camel": {"safe_reject": "camel_safe_reject", "ext": "camel_ext"},
}


def run(*args, cwd=None, **kwargs):
    subprocess.run(args, cwd=cwd, check=True, **kwargs)


def numeric():
    prefix = BUILD / "numeric"
    env = dict(os.environ, CC="gcc", CFLAGS="-O2 -fPIC")
    for name, flags in (
        ("gmp", ["--with-pic"]),
        ("mpfr", [f"--with-gmp={prefix}", "--disable-maintainer-mode"]),
    ):
        if (prefix / "lib" / f"lib{name}.a").is_file():
            continue
        source = NATIVE / "plr-native" / "vendor" / name
        work = BUILD / name
        work.mkdir(exist_ok=True)
        log = BUILD / f"{name}.log"
        try:
            with log.open("w") as out:
                kwargs = dict(cwd=work, env=env, stdout=out, stderr=subprocess.STDOUT)
                run("sh", source / "configure", f"--prefix={prefix}",
                    "--enable-static", "--disable-shared", *flags, **kwargs)
                run("make", "-j4", **kwargs)
                run("make", "install", **kwargs)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"{name} build failed; see {log}") from exc
    return prefix


def library(family, variant):
    return BUILD / f"{family}-{variant}.so"


def stage(family, variant, patch):
    upstream = NATIVE / f"{family}-native"
    if patch is None:
        return upstream
    src = BUILD / "sources" / f"{family}-{variant}"
    if src.exists():
        shutil.rmtree(src)
    for name in ("src", "include", "core", "adapter"):
        if (upstream / name).is_dir():
            shutil.copytree(upstream / name, src / name)
    with (HERE / "patches" / f"{patch}.patch").open() as diff:
        run("patch", "--batch", "--fuzz=0", "-s", "-p1", cwd=src, stdin=diff)
    return src


def build_all():
    BUILD.mkdir(exist_ok=True)
    prefix = numeric()
    flags = ["-O3", "-fPIC", "-fno-fast-math", "-ffp-contract=off"]
    zstd = NATIVE / "mixsim-native/vendor/zstd/lib"
    fft = NATIVE / "timeseries-native/vendor/pocketfft"
    deps = BUILD / "objects"
    deps.mkdir(exist_ok=True)

    def objects(compiler, files, *options):
        result = []
        for source in files:
            dest = deps / (source.name + ".o")
            run(compiler, *flags, *options, "-c", source, "-o", dest)
            result.append(dest)
        return result

    asm = zstd / "decompress/huf_decompress_amd64.S"
    zstd_objects = objects("gcc", [*sorted(zstd.glob("*/*.c")), asm], "-I", zstd)
    ts_objects = objects("g++", [NATIVE / "timeseries-native/src" / f for f in ("haar.cc", "spectrum.cc")],
                         "-std=c++20", "-DTS_C_ONLY", "-DPOCKETFFT_NO_MULTITHREADING", "-I", fft,
                         "-I", NATIVE / "timeseries-native/include")
    for family, variants in FAMILIES.items():
        for variant, patch in {"orig": None, **variants}.items():
            src = stage(family, variant, patch)
            inc = ["-I", src / "include"]
            sources = src / "src"
            compiler = "gcc"
            extra = []
            if family == "plr":
                files = [sources / name for name in ("plr_c.c", "codec.c", "numeric.c")]
                inc += ["-I", prefix / "include"]
                extra = [prefix / "lib/libmpfr.a", prefix / "lib/libgmp.a"]
            elif family == "mixsim":
                files = [*sorted(sources.glob("*.c")), src / "adapter/prepare.c"]
                inc += ["-I", src / "src", "-I", zstd]
                extra = zstd_objects
            elif family == "timeseries":
                compiler = "g++"
                files = objects("gcc", sorted(sources.glob("*.c")), "-DTS_C_ONLY", *inc)
                extra = ts_objects
            elif family == "neats":
                compiler = "g++"
                vendor = NATIVE / "neats-native/vendor"
                inc += ["-std=c++20", "-I", src / "core", "-I", vendor / "sdsl/include",
                        "-I", vendor / "sux"]
                files = sorted(sources.glob("*.cpp"))
                extra = objects("gcc", [src / "adapter/integer.c"], "-I", src / "include")
            else:
                files = [sources / "camel.c"]
            run(compiler, *flags, *inc, "-shared", "-Wl,--no-undefined", *files, *extra,
                "-lm", "-o", library(family, variant))


if __name__ == "__main__":
    build_all()
