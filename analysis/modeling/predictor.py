"""Predict compression behavior from series features and codec identifiers."""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder

from .correlation import default_features, drop_smoothness_duplicates

_TARGETS = ("bits_per_value", "log2_cr", "compression_ratio_payload")
_REGRET_KEYS = ("regret_top1", "regret_top3")


@dataclass
class CRPredictorResult:
    model: Pipeline
    feature_cols: list[str]
    categorical_cols: list[str]
    target_col: str
    metrics: dict
    feature_importance: pd.DataFrame
    selection_to_family: dict[str, str]
    predictions: pd.DataFrame | None = None

    @property
    def importance_source(self) -> str:
        return self.metrics["importance_source"]


def _numeric(values):
    return pd.to_numeric(values, errors="coerce").replace([np.inf, -np.inf], np.nan)


def _numbers(frame, name):
    return _numeric(frame[name]) if name in frame else pd.Series(np.nan, index=frame.index)


def _dtype_bits(value):
    try:
        dtype = np.dtype(value)
    except (TypeError, ValueError):
        return np.nan
    return 8 * dtype.itemsize if dtype.kind in "fiu" else np.nan


def _target_values(frame, target):
    values = _numbers(frame, target)
    if target == "bits_per_value" and "dtype" in frame and values.isna().any():
        ratio = _numbers(frame, "compression_ratio_payload")
        types = frame["dtype"].dropna().unique()
        widths = frame["dtype"].astype(object).map({dtype: _dtype_bits(dtype) for dtype in types})
        values = values.fillna(widths / ratio.where(ratio > 0))
    if target == "log2_cr":
        ratio = _numbers(frame, "compression_ratio_payload")
        values = values.fillna(np.log2(ratio.where(ratio > 0)))
    return _numeric(values)


def _source_groups(frame):
    columns = [col for col in ("source_dataset", "source_dir") if col in frame]
    if not columns:
        raise ValueError("inverse_source requires source_dataset or source_dir")
    source = frame[columns[0]].replace("", np.nan)
    if len(columns) == 2:
        source = source.fillna(frame[columns[1]].replace("", np.nan))
    if source.isna().any():
        raise ValueError("inverse_source requires a source for each evaluated row")
    return source


def _weight_groups(frame, mode):
    if mode == "inverse_split_group":
        return frame["split_group"]
    if mode == "inverse_source":
        return _source_groups(frame)
    return None


def _sample_weights(frame, mode):
    groups = _weight_groups(frame, mode)
    return (1.0 / groups.map(groups.value_counts()).to_numpy()) if groups is not None else np.ones(len(frame))


def _lossless_from_mode(frame):
    mode = frame.replace("", np.nan)
    return mode.eq("lossless").fillna(False).astype(float).where(mode.notna())


def _normalized_parameters(frame):
    bound = _numbers(frame, "error_bound_requested")
    for name, denominator in (("eps_over_riqd", "riqd"), ("eps_over_range", "range")):
        if name in frame or (denominator in frame and "error_bound_requested" in frame):
            scale = _numbers(frame, denominator)
            derived = bound / scale.where(scale > 0)
            frame[name] = _numbers(frame, name).fillna(derived) if name in frame else derived
    if "is_lossless" in frame:
        labels = frame["is_lossless"].astype("string").str.lower()
        flag = _numbers(frame, "is_lossless").astype(float).fillna(labels.map({"true": 1.0, "false": 0.0}))
        if "error_bound_mode" in frame:
            flag = flag.fillna(_lossless_from_mode(frame[["error_bound_mode"]])["error_bound_mode"])
        frame["is_lossless"] = flag


