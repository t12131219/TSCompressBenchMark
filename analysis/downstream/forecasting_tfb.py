"""Reserved forecasting interfaces and curve analysis."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from .base import ReservedEvaluator


@dataclass
class ForecastingDataSpec:
    seq_len: int
    pred_len: int
    stride: int = 1
    target_columns: Sequence[str] = field(default_factory=tuple)
    freq: str | None = None

    def __post_init__(self) -> None:
        for name in ("seq_len", "pred_len", "stride"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


class ForecastingModelAdapter(ABC):
    @property
    @abstractmethod
    def model_family(self) -> str:
        """Model family name."""

    @abstractmethod
    def fit_on_original(self, data: Any) -> None:
        """Fit the model using original data."""

    @abstractmethod
    def predict_on_compressed(self, data: Any) -> Any:
        """Predict using reconstructed data without retraining."""


class TFBForecastingEvaluator(ReservedEvaluator):
    task_name = category = "forecasting"
    metric_names = ("TE", "TFE", "MSE", "MAE", "eps_over_riqd")


def compute_tfe(baseline_error: float, compressed_error: float) -> float:
    """Return the relative change in forecasting error; zero baseline is undefined."""
    if not np.isfinite(baseline_error) or not np.isfinite(compressed_error):
        raise ValueError("Errors must be finite")
    if baseline_error == 0:
        raise ValueError("TFE is undefined for a zero baseline error")
    return float((compressed_error - baseline_error) / baseline_error)


def find_kneedle_elbow(crs: Sequence[float], tfes: Sequence[float]) -> dict:
    """Find the greatest distance from the endpoint chord in normalized coordinates.

    Input points must be ordered by strictly increasing compression ratio. The
    returned index refers to the input sequence. A straight curve has no elbow.
    """
    x = np.asarray(crs, dtype=float)
    y = np.asarray(tfes, dtype=float)
    if x.ndim != 1 or y.ndim != 1 or len(x) != len(y) or len(x) < 3:
        raise ValueError("CR and TFE must be equal-length one-dimensional sequences of at least three points")
    if not np.all(np.isfinite(x)) or not np.all(np.isfinite(y)) or np.any(np.diff(x) <= 0):
        raise ValueError("CR must be strictly increasing and all values must be finite")
    xnorm = (x - x[0]) / (x[-1] - x[0])
    yrange = np.ptp(y)
    ynorm = (y - y[0]) / yrange if yrange else np.zeros_like(y)
    dx, dy = xnorm[-1], ynorm[-1]
    distances = np.abs(dx * ynorm - dy * xnorm) / np.hypot(dx, dy)
    index = int(np.argmax(distances))
    if np.isclose(distances[index], 0):
        return {"index": None, "cr": None, "tfe": None, "distance": 0.0}
    return {"index": index, "cr": float(x[index]), "tfe": float(y[index]), "distance": float(distances[index])}
