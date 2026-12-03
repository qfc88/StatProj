"""Residual diagnostics and report figures from the out-of-fold predictions (Train only).

    python -m src.diagnostics

Reads outputs/predictions/predictions.csv and outputs/evaluation/mae_differences.csv
(run src.models and src.evaluate first). Writes:
- outputs/evaluation/residuals_by_distance.csv, residuals_by_departure.csv
- figures/*.png

Residual = prediction - actual (minutes). Negative = the model predicted too short.
Every group shows its number of trips. Test is never read here.
"""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from src import contract
from src.paths import PROJECT_ROOT, output_paths

FIGURE_DIR = PROJECT_ROOT / "figures"

# Fixed order and colours (reference categorical palette, slots 1-3); the baseline is a
# neutral grey reference. Each model also has its own marker, so colour is never the only cue.
MODEL_STYLE = {
    "baseline_median": {"label": "Baseline (median)", "color": "#8c8c8c", "marker": "s"},
    "median_regression": {"label": "Median regression (main)", "color": "#257de0", "marker": "o"},
    "tree_median": {"label": "Tree, median loss (benchmark)", "color": "#f47230", "marker": "D"},
    "gamma_regression": {"label": "Gamma GLM (mean)", "color": "#00b894", "marker": "^"},
}
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"

DISTANCE_BINS = [-0.01, 1, 3, 6, 10, 20, 50, np.inf]
DISTANCE_LABELS = ["0-1", "1-3", "3-6", "6-10", "10-20", "20-50", ">50"]
DEPARTURE_BINS = [-1, 299, 539, 899, 1139, 1440]
DEPARTURE_LABELS = ["00-05", "05-09\nAM peak", "09-15", "15-19\nPM peak", "19-24"]


def residual_table(predictions: pd.DataFrame, modelling_train: pd.DataFrame) -> pd.DataFrame:
    """One row per (trip, model) with actual, prediction, residual and the grouping columns."""
    trips = predictions.merge(modelling_train, on="TDCASEID", how="left", validate="many_to_one")
    trips["residual"] = trips["prediction_min"] - trips[contract.TARGET]
    trips["abs_error"] = trips["residual"].abs()
    trips["distance_bin"] = pd.cut(trips["distance_miles"], DISTANCE_BINS, labels=DISTANCE_LABELS)
    trips["distance_bin"] = trips["distance_bin"].cat.add_categories("missing").fillna("missing")
    trips["departure_period"] = pd.cut(trips["departure_minute"], DEPARTURE_BINS, labels=DEPARTURE_LABELS)
    return trips


def summarise_residuals(trips: pd.DataFrame, by: str) -> pd.DataFrame:
    """Median residual with its interquartile range, and MAE, per model and group."""
    grouped = trips.groupby(["model", by], observed=True)
    return grouped.agg(
        n_trips=("residual", "size"),
        median_residual=("residual", "median"),
        q25_residual=("residual", lambda r: r.quantile(0.25)),
        q75_residual=("residual", lambda r: r.quantile(0.75)),
        mae=("abs_error", "mean"),
    ).reset_index()


def _style_axes(ax, title: str, xlabel: str, ylabel: str) -> None:
    ax.set_title(title, loc="left", fontsize=12, color=TEXT, pad=10)
    ax.set_xlabel(xlabel, color=MUTED)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(MUTED)
    ax.tick_params(colors=MUTED)