def _prepare_features(frame, features, categorical):
    data = frame.copy()
    _normalized_parameters(data)
    for col in features:
        if col == "error_bound_mode":
            mode = data.get(col, pd.Series(np.nan, index=data.index))
            if "is_lossless" in data:
                mode = mode.fillna(data["is_lossless"].map({1.0: "lossless", 0.0: "lossy"}))
            data[col] = mode
        else:
            data[col] = _numbers(data, col).astype(float).clip(lower=-1e30, upper=1e30)
    for col in categorical:
        data[col] = data.get(col, pd.Series(None, index=data.index, dtype=object)).astype(object).fillna("<missing>").astype(str)
    return data[features + categorical]


def compute_selection_regret(frame, pred_col, target_col, group_col="dataset_id", codec_col="codec",
                             lower_is_better=True, *, weight_col=None):
    """Average relative loss versus each group's oracle, with up to three distinct codecs.

    If a codec has several operating points, use its highest-ranked prediction
    for the shortlist. Optionally give each weight group equal total influence.
    """
    data = frame.assign(_prediction=_numeric(frame[pred_col]), _observed=_numeric(frame[target_col]))
    keys = [group_col, codec_col, "_prediction", "_observed"]
    if weight_col is not None and weight_col != group_col:
        keys.append(weight_col)
    data = data.dropna(subset=keys)
    if data.empty:
        return dict.fromkeys(_REGRET_KEYS)
    group_keys = [group_col] if weight_col in (None, group_col) else [weight_col, group_col]
    group = data.groupby(group_keys, sort=False, observed=True)["_observed"]
    oracle = group.min() if lower_is_better else group.max()
    ranked = (data.sort_values("_prediction", ascending=lower_is_better, kind="stable")
              .drop_duplicates([*group_keys, codec_col]))
    shortlist = ranked.groupby(group_keys, sort=False, observed=True)
    regrets = {}
    for key, k in zip(_REGRET_KEYS, (1, 3)):
        selected = shortlist.head(k).groupby(group_keys, sort=False, observed=True)["_observed"]
        best = (selected.min() if lower_is_better else selected.max()).reindex(oracle.index)
        difference = (best - oracle).abs()
        relative = (difference / oracle.abs()).mask(difference.eq(0), 0.0)
        if len(group_keys) > 1:
            relative = relative.groupby(level=0, sort=False, observed=True).mean()
        regrets[key] = float(relative.mean())
    return regrets


def _prediction_regret(frame, pred_col, target, mode):
    codec = next((col for col in ("codec", "selection") if col in frame), None)
    group = next((col for col in ("dataset_id", "split_group") if col in frame), None)
    if codec is None or group is None or target not in _TARGETS:
        return dict.fromkeys(_REGRET_KEYS)
    if target == "log2_cr":
        frame = frame.assign(_ratio=np.exp2(frame[target]))
    weights = _weight_groups(frame, mode)
    return compute_selection_regret(
        frame.assign(_weight_group=weights), pred_col, "_ratio" if target == "log2_cr" else target,
        group, codec, target == "bits_per_value", weight_col="_weight_group" if weights is not None else None)


def _scores(y, predictions, weight):
    return {"r2": float(r2_score(y, predictions, sample_weight=weight)) if len(y) > 1 else None,
            "mae": float(mean_absolute_error(y, predictions, sample_weight=weight)),
            "rmse": float(np.sqrt(mean_squared_error(y, predictions, sample_weight=weight)))}


def _importance(model, X, y, weight, random_state):
    result = permutation_importance(model, X, y, sample_weight=weight, n_repeats=5,
                                    random_state=random_state, scoring="neg_mean_squared_error")
    return result.importances, weight.sum()


