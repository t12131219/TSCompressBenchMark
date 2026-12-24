"""Reserved anomaly detection interfaces."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Literal

from .base import ReservedEvaluator


@dataclass
class AnomalyDataSpec:
    window_size: int
    step: int = 1
    label_type: Literal["point", "interval"] = "point"
    contamination: float = 0.1

    def __post_init__(self) -> None:
        for name in ("window_size", "step"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.label_type not in {"point", "interval"}:
            raise ValueError("Invalid label_type")
        if not 0 < self.contamination <= 0.5:
            raise ValueError("contamination must be in (0, 0.5]")


class AnomalyDetectorAdapter(ABC):
    @abstractmethod
    def fit_on_original(self, data: Any) -> None:
        """Fit the detector using original data."""

    @abstractmethod
    def score_on_compressed(self, data: Any) -> Any:
        """Score reconstructed data without retraining."""


class TABAnomalyEvaluator(ReservedEvaluator):
    task_name = category = "anomaly_detection"
    metric_names = ("precision", "recall", "f1", "pa_f1", "vus_pr", "delta_f1")
