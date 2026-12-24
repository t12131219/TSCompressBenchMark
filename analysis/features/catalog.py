"""Column registry for the time-series feature tables."""

from dataclasses import dataclass

from ._representation import INTEGER_KEYS, TIMESTAMP_KEYS


@dataclass(frozen=True)
class Feature:
    name: str
    layer: str
    core: bool


LAYERS = {
    "A": "Distribution and dispersion",
    "B": "Autocorrelation and stationarity",
    "C": "Seasonality and trend",
    "D": "Complexity and entropy",
    "E": "Numeric representation and precision",
    "F": "Smoothness and local structure",
    "G": "Frequency and energy",
    "H": "Sparsity and repetition",
    "I": "Distribution drift and change points",
    "J": "Multivariate dependence",
    "K": "Metadata",
}

PASSTHROUGH_COLUMNS = ("raw_out_of_order_ratio", "precision_quota_bucket", "label_path")

# Each group starts with the core features marked in the research catalog.
_GROUPS = {
    "A": (10, "length mean variance std skewness kurtosis cv min max range median iqr riqd iqr_std mad gmean_or_hmean"),
    "B": (5, "acf1 acf_abs_sum pacf_k adf_pvalue kpss_pvalue acf_2 acf_5 acf_10 diff1_acf1 diff2_acf1 seas_acf1 sediff_acf1 hurst ljung_box_q"),
    "C": (3, "top3_periods seasonal_strength trend_strength linearity_r2 curvature_gain turning_points_ratio peak_trough_ratio spike zero_crossing_rate"),
    "D": (3, "shannon_entropy diff_std sign_changes_ratio apen sampen perm_entropy lz_complexity spectral_entropy diff_mean diff2_std value_quantile_entropy_bits byte_shannon_entropy byte_shuffle_entropy"),
    "E": (1, "beta_mean beta_max effective_mantissa_bits exponent_mode_ratio xor_leading_zeros_mean xor_trailing_zeros_mean decimal_native dtype_flag unique_ratio repeat_ratio exponent_entropy_bits xor_zero_ratio xor_leading_zeros_p50 xor_leading_zeros_p95 xor_trailing_zeros_p50 xor_trailing_zeros_p95 xor_tz_le5_ratio " + " ".join(INTEGER_KEYS)),
    "F": (0, "mnd mld msd second_diff_abs_mean local_var_mean const_block_ratio mnd_over_iqr local_var_ratio"),
    "G": (0, "dct_max dct_std ec_k k_95 k_99 k_999 wavelet_lowfreq_energy_ratio dominant_freq k_95_ratio k_99_ratio k_999_ratio block_dct_k99_ratio_mean block_dct_k99_ratio_p95"),
    "H": (0, "sparsity rle_mean_len rle_max_len unique_ratio zero_ratio longest_repeat_proxy dominant_value_ratio byte_lz_ratio"),
    "I": (0, "max_kl_shift change_point_count piecewise_linear_mse rolling_mean_var_drift cusum_peak max_js_shift change_point_density"),
    "J": (0, "col_corr_mean col_corr_max col_corr_min pca_pc1_ratio col_mi_mean_proxy mv_mnd_mean col_abs_corr_mean pca_k95_ratio effective_rank diff_col_corr_mean mv_rel_mnd_mean"),
    "K": (0, "sampling_rate sampling_interval physical_type value_source missing_ratio is_uniform_time " + " ".join(PASSTHROUGH_COLUMNS + TIMESTAMP_KEYS)),
}

FEATURES = {
    layer: tuple(Feature(name, layer, i < count) for i, name in enumerate(names.split()))
    for layer, (count, names) in _GROUPS.items()
}
CORE_FEATURES = tuple(feature for group in FEATURES.values() for feature in group if feature.core)
UNIVARIATE_KEYS = tuple(dict.fromkeys(f.name for layer, group in FEATURES.items()
                                     for f in group if layer not in {"J", "K"} or f.name in TIMESTAMP_KEYS))
MULTIVARIATE_KEYS = tuple(f.name for f in FEATURES["J"])


SERIES_METADATA_COLUMNS = tuple(f.name for f in FEATURES["K"] if f.name not in TIMESTAMP_KEYS)
SAMPLING_AUDIT_COLUMNS = (
    "n_valid", "n_selected_valid", "longest_selected_run", "block_size", "sample_seed",
    "requested_sample_ratio", "actual_sample_ratio",
)
DESCRIPTION_COLUMNS = tuple((
    "file dataset_id parent_dataset_id observation_id split_group publish_root relpath representation view variant "
    "format layout dtype source_dtype numeric_origin columns shape field_shape axis_order effective_bitwidth "
    "bits_per_value domain subdomain downstream_task temporal_nature source_dir entity_id temporal_class size_tier spatial_view slice_axis slice_index "
    "sensor_index flatten_order zero_run_regime coupling_regime time_semantics time_unit sampling_rate_hz "
    "has_time_axis source_has_timestamp gap_count method missing_kind missing_rule mask_path input_slots "
    "input_missing_count input_missing_rate missing_count missing_rate "
    "manifest_beta_mean manifest_pc1_var_ratio logical_start read_rows"
).split()) + PASSTHROUGH_COLUMNS
TABLE_COLUMNS = {
    "univariate": tuple(dict.fromkeys(DESCRIPTION_COLUMNS + ("column",) + SERIES_METADATA_COLUMNS + SAMPLING_AUDIT_COLUMNS + UNIVARIATE_KEYS)),
    "multivariate": DESCRIPTION_COLUMNS + ("ordered_columns",) + SAMPLING_AUDIT_COLUMNS + MULTIVARIATE_KEYS,
    "spatial": DESCRIPTION_COLUMNS + ("n_elements", "n_finite", "spatial_min", "spatial_max", "spatial_mean", "spatial_std",
                                        "spatial_mnd", "spatial_mld", "axis_anisotropy", "block4_const_ratio",
                                        "block4_dct_top10_energy_ratio", "byte_shannon_entropy", "byte_shuffle_entropy"),
    "temporal_tensor": DESCRIPTION_COLUMNS + ("n_elements", "time_steps", "n_sensors", "n_features", "tensor_acf1_mean", "tensor_mnd_over_iqr_mean",
                                                "sensor_corr_mean", "feature_corr_mean", "tensor_mean", "tensor_std", "tensor_iqr"),
}
