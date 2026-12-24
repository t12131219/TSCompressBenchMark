"""Declarative adaptive benchmark planning and execution."""
from .discover import BenchItem, discover
from .planner import BenchPlan, build_plan, check_compatibility, format_dry_run
from .scheduler import run_plan, should_fallback_subprocess
from .compact import compact_directory
from .features import extract_features_batch
from .join import join_bench_with_features

__all__ = ["BenchItem", "BenchPlan", "discover", "build_plan", "check_compatibility", "format_dry_run", "run_plan", "should_fallback_subprocess", "compact_directory", "extract_features_batch", "join_bench_with_features"]
