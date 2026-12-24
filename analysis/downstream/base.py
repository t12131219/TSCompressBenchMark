"""Contracts for reserved downstream evaluations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np


@dataclass
class CompressedDataBundle:
    dataset_id: str
    column: str
    selection: Any
    time_mode: Literal["V", "T+V", "T+ST+V"]
    original_values: Any
    reconstructed_values: Any
    timestamps: Any | None = None
    error_bound: float | None = None
    riqd: float | None = None
    compression_ratio: float | None = None
    tier2_metrics: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DownstreamTaskSpec:
    task_name: str
    category: Literal["forecasting", "anomaly_detection", "qoi", "classification", "query", "calculus"]
    retrain_allowed: bool = False
    horizon: int | None = None
    window_size: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class DownstreamTaskResult:
    task_name: str
    model_name: str
    status: Literal["reserved_dry_run", "completed"]
    metrics: dict[str, float | None] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)
    notes: str = ""


class DownstreamEvaluator(ABC):
    task_name: str
    category: str
    metric_names: tuple[str, ...]

    def validate_bundle(self, bundle: CompressedDataBundle) -> None:
        if bundle.time_mode not in {"V", "T+V", "T+ST+V"}:
            raise ValueError("Invalid time_mode")
        original = np.asarray(bundle.original_values)
        reconstructed = np.asarray(bundle.reconstructed_values)
        if original.ndim == 0 or original.size == 0 or original.shape != reconstructed.shape:
            raise ValueError("Original and reconstructed values must have matching nonempty shapes")
        if bundle.timestamps is not None:
            timestamps = np.asarray(bundle.timestamps)
            if timestamps.ndim != 1 or len(timestamps) != original.shape[0]:
                raise ValueError("Timestamps must match the first dimension of values")

    def _validate_spec(self, spec: DownstreamTaskSpec) -> None:
        if spec.task_name != self.task_name or spec.category != self.category:
            raise ValueError("Task name and category must match the evaluator")
        if spec.retrain_allowed:
            raise ValueError("Downstream evaluations require the no-retrain protocol")
        for name in ("horizon", "window_size"):
            value = getattr(spec, name)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value <= 0):
                raise ValueError(f"{name} must be a positive integer")

    @abstractmethod
    def evaluate(self, bundle: CompressedDataBundle, spec: DownstreamTaskSpec, *, dry_run: bool = True) -> DownstreamTaskResult:
        """Validate and evaluate a downstream task."""


class ReservedEvaluator(DownstreamEvaluator):
    def evaluate(self, bundle: CompressedDataBundle, spec: DownstreamTaskSpec, *, dry_run: bool = True) -> DownstreamTaskResult:
        self.validate_bundle(bundle)
        self._validate_spec(spec)
        if not dry_run:
            raise NotImplementedError("Downstream evaluation is reserved for a future implementation")
        return DownstreamTaskResult(
            task_name=spec.task_name, model_name="reserved", status="reserved_dry_run",
            metrics=dict.fromkeys(self.metric_names),
        )


class TaskRegistry:
    def __init__(self) -> None:
        self._evaluators: dict[str, DownstreamEvaluator] = {}

    def register(self, evaluator: DownstreamEvaluator) -> None:
        if evaluator.task_name in self._evaluators:
            raise ValueError(f"Task already registered: {evaluator.task_name}")
        self._evaluators[evaluator.task_name] = evaluator

    def get(self, task_name: str) -> DownstreamEvaluator:
        return self._evaluators[task_name]

    def list(self, category: str | None = None) -> list[DownstreamEvaluator]:
        return [evaluator for evaluator in self._evaluators.values()
                if category is None or evaluator.category == category]