def plot_residual_profile(summary: pd.DataFrame, by: str, models: list, title: str, xlabel: str, path) -> None:
    """Median residual (line) and interquartile range (band) per group; trip counts under the axis."""
    fig, ax = plt.subplots(figsize=(8, 5.0), dpi=150)
    groups = list(summary.loc[summary["model"] == models[0], by])
    x = np.arange(len(groups))
    ax.axhline(0, color=TEXT, linewidth=1)
    offsets = np.linspace(-0.12, 0.12, len(models))
    for offset, model in zip(offsets, models):
        rows = summary[summary["model"] == model].set_index(by).loc[groups]
        style = MODEL_STYLE[model]
        ax.vlines(x + offset, rows["q25_residual"], rows["q75_residual"], color=style["color"], linewidth=2, alpha=0.6)
        ax.plot(x + offset, rows["median_residual"], color=style["color"], linewidth=2,
                marker=style["marker"], markersize=7, markeredgecolor="white", label=style["label"])
    counts = summary.loc[summary["model"] == models[0], "n_trips"].to_numpy()
    ax.set_xticks(x, [f"{g}\nn={n:,}" for g, n in zip(groups, counts)])
    _style_axes(ax, title, xlabel, "Prediction - actual (minutes)\nmedian, bar = middle 50%")
    ax.legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(0, -0.28), ncol=len(models))
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_mae_by_mode(trips: pd.DataFrame, path) -> None:
    """Dot plot of out-of-fold MAE per mode group and model, with trip counts."""
    table = trips.groupby(["mode_group", "model"]).agg(mae=("abs_error", "mean"), n=("abs_error", "size")).reset_index()
    order = ["car_van_suv_pickup", "public_transit", "walk", "bike"]
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=150)
    y = np.arange(len(order))
    offsets = np.linspace(-0.24, 0.24, len(MODEL_STYLE))
    for offset, (model, style) in zip(offsets, MODEL_STYLE.items()):
        rows = table[table["model"] == model].set_index("mode_group").loc[order]
        ax.plot(rows["mae"], y + offset, linestyle="none", marker=style["marker"], markersize=8,
                color=style["color"], markeredgecolor="white", label=style["label"])
    counts = table[table["model"] == "baseline_median"].set_index("mode_group").loc[order, "n"]
    small = ["" if n >= 100 else "  (descriptive)" for n in counts]
    ax.set_yticks(y, [f"{mode}\nn={n:,}{s}" for mode, n, s in zip(order, counts, small)])
    ax.invert_yaxis()
    _style_axes(ax, "Out-of-fold MAE by mode (Train, 5 household folds)", "MAE (minutes)", "")
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.grid(axis="y", visible=False)
    ax.set_xlim(left=0)
    ax.legend(frameon=False, fontsize=9, loc="lower right")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_mae_differences(differences: pd.DataFrame, path) -> None:
    """MAE difference with 95% paired household bootstrap interval for each fixed comparison."""
    rows = differences.iloc[::-1].reset_index(drop=True)
    labels = [f"{MODEL_STYLE[a]['label'].split(' (')[0]}  vs  {MODEL_STYLE[b]['label'].split(' (')[0]}"
              for a, b in zip(rows["model"], rows["compared_with"])]
    fig, ax = plt.subplots(figsize=(8, 3.6), dpi=150)
    y = np.arange(len(rows))
    ax.axvline(0, color=TEXT, linewidth=1)
    ax.hlines(y, rows["ci_low_95"], rows["ci_high_95"], color="#257de0", linewidth=2)
    ax.plot(rows["mae_difference"], y, "o", color="#257de0", markersize=8, markeredgecolor="white")
    for yi, value in zip(y, rows["mae_difference"]):
        ax.annotate(f"{value:+.2f}", (value, yi), textcoords="offset points", xytext=(0, 8),
                    ha="center", fontsize=8, color=TEXT)
    ax.set_yticks(y, labels)
    _style_axes(ax, f"MAE difference with 95% interval\npaired household bootstrap, n = {rows['n_trips'].iloc[0]:,} trips",
                "Minutes (negative = first model has lower error)", "")
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def main() -> None:
    paths = output_paths()
    train = contract.load_modelling_table(paths["train"])
    predictions = contract.read_csv(paths["predictions"])
    differences = pd.read_csv(paths["metrics"].parent / "mae_differences.csv")
    trips = residual_table(predictions, train)

    FIGURE_DIR.mkdir(exist_ok=True)
    main_models = ["median_regression", "tree_median", "gamma_regression"]
    by_distance = summarise_residuals(trips, "distance_bin")
    by_departure = summarise_residuals(trips, "departure_period")
    by_distance.to_csv(paths["metrics"].parent / "residuals_by_distance.csv", index=False)
    by_departure.to_csv(paths["metrics"].parent / "residuals_by_departure.csv", index=False)

    plot_residual_profile(by_distance, "distance_bin", main_models,
                          "Residuals by home-work distance (out-of-fold, Train)", "Home-work distance (miles)",
                          FIGURE_DIR / "residuals_by_distance.png")
    plot_residual_profile(by_departure, "departure_period", main_models,
                          "Residuals by departure time (out-of-fold, Train)", "Departure time",
                          FIGURE_DIR / "residuals_by_departure.png")
    plot_mae_by_mode(trips, FIGURE_DIR / "mae_by_mode.png")
    plot_mae_differences(differences, FIGURE_DIR / "mae_differences.png")

    with pd.option_context("display.width", 200):
        print(by_distance.round(1).to_string(index=False))
        print(by_departure.round(1).to_string(index=False))
    print(f"\nFigures written to {FIGURE_DIR}")


if __name__ == "__main__":
    main()
