from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import catalog, report, suite
from .inputs.assessment import InputAssessmentError, SourceInputReject
from .runner.delivery import describe_selection
from .runner.execute import append_saved, check, recover, run, seek_saved
from .runner.series import train
from .suite import batch
from .runner.tba import Codec as TbaCodec
from .bench import discover, build_plan, format_dry_run, run_plan, compact_directory, extract_features_batch, join_bench_with_features

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tscb")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="list algorithm labels and registered configurations")
    listing.add_argument("--selection", help="show one algorithm and its configuration labels")
    listing.add_argument("--family", metavar="SUBGROUP", action="append", default=[],
                         help="filter by family subgroup; repeat to include more subgroups")
    listing.add_argument("--family-group", metavar="GROUP", action="append", default=[],
                         help="filter by family group; repeat to include more groups")
    listing.add_argument("--group-by-family", action="store_true", help="group algorithms by family and subgroup")
    for name in ("check", "run", "train", "suite", "recover", "report"):
        p = sub.add_parser(name)
        key = "--run" if name in {"recover", "report"} else "--config"
        p.add_argument(key, required=name != "suite", type=Path)
        if name == "run":
            p.add_argument("--model", type=Path, help="use a saved model or native dictionary")
            p.add_argument("--dataset", type=Path, help="use a canonical published data file")
            p.add_argument("--manifest", type=Path, help="canonical manifest for --dataset")
        if name == "recover":
            p.add_argument("--layout-simd", choices=("auto", "scalar", "avx2"))
            p.add_argument("--external-workers", type=int)
            p.add_argument("--cpu-budget", type=int)
            quality = p.add_mutually_exclusive_group()
            quality.add_argument("--layers", type=int, help="PBEPLA-RR: number of stored layers to recover")
            quality.add_argument("--target-epsilon", type=float, help="PBEPLA-RR or MDR-X: requested absolute error bound")
        if name == "suite":
            batch.add_arguments(p)
            p.add_argument("--preview", action="store_true", help="show selected configurations without running codecs")
            p.add_argument("--progress", choices=("auto", "live", "log", "off"), default="auto")
            p.add_argument("--progress-detail", choices=("algorithm", "case"), default="algorithm")
            p.add_argument("--verify-delivery", action="store_true", help="independently recover and export each successful run")
        if name == "report":
            p.add_argument("--metrics")
            p.add_argument("--sort-by")
            p.add_argument("--group-by")
            p.add_argument("--format", choices=("csv", "md"), default="csv")
            p.add_argument("--time-delivery", choices=("V", "T+V", "T+ST+V"),
                           help="export only cases with the selected delivered time fields")
            view = p.add_mutually_exclusive_group()
            view.add_argument("--stages", action="store_true", help="export measured stage summaries")
            view.add_argument("--stage-samples", action="store_true", help="export individual stage observations")
        if name != "check":
            p.add_argument("--output", required=name != "suite", type=Path)
    bench = sub.add_parser("bench", help="run an adaptive declarative benchmark")
    bench.add_argument("--input", required=True, nargs="+", type=Path)
    bench.add_argument("--profile", choices=("quick", "cr-full", "strict-timing", "patched-compare", "lossless"), default="quick")
    bench.add_argument("--output", required=True, type=Path)
    bench.add_argument("--limits", type=Path)
    bench.add_argument("--selections", nargs="+")
    bench.add_argument("--rel-error-bounds", nargs="+", type=float)
    bench.add_argument("--error-bounds", nargs="*", type=float)
    bench.add_argument("--only-v", action="store_true")
    bench.add_argument("--main-first", action="store_true")
    bench.add_argument("--size-tiers", nargs="+")
    bench.add_argument("--max-files", type=int)
    bench.add_argument("--window-rows", type=int, default=None, help="maximum rows per benchmark input")
    bench.add_argument("--max-procs", type=int)
    bench.add_argument("--allow-ht", action="store_true")
    bench.add_argument("--min-free-ram-gb", type=float, default=6.0)
    bench.add_argument("--execution-mode", choices=("hybrid", "in-process", "subprocess"))
    bench.add_argument("--model", type=Path)
    bench.add_argument("--dry-run", action="store_true")
    bench.add_argument("--no-resume", action="store_true")
    bench.add_argument("--keep-case-artifacts", choices=("compact", "failed", "none", "all"), default="compact")
    bench.add_argument("--keep-work", action="store_true")
    bench.add_argument("--build-dir", type=Path)
    bench.add_argument("--repetitions", type=int)
    bench.add_argument("--timeout", type=float)
    features = sub.add_parser("features", help="extract feature tables from input files")
    features.add_argument("--input", required=True, nargs="+", type=Path)
    features.add_argument("--output", required=True, type=Path)
    features.add_argument("--workers", type=int)
    features.add_argument("--max-sample-rows", type=int)
    features.add_argument("--only-v", action="store_true")
    features.add_argument("--size-tiers", nargs="+")
    features.add_argument("--view")
    features.add_argument("--max-files", type=int)
    features.add_argument("--format", choices=("csv.gz", "csv"), default="csv.gz")
    features.add_argument("--dry-run", action="store_true")
    join = sub.add_parser("join", help="join benchmark results with feature tables")
    join.add_argument("--bench", required=True, type=Path)
    join.add_argument("--features", required=True, type=Path)
    join.add_argument("--output", required=True, type=Path)
    join.add_argument("--feature-prefix", default="")
    compact = sub.add_parser("compact", help="compact legacy benchmark output")
    compact.add_argument("--input", required=True, type=Path)
    compact.add_argument("--mode", choices=("inspect", "archive-and-prune", "prune-verified"), default="inspect")
    compact.add_argument("--yes", action="store_true")
    bench.add_argument("--worker-spec", type=Path, help=argparse.SUPPRESS)
    bench.add_argument("--join-features", type=Path)
    inspect = sub.add_parser("inspect", help="inspect a native PBEPLA-RR or ACTSD frame")
    inspect.add_argument("--frame", required=True, type=Path)
    inspect.add_argument("--segments", action="store_true", help="include native segments for each stored layer")
    prefix = sub.add_parser("prefix", help="extract a native PBEPLA-RR frame prefix")
    prefix.add_argument("--frame", required=True, type=Path)
    prefix.add_argument("--layers", required=True, type=int)
    prefix.add_argument("--output", required=True, type=Path)
    segment = sub.add_parser("decode-segment", help="decode native uint64 codes from one ACTSD segment")
    segment.add_argument("--frame", required=True, type=Path)
    segment.add_argument("--container", required=True, type=int, help="zero-based container index")
    segment.add_argument("--segment", required=True, type=int, help="zero-based segment index")
    segment.add_argument("--output", required=True, type=Path)
    seek = sub.add_parser("seek", help="seek timestamps in a saved Gorilla XORChunk or XOR2Chunk")
    seek.add_argument("--run", type=Path, required=True)
    seek.add_argument("--at-unix-ms", type=int, action="append", required=True,
                      help="Unix-millisecond target; repeat for an ordered sequence of queries")
    append = sub.add_parser("append", help="append samples to a saved Gorilla XORChunk or XOR2Chunk")
    append.add_argument("--run", type=Path, required=True)
    append.add_argument("--config", type=Path, required=True)
    append.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "bench":
            if args.window_rows is not None and args.window_rows < 1:
                parser.error("--window-rows must be a positive integer")
            items = discover(args.input)
            if not items:
                parser.error("tscb: bench: no supported .csv, .txt, or .npy files found")
            if args.error_bounds is not None and args.rel_error_bounds is not None:
                parser.error("--error-bounds and --rel-error-bounds are mutually exclusive")
            bench_args = vars(args).copy()
            if args.window_rows is None:
                bench_args.pop("window_rows")
            plan = build_plan(items, profile=args.profile, selections=args.selections, limits_path=args.limits,
                              only_v=args.only_v, main_first=args.main_first, size_tiers=args.size_tiers,
                              max_files=args.max_files, max_procs=args.max_procs, allow_ht=args.allow_ht, model=args.model,
                              execution_mode=args.execution_mode, repetitions=args.repetitions,
                              rel_bounds=args.rel_error_bounds, error_bounds=args.error_bounds, args=bench_args,
                              window_rows=args.window_rows)
            if args.dry_run:
                print(format_dry_run(plan)); return 0
            result = run_plan(plan, args.output, resume=not args.no_resume, min_free_ram_gb=args.min_free_ram_gb,
                              build_dir=args.build_dir, timeout=args.timeout, model=args.model,
                              keep_case_artifacts=args.keep_case_artifacts, keep_work=args.keep_work, join_features=args.join_features)
        elif args.command == "compact":
            result = compact_directory(args.input, mode=args.mode, yes=args.yes)
        elif args.command == "features":
            result = extract_features_batch(args.input, args.output, workers=args.workers, max_sample_rows=args.max_sample_rows,
                                            only_v=args.only_v, size_tiers=args.size_tiers, view=args.view,
                                            max_files=args.max_files, fmt=args.format, dry_run=args.dry_run)
        elif args.command == "join":
            result = join_bench_with_features(args.bench, args.features, args.output, feature_prefix=args.feature_prefix)
        elif args.command == "list":
            selections = catalog.listing(ROOT, args.selection, families=args.family, family_groups=args.family_group)
            for row in selections:
                row["column_and_execution_modes"] = describe_selection(row["id"])
            if args.group_by_family:
                result = {"families": catalog.group_by_family(selections)}
            else:
                result = {"implemented": [row for row in selections if row["status"] == "implemented"],
                          "pending": [row for row in selections if row["status"] != "implemented"]}
        elif args.command == "check":
            result = check(args.config, ROOT)
        elif args.command == "run":
            if args.manifest is not None and args.dataset is None:
                parser.error("run --manifest requires --dataset")
            result = run(ROOT, args.config, args.output, model=args.model,
                         dataset=args.dataset, manifest=args.manifest)
        elif args.command == "train":
            result = train(ROOT, args.config, args.output)
        elif args.command == "suite":
            if args.config is not None and any(getattr(args, name) is not None for name in batch.OPTIONS):
                parser.error("suite batch options require omitting --config")
            config = args.config if args.config is not None else batch.document(ROOT, args)
            if args.preview:
                result = suite.preview(ROOT, config)
            else:
                if args.output is None:
                    parser.error("suite requires --output unless --preview is used")
                result = suite.execute(ROOT, config, args.output, progress=args.progress,
                                       progress_detail=args.progress_detail, verify_delivery=args.verify_delivery)
        elif args.command == "report":
            result = report.write(args.run, args.output, stages=args.stages, samples=args.stage_samples,
                                  time_delivery=args.time_delivery, metrics=args.metrics, sort_by=args.sort_by,
                                  group_by=args.group_by, format=args.format)
        elif args.command == "append":
            result = append_saved(ROOT, args.run, args.config, args.output)
        elif args.command == "seek":
            result = seek_saved(ROOT, args.run, args.at_unix_ms)
        elif args.command == "inspect":
            frame = args.frame.read_bytes()
            selection = {b"PBEP": "87", b"ACTS": "88"}.get(frame[:4])
            if selection is None:
                raise ValueError("inspect requires a native PBEP or ACTS frame")
            result = TbaCodec(ROOT, selection).inspect_frame(frame, segments=args.segments)
        elif args.command == "decode-segment":
            codes = TbaCodec(ROOT, "88").decode_segment(args.frame.read_bytes(), args.container, args.segment)
            with args.output.open("xb") as output:
                output.write(codes)
            result = {"container": args.container, "segment": args.segment, "rows": len(codes) // 8,
                      "dtype": "uint64", "bytes": len(codes)}
        elif args.command == "prefix":
            frame = TbaCodec(ROOT, "87").extract_prefix(args.frame.read_bytes(), args.layers)
            with args.output.open("xb") as output:
                output.write(frame)
            result = {"layers": args.layers, "frame_bytes": len(frame)}
        else:
            result = recover(ROOT, args.run, args.output, layers=args.layers, target_epsilon=args.target_epsilon,
                             layout_simd=args.layout_simd, external_workers=args.external_workers, cpu_budget=args.cpu_budget)
    except SourceInputReject as exc:
        parser.exit(3, f"tscb: {exc.status}: {exc}\n")
    except InputAssessmentError as exc:
        parser.exit(1, f"tscb: {exc.status}: {exc}\n")
    except (ValueError, RuntimeError, OSError) as exc:
        parser.exit(1, f"tscb: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return int(result.get("status") == "failed")
