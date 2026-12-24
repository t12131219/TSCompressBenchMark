"""Compute 99-source Features v2.0 coverage statistics and 2D PCA Hexbin comparison plots."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.spatial import ConvexHull
from sklearn.decomposition import PCA
from sklearn.preprocessing import RobustScaler, StandardScaler

PAPER_BENCHMARKS = {
    "Chimp (PVLDB'22)": {
        "Air-pressure", "Air-sensor", "Basel-temp", "Basel-wind", "Beijing-air",
        "Bird-migration-InfluxDB", "Bird-migration-Movebank", "Bitcoin-price",
        "Blockchair-Bitcoin", "City-lat-lon", "City-temp", "Dew-point-temp",
        "Dodgers-loop", "Food-prices", "Household-power", "IR-bio-temp",
        "LW-precipitation", "PM10-dust", "POI", "Stocks-DE", "Stocks-UK",
        "Stocks-USA", "Wind-dir-and-speed",
    },
    "ELF (PVLDB'23)": {
        "Air-pressure", "Air-sensor", "Basel-temp", "Basel-wind", "Beijing-air",
        "Bird-migration-InfluxDB", "Bird-migration-Movebank", "Bitcoin-price",
        "City-lat-lon", "City-temp", "Dew-point-temp", "Dodgers-loop",
        "Food-prices", "Household-power", "IR-bio-temp", "LW-precipitation",
        "Online-retail", "PM10-dust", "POI", "SD-bench", "Stocks-DE",
        "Stocks-UK", "Stocks-USA", "Wind-dir-and-speed",
    },
    "ALP (SIGMOD'23)": {
        "AMPds2", "Air-pressure", "Basel-temp", "Basel-wind",
        "Bird-migration-InfluxDB", "Bird-migration-Movebank", "Bitcoin-price",
        "Blockchair-Bitcoin", "City-lat-lon", "City-temp", "Dew-point-temp",
        "Food-prices", "Online-retail", "PublicBI-Arade", "PublicBI-CMSprovider",
        "PublicBI-CommonGovernment", "PublicBI-Medicare1", "PublicBI-Medicare2",
        "PublicBI-NYC", "SD-bench", "Stocks-DE", "Stocks-UK", "Stocks-USA",
    },
    "Sprintz (IMWUT'18)": {
        "AMPds2", "PAMAP2", "UCI-HAR", "UCI-MHEALTH", "UCI-gas", "UCR-2018",
    },
    "Kangaroo (SIGMOD'26)": {
        "Air-pressure", "Air-sensor", "Basel-temp", "Basel-wind", "City-lat-lon",
        "City-temp", "DEPADD-demand", "FCBench-Phone-gyro", "Food-prices",
        "GVGS-JPSales", "Household-power", "IR-bio-temp", "PM10-dust", "POI",
        "Stocks-DE", "Stocks-UK", "Stocks-USA", "Wind-dir-and-speed",
    },
}

PCA_RAW_COLS = [
    "acf1",
    "mnd_over_iqr",
    "byte_shannon_entropy",
    "byte_shuffle_entropy",
    "byte_lz_ratio",
    "value_quantile_entropy_bits",
    "zero_ratio",
    "dominant_value_ratio",
    "unique_ratio",
    "repeat_ratio",
    "k_99_ratio",
    "block_dct_k99_ratio_mean",
    "max_js_shift",
    "length",
]

AUDIT_STATS_COLS = [
    "acf1", "zero_ratio", "beta_mean", "effective_mantissa_bits", "xor_zero_ratio",
    "xor_trailing_zeros_p50", "xor_tz_le5_ratio", "effective_int_bitwidth",
    "delta_zigzag_bits_mean", "byte_shannon_entropy", "byte_shuffle_entropy",
    "byte_lz_ratio", "value_quantile_entropy_bits", "mnd_over_iqr", "k_99_ratio",
    "block_dct_k99_ratio_mean", "dominant_value_ratio", "riqd", "max_js_shift",
    "change_point_density", "length",
]


def _transform_pca_matrix(df: pd.DataFrame) -> np.ndarray:
    mat = pd.DataFrame(index=df.index)
    for col in PCA_RAW_COLS:
        s = pd.to_numeric(df[col], errors="coerce").replace([np.inf, -np.inf], np.nan)
        if col == "mnd_over_iqr":
            s = np.log1p(np.clip(s, 0.0, 1e6))
        elif col == "length":
            s = np.log10(np.clip(s, 1.0, 1e12))
        mat[col] = s
    # Fill rare undefined values (e.g., iqr=0 -> mnd_over_iqr=NaN, constant -> acf1=NaN) with column median
    medians = mat.median()
    mat = mat.fillna(medians).fillna(0.0)
    return mat.to_numpy(dtype=np.float64)


def _hull_area(points: np.ndarray) -> float:
    if len(points) < 3:
        return 0.0
    try:
        return float(ConvexHull(points).volume)  # In 2D, ConvexHull.volume is area
    except Exception:
        return 0.0


def _grid_bins(points: np.ndarray, xlim: tuple[float, float], ylim: tuple[float, float], nbins: int = 30) -> set[tuple[int, int]]:
    if len(points) == 0:
        return set()
    xi = np.clip(np.floor((points[:, 0] - xlim[0]) / (xlim[1] - xlim[0] + 1e-12) * nbins).astype(int), 0, nbins - 1)
    yi = np.clip(np.floor((points[:, 1] - ylim[0]) / (ylim[1] - ylim[0] + 1e-12) * nbins).astype(int), 0, nbins - 1)
    return set(zip(xi.tolist(), yi.tolist()))


def _quantiles(series: pd.Series) -> dict:
    s = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
    if s.empty:
        return {"count": 0}
    q = np.quantile(s.to_numpy(dtype=np.float64), [0.05, 0.25, 0.50, 0.75, 0.95])
    return {
        "count": int(len(s)),
        "mean": float(s.mean()),
        "p05": float(q[0]),
        "p25": float(q[1]),
        "p50": float(q[2]),
        "p75": float(q[3]),
        "p95": float(q[4]),
    }


def _bucket_counts(series: pd.Series, edges: list[tuple[str, float, float]]) -> dict[str, int]:
    s = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
    out = {}
    for label, lo, hi in edges:
        mask = (s >= lo) & (s < hi)
        out[label] = int(mask.sum())
    return out


def run_audit(features_dir: Path, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    use_cols = list(dict.fromkeys([
        "dataset_id", "split_group", "source_dir", "domain", "subdomain", "dtype",
        "layout", "size_tier", "view", "variant", "representation", "time_unit",
        "label_path", "requested_sample_ratio", "actual_sample_ratio",
        *PCA_RAW_COLS, *AUDIT_STATS_COLS,
    ]))

    nc_path = features_dir / "datasets_final_natural_continuous_univariate.csv"
    nc = pd.read_csv(nc_path, usecols=lambda c: c in use_cols, low_memory=False)

    # Also load real/raw_missing rows from missing_suite so prior papers that used
    # Beijing-air / City-temp / Household-power / Dodgers-loop / Dew-point-temp get full credit!
    mis_path = features_dir / "datasets_final_missing_univariate.csv"
    mis_chunks = []
    for chunk in pd.read_csv(mis_path, usecols=lambda c: c in use_cols, chunksize=25000, low_memory=False):
        sub = chunk[(chunk["view"] == "real") & (chunk["variant"] == "raw_missing") & (chunk["representation"] == "v")]
        if not sub.empty:
            mis_chunks.append(sub)
    mis_real = pd.concat(mis_chunks, ignore_index=True) if mis_chunks else pd.DataFrame(columns=nc.columns)

    # Combined natural + real_raw_missing corpus for fair benchmark comparison
    combined = pd.concat([nc, mis_real], ignore_index=True)

    # 1. Compute v2.0 feature stats on NC (row-level & split_group-debiased)
    nc_stats = {
        "n_rows": int(len(nc)),
        "n_datasets": int(nc["dataset_id"].nunique()),
        "n_split_groups": int(nc["split_group"].nunique()),
        "n_sources": int(nc["source_dir"].nunique()),
        "sampled_rows_gt500k": int((pd.to_numeric(nc["actual_sample_ratio"], errors="coerce") < 0.9999).sum()),
        "sampled_pct": float(100.0 * (pd.to_numeric(nc["actual_sample_ratio"], errors="coerce") < 0.9999).mean()),
        "row_level": {c: _quantiles(nc[c]) for c in AUDIT_STATS_COLS},
    }
    nc_sg = nc.groupby("split_group", as_index=False)[AUDIT_STATS_COLS].mean(numeric_only=True)
    nc_stats["split_group_debiased"] = {c: _quantiles(nc_sg[c]) for c in AUDIT_STATS_COLS}

    # Distribution buckets on NC (row-level)
    nc_stats["buckets"] = {
        "acf1": _bucket_counts(nc["acf1"], [
            ("<0 (neg)", -1e9, 0.0), ("[0, 0.5)", 0.0, 0.5), ("[0.5, 0.9)", 0.5, 0.9),
            ("[0.9, 0.99)", 0.9, 0.99), (">=0.99", 0.99, 1e9),
        ]),
        "zero_ratio": _bucket_counts(nc["zero_ratio"], [
            ("==0", -1e-9, 1e-12), ("(0, 0.1)", 1e-12, 0.1), ("[0.1, 0.5)", 0.1, 0.5),
            ("[0.5, 0.9)", 0.5, 0.9), (">=0.9", 0.9, 1e9),
        ]),
        "beta_mean": _bucket_counts(nc["beta_mean"], [
            ("<1", -1e9, 1.0), ("[1, 3)", 1.0, 3.0), ("[3, 6)", 3.0, 6.0),
            ("[6, 12)", 6.0, 12.0), (">=12", 12.0, 1e9),
        ]),
        "byte_shannon_entropy": _bucket_counts(nc["byte_shannon_entropy"], [
            ("<2 bits/B", -1e9, 2.0), ("[2, 4)", 2.0, 4.0), ("[4, 6)", 4.0, 6.0),
            ("[6, 7.5)", 6.0, 7.5), (">=7.5", 7.5, 1e9),
        ]),
        "riqd": _bucket_counts(nc["riqd"], [
            ("<0.05", -1e9, 0.05), ("[0.05, 0.5)", 0.05, 0.5), ("[0.5, 2.0)", 0.5, 2.0),
            ("[2.0, 5.0)", 2.0, 5.0), (">=5.0", 5.0, 1e9),
        ]),
    }

    # Domain distribution on NC (both files/rows and split_groups)
    dom_summary = {}
    for dom, g in nc.groupby("domain"):
        dom_summary[dom] = {
            "univariate_rows": int(len(g)),
            "datasets": int(g["dataset_id"].nunique()),
            "split_groups": int(g["split_group"].nunique()),
            "sources": int(g["source_dir"].nunique()),
        }
    nc_stats["domains"] = dom_summary

    # Multivariate / Spatial / Tensor / TV quick summaries
    mv = pd.read_csv(features_dir / "datasets_final_natural_continuous_multivariate.csv", low_memory=False)
    sp = pd.read_csv(features_dir / "all_spatial.csv", low_memory=False)
    tt = pd.read_csv(features_dir / "all_temporal_tensor.csv", low_memory=False)
    tv = pd.read_csv(features_dir / "datasets_final_with_timestamp_univariate.csv",
                     usecols=lambda c: c in {"dataset_id", "view", "variant", "time_unit", "ts_dod_zero_ratio",
                                             "ts_dod_entropy_bits", "ts_jitter_std", "ts_gap_ratio", "raw_out_of_order_ratio"},
                     low_memory=False)
    extra_stats = {
        "multivariate_nc": {
            "n_tables": int(len(mv)),
            "pca_pc1_ratio": _quantiles(mv["pca_pc1_ratio"]),
            "pca_k95_ratio": _quantiles(mv["pca_k95_ratio"]),
            "effective_rank": _quantiles(mv["effective_rank"]),
            "diff_col_corr_mean": _quantiles(mv["diff_col_corr_mean"]),
        },
        "spatial": {
            "n_fields": int(len(sp)),
            "axis_anisotropy": _quantiles(sp["axis_anisotropy"]),
            "block4_const_ratio": _quantiles(sp["block4_const_ratio"]),
            "block4_dct_top10_energy_ratio": _quantiles(sp["block4_dct_top10_energy_ratio"]),
            "byte_shannon_entropy": _quantiles(sp["byte_shannon_entropy"]),
            "byte_shuffle_entropy": _quantiles(sp["byte_shuffle_entropy"]),
        },
        "temporal_tensor": {
            "n_tensors": int(len(tt)),
            "tensor_acf1_mean": _quantiles(tt["tensor_acf1_mean"]),
            "sensor_corr_mean": _quantiles(tt["sensor_corr_mean"]),
        },
        "timestamped_tv": {
            "n_rows": int(len(tv)),
            "ts_dod_zero_ratio": _quantiles(tv["ts_dod_zero_ratio"]),
            "ts_dod_entropy_bits": _quantiles(tv["ts_dod_entropy_bits"]),
            "raw_out_of_order_ratio": _quantiles(tv["raw_out_of_order_ratio"]),
        },
    }

    # 2. 2D PCA fit on split_group centroids (debiased axes!) then project all points
    X_all = _transform_pca_matrix(combined)
    # Build split_group centroids for unbiased PCA axis fitting
    sg_df = pd.DataFrame(X_all, columns=PCA_RAW_COLS)
    sg_df["split_group"] = combined["split_group"].values
    sg_centroids = sg_df.groupby("split_group", as_index=False)[PCA_RAW_COLS].mean()

    robust = RobustScaler()
    X_fit_r = np.clip(robust.fit_transform(sg_centroids[PCA_RAW_COLS].to_numpy()), -5.0, 5.0)
    scaler = StandardScaler()
    X_fit_s = scaler.fit_transform(X_fit_r)

    pca = PCA(n_components=2, random_state=42)
    pca.fit(X_fit_s)

    X_all_s = scaler.transform(np.clip(robust.transform(X_all), -5.0, 5.0))
    Z_all = pca.transform(X_all_s)
    combined["pc1"] = Z_all[:, 0]
    combined["pc2"] = Z_all[:, 1]

    # Use 0.5% - 99.5% bounds for clean visualization & hexbin grid
    xlo, xhi = np.quantile(Z_all[:, 0], [0.002, 0.998])
    ylo, yhi = np.quantile(Z_all[:, 1], [0.002, 0.998])
    pad_x = 0.06 * (xhi - xlo)
    pad_y = 0.06 * (yhi - ylo)
    xlim = (float(xlo - pad_x), float(xhi + pad_x))
    ylim = (float(ylo - pad_y), float(yhi + pad_y))

    full_bins = _grid_bins(Z_all, xlim, ylim, nbins=30)
    full_hull = _hull_area(Z_all)
    full_sg_points = combined.groupby("split_group")[["pc1", "pc2"]].mean().to_numpy()
    full_sg_bins = _grid_bins(full_sg_points, xlim, ylim, nbins=30)

    # Top PCA loadings
    loadings = {
        "pc1_var_ratio": float(pca.explained_variance_ratio_[0]),
        "pc2_var_ratio": float(pca.explained_variance_ratio_[1]),
        "pc1_top": sorted(zip(PCA_RAW_COLS, pca.components_[0].tolist()), key=lambda t: -abs(t[1]))[:5],
        "pc2_top": sorted(zip(PCA_RAW_COLS, pca.components_[1].tolist()), key=lambda t: -abs(t[1]))[:5],
    }

    bench_metrics = {
        "TSCompBench v5.0 (99-src)": {
            "n_rows": int(len(combined)),
            "n_sources": int(combined["source_dir"].nunique()),
            "n_split_groups": int(combined["split_group"].nunique()),
            "n_domains": int(combined["domain"].nunique()),
            "grid_cells_30x30": len(full_bins),
            "grid_coverage_pct": 100.0,
            "sg_grid_coverage_pct": 100.0,
            "hull_area": full_hull,
            "hull_area_pct": 100.0,
            "has_native_f32_ts": True,
            "has_anomaly_labels": True,
        }
    }

    for name, src_set in PAPER_BENCHMARKS.items():
        sub = combined[combined["source_dir"].isin(src_set)]
        pts = sub[["pc1", "pc2"]].to_numpy()
        bins = _grid_bins(pts, xlim, ylim, nbins=30)
        sg_pts = sub.groupby("split_group")[["pc1", "pc2"]].mean().to_numpy()
        sg_bins = _grid_bins(sg_pts, xlim, ylim, nbins=30)
        area = _hull_area(pts)
        bench_metrics[name] = {
            "n_rows": int(len(sub)),
            "n_sources": int(sub["source_dir"].nunique()),
            "n_split_groups": int(sub["split_group"].nunique()),
            "n_domains": int(sub["domain"].nunique()),
            "grid_cells_30x30": len(bins),
            "grid_coverage_pct": float(100.0 * len(bins & full_bins) / max(1, len(full_bins))),
            "sg_grid_coverage_pct": float(100.0 * len(sg_bins & full_sg_bins) / max(1, len(full_sg_bins))),
            "hull_area": area,
            "hull_area_pct": float(100.0 * area / max(1e-12, full_hull)),
        }

    # 3. Plot Figure 1: 2x3 2D PCA Hexbin Coverage Comparison
    plt.rcParams.update({
        "font.size": 9.5,
        "axes.titlesize": 10.5,
        "axes.labelsize": 9.5,
        "figure.dpi": 300,
    })
    fig, axes = plt.subplots(2, 3, figsize=(15.5, 9.2), sharex=True, sharey=True)
    axes = axes.ravel()

    pc1_pct = pca.explained_variance_ratio_[0] * 100.0
    pc2_pct = pca.explained_variance_ratio_[1] * 100.0

    # Panel 0: TSCompBench v5.0 Full Pool
    ax0 = axes[0]
    hb0 = ax0.hexbin(Z_all[:, 0], Z_all[:, 1], gridsize=34, extent=(*xlim, *ylim),
                     bins="log", cmap="viridis", mincnt=1, linewidths=0.15)
    try:
        hull = ConvexHull(Z_all)
        hp = np.vstack([Z_all[hull.vertices], Z_all[hull.vertices[0]]])
        ax0.plot(hp[:, 0], hp[:, 1], color="#111111", lw=1.3, ls="--", label="Full-Pool Hull")
    except Exception:
        pass
    ax0.set_title("TSCompBench v5.0 Full Pool\n(99 src | %d split_groups | 100%% grid)" % combined["split_group"].nunique(),
                  fontweight="bold")
    cb = fig.colorbar(hb0, ax=ax0, pad=0.02, fraction=0.046)
    cb.set_label("log10(series count)", fontsize=8)

    # Panels 1-5: Prior single-paper benchmarks vs full-pool background silhouette
    cmaps = ["OrRd", "Blues", "PuRd", "Greens", "YlOrBr"]
    hull_colors = ["#b30000", "#08519c", "#980043", "#006d2c", "#cc4c02"]
    for idx, (name, src_set) in enumerate(PAPER_BENCHMARKS.items(), start=1):
        ax = axes[idx]
        m = bench_metrics[name]
        # Background silhouette of full pool
        ax.hexbin(Z_all[:, 0], Z_all[:, 1], gridsize=34, extent=(*xlim, *ylim),
                  cmap="Greys", mincnt=1, vmax=1e9, alpha=0.22, linewidths=0.0)
        sub = combined[combined["source_dir"].isin(src_set)]
        pts = sub[["pc1", "pc2"]].to_numpy()
        hb = ax.hexbin(pts[:, 0], pts[:, 1], gridsize=34, extent=(*xlim, *ylim),
                       bins="log", cmap=cmaps[idx - 1], mincnt=1, linewidths=0.15)
        try:
            hull = ConvexHull(pts)
            hp = np.vstack([pts[hull.vertices], pts[hull.vertices[0]]])
            ax.plot(hp[:, 0], hp[:, 1], color=hull_colors[idx - 1], lw=1.4)
        except Exception:
            pass
        ax.set_title(
            "%s\n(%d src | %d sg | Grid: %.1f%% | Hull: %.1f%%)" % (
                name, m["n_sources"], m["n_split_groups"], m["grid_coverage_pct"], m["hull_area_pct"]
            ),
            fontweight="bold",
        )
        cb_i = fig.colorbar(hb, ax=ax, pad=0.02, fraction=0.046)
        cb_i.set_label("log10(count)", fontsize=8)

    for ax in axes:
        ax.set_xlim(xlim)
        ax.set_ylim(ylim)
        ax.grid(True, ls=":", alpha=0.35)
    for ax in axes[3:]:
        ax.set_xlabel("PC1 (%.1f%% var: entropy / LZ / uniqueness)" % pc1_pct)
    for ax in (axes[0], axes[3]):
        ax.set_ylabel("PC2 (%.1f%% var: smoothness / ACF / sparsity)" % pc2_pct)

    fig.suptitle(
        "Compression Feature-Space Coverage: TSCompBench v5.0 (99 Sources, Features v2.0) vs. Prior Benchmarks\n"
        "(14 Universal Compression Features; PCA Fitted on De-Biased split_group Centroids; Gray Silhouette = Full Pool)",
        fontsize=12.5, fontweight="bold", y=0.985,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(output_dir / "coverage_pca_hexbin_comparison.png", dpi=300)
    fig.savefig(output_dir / "coverage_pca_hexbin_comparison.pdf")
    plt.close(fig)

    # 4. Plot Figure 2: Per-Axis Span Comparison (5%-95% IQR & Full Range) across 6 Key Compression Axes
    axes_specs = [
        ("acf1", "ACF(1) — Temporal Smoothness", (-0.5, 1.05)),
        ("byte_shannon_entropy", "Byte Shannon Entropy (bits/B)", (0.0, 8.2)),
        ("byte_shuffle_entropy", "Byte-Shuffle Entropy (bits/B)", (0.0, 8.2)),
        ("k_99_ratio", "Normalized DCT K(0.99)/L", (0.0, 1.05)),
        ("max_js_shift", "Max JS Drift Shift", (0.0, 1.05)),
        ("length_log10", "log10(Series Length)", (1.0, 8.6)),
    ]
    combined["length_log10"] = np.log10(np.clip(pd.to_numeric(combined["length"], errors="coerce"), 1.0, 1e12))

    fig2, axs = plt.subplots(2, 3, figsize=(15.0, 7.6))
    axs = axs.ravel()
    labels = ["TSCB v5.0", "Chimp'22", "ELF'23", "ALP'23", "Sprintz'18", "Kangaroo'26"]
    subsets = [combined] + [combined[combined["source_dir"].isin(s)] for s in PAPER_BENCHMARKS.values()]
    bar_colors = ["#1f77b4", "#d62728", "#2b8cbe", "#ae017e", "#238b45", "#d95f0e"]

    for ax, (col, title, lim) in zip(axs, axes_specs):
        y_pos = np.arange(len(labels))
        for i, (sub, color) in enumerate(zip(subsets, bar_colors)):
            vals = pd.to_numeric(sub[col], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
            if vals.empty:
                continue
            q05, q25, q50, q75, q95 = np.quantile(vals, [0.05, 0.25, 0.50, 0.75, 0.95])
            ax.plot([q05, q95], [i, i], color=color, lw=2.0, alpha=0.85)
            ax.plot([q25, q75], [i, i], color=color, lw=6.5, alpha=0.9)
            ax.scatter([q50], [i], color="white", edgecolor=color, s=26, zorder=4, lw=1.4)
        ax.set_yticks(y_pos)
        ax.set_yticklabels(labels)
        ax.invert_yaxis()
        ax.set_xlim(lim)
        ax.set_title(title, fontweight="bold")
        ax.grid(True, axis="x", ls=":", alpha=0.4)

    fig2.suptitle(
        "Per-Axis Feature Distribution Coverage (Thin Bar: P5–P95 | Thick Bar: IQR | Dot: Median)",
        fontsize=12.0, fontweight="bold", y=0.98,
    )
    fig2.tight_layout(rect=[0, 0, 1, 0.94])
    fig2.savefig(output_dir / "coverage_axes_span_comparison.png", dpi=300)
    fig2.savefig(output_dir / "coverage_axes_span_comparison.pdf")
    plt.close(fig2)

    result = {
        "nc_stats": nc_stats,
        "extra_stats": extra_stats,
        "pca_loadings": loadings,
        "benchmark_coverage": bench_metrics,
        "figures": [
            str(output_dir / "coverage_pca_hexbin_comparison.png"),
            str(output_dir / "coverage_pca_hexbin_comparison.pdf"),
            str(output_dir / "coverage_axes_span_comparison.png"),
            str(output_dir / "coverage_axes_span_comparison.pdf"),
        ],
    }
    (output_dir / "coverage_comparison_summary.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    res = run_audit(args.features_dir, args.output_dir)
    print(json.dumps({
        "pca_loadings": res["pca_loadings"],
        "benchmark_coverage": res["benchmark_coverage"],
        "nc_buckets": res["nc_stats"]["buckets"],
        "nc_domains": res["nc_stats"]["domains"],
        "nc_summary_counts": {k: res["nc_stats"][k] for k in ("n_rows", "n_datasets", "n_split_groups", "n_sources", "sampled_rows_gt500k", "sampled_pct")},
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