def train_cr_predictor(df: pd.DataFrame, feature_cols: list[str] | None = None, *,
                       target_col: str | None = None, n_estimators: int = 100,
                       cv_folds: int = 3, random_state: int = 42, target: str | None = None,
                       weight_mode: str = "inverse_split_group") -> CRPredictorResult:
    """Fit on train rows and use independent validation or OOF predictions for selection.

    R², MAE, and RMSE describe grouped CV. With a validation split, the separate
    validation scores, permutation importance, and selection regret use that split.
    """
    if not {"split", "split_group"} <= set(df):
        raise ValueError("split and split_group are required")
    if not df["split"].isin({"train", "validation", "test"}).all() or df["split_group"].isna().any():
        raise ValueError("each row needs a valid split and split_group")
    if df[["split_group", "split"]].drop_duplicates()["split_group"].duplicated().any():
        raise ValueError("split_group overlap across train, validation and test")
    if weight_mode not in {"inverse_split_group", "inverse_source", "uniform"}:
        raise ValueError("weight_mode must be inverse_split_group, inverse_source or uniform")
    if target is not None and target not in _TARGETS:
        raise ValueError(f"target must be one of {_TARGETS}")
    if target is not None and target_col is not None and target != target_col:
        raise ValueError("target and target_col must match when both are specified")

    data = df.loc[df["split"].eq("train")].copy()
    validation = df.loc[df["split"].eq("validation")].copy()
    target_col = target or target_col
    if target_col is None:
        target_col = "bits_per_value" if _target_values(data, "bits_per_value").notna().any() else "compression_ratio_payload"
    for frame in (data, validation):
        frame[target_col] = _target_values(frame, target_col)
    data = data.dropna(subset=[target_col])
    validation = validation.dropna(subset=[target_col])
    cv_folds = min(cv_folds, data["split_group"].nunique())
    if data["split_group"].nunique() < 2:
        raise ValueError("at least two training split_group values with valid targets are required")
    if cv_folds < 2:
        raise ValueError("cv_folds must be at least 2")
    categorical = [col for col in ("domain", "dtype", "numeric_origin", "selection" if "selection" in data else "codec",
                                   "family" if "family" in data else "family_group") if col in data and col != target_col]
    features = list(default_features(data) if feature_cols is None else feature_cols)
    normalized = [name for name in ("eps_over_riqd", "eps_over_range") if name in data]
    bound = "error_bound_requested"
    if normalized:
        features = [col for col in features if col != bound] + normalized
    elif _numbers(data, bound).notna().any():
        features.append(bound)
    if "is_lossless" in data:
        features = [col for col in features if col != "error_bound_mode"] + ["is_lossless"]
    elif "error_bound_mode" in data:
        features.append("error_bound_mode")
    excluded = {*categorical, *_TARGETS, target_col, "split", "split_group", "codec", "selection"}
    features = drop_smoothness_duplicates([col for col in dict.fromkeys(features) if col not in excluded])
    if not categorical and not features:
        raise ValueError("at least one predictor column is required")
    transformers = []
    numeric = [col for col in features if col != "error_bound_mode"]
    if numeric:
        transformers.append(("numeric", SimpleImputer(strategy="median", keep_empty_features=True), numeric))
    if "error_bound_mode" in features:
        lossless = Pipeline([("indicator", FunctionTransformer(_lossless_from_mode)),
                             ("impute", SimpleImputer(strategy="median", keep_empty_features=True))])
        transformers.append(("lossless", lossless, ["error_bound_mode"]))
    if categorical:
        transformers.append(("categorical", OneHotEncoder(handle_unknown="ignore"), categorical))
    model = Pipeline([("preprocess", ColumnTransformer(transformers)),
                      ("regressor", RandomForestRegressor(n_estimators=n_estimators, random_state=random_state, n_jobs=-1))])
    X, y = _prepare_features(data, features, categorical), data[target_col]
    weights = _sample_weights(data, weight_mode)
    splits = GroupKFold(n_splits=cv_folds).split(X, y, data["split_group"])
    oof = np.empty(len(data))
    importances = []
    for train, held_out in splits:
        fitted = clone(model).fit(X.iloc[train], y.iloc[train],
                                  regressor__sample_weight=_sample_weights(data.iloc[train], weight_mode))
        fold_X, fold_y = X.iloc[held_out], y.iloc[held_out]
        oof[held_out] = fitted.predict(fold_X)
        if validation.empty:
            importances.append(_importance(fitted, fold_X, fold_y, weights[held_out], random_state))
    metrics = {**_scores(y, oof, weights), "cv_folds": cv_folds, "cv_strategy": "GroupKFold",
               "weight_mode": weight_mode, "target": target_col}
    model.fit(X, y, regressor__sample_weight=weights)
    if validation.empty:
        evaluation, predictions, source = data, oof, "oof"
    else:
        val_X, val_y = _prepare_features(validation, features, categorical), validation[target_col]
        val_weights = _sample_weights(validation, weight_mode)
        predictions = model.predict(val_X)
        importances.append(_importance(model, val_X, val_y, val_weights, random_state))
        metrics.update({f"validation_{name}": value for name, value in _scores(val_y, predictions, val_weights).items()})
        evaluation, source = validation, "validation"
    keys = ("dataset_id", "split_group", "source_dataset", "source_dir", "codec", "selection", target_col)
    evaluated = evaluation[[name for name in keys if name in evaluation]].assign(
        prediction=predictions, prediction_source=source)
    metrics.update(importance_source=source, **_prediction_regret(evaluated, "prediction", target_col, weight_mode))
    values, fold_weights = zip(*importances)
    values = np.stack(values)
    mean = np.average(values.mean(axis=2), axis=0, weights=fold_weights)
    variance = np.average(((values - mean[None, :, None]) ** 2).mean(axis=2), axis=0, weights=fold_weights)
    ranking = pd.DataFrame({"feature": X.columns, "importance_mean": mean,
                            "importance_std": np.sqrt(variance)}).sort_values("importance_mean", ascending=False, ignore_index=True)
    family_col = next((col for col in ("family", "family_group") if col in categorical), None)
    codec_col = next((col for col in ("selection", "codec") if col in categorical), None)
    mapping = {}
    if codec_col and family_col:
        pairs = X[[codec_col, family_col]].drop_duplicates()
        mapping = {key: group[family_col].iloc[0] for key, group in pairs.groupby(codec_col) if len(group) == 1}
    return CRPredictorResult(model, features, categorical, target_col, metrics, ranking, mapping, evaluated)


def train_k_predictor(df: pd.DataFrame, feature_cols: list[str] | None = None, *,
                      target_col: str = "k_99", n_estimators: int = 100,
                      cv_folds: int = 3, random_state: int = 42,
                      weight_mode: str = "inverse_split_group") -> CRPredictorResult:
    """Fit a coefficient-count predictor for k_99 or tier3_retained_coefficients."""
    return train_cr_predictor(df, feature_cols, target_col=target_col, n_estimators=n_estimators,
                              cv_folds=cv_folds, random_state=random_state, weight_mode=weight_mode)


def recommend_best_selection(features_row: dict, predictor: CRPredictorResult, candidate_selections: list[str], *,
                             selection_to_family: dict[str, str] | None = None) -> list[tuple[str, float]]:
    """Rank candidate selections by the predictor's compression target."""
    if not candidate_selections:
        return []
    mapping = predictor.selection_to_family if selection_to_family is None else {str(k): str(v) for k, v in selection_to_family.items()}
    rows = []
    family_col = next((c for c in ("family", "family_group") if c in predictor.categorical_cols), None)
    codec_col = "codec" if "codec" in predictor.categorical_cols else "selection"
    for selection in candidate_selections:
        row = {**features_row, codec_col: str(selection)}
        if family_col:
            if str(selection) not in mapping:
                raise ValueError(f"family is required for selection {selection}")
            row[family_col] = mapping[str(selection)]
        rows.append(row)
    frame = pd.DataFrame(rows)
    for col in ("eps_over_riqd", "eps_over_range"):
        if col in predictor.feature_cols and col not in frame:
            frame[col] = np.nan
    scores = predictor.model.predict(_prepare_features(frame, predictor.feature_cols, predictor.categorical_cols))
    return sorted(zip(candidate_selections, map(float, scores)), key=lambda item: item[1],
                  reverse=predictor.target_col != "bits_per_value")
