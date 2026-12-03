"""Scoring (owner: Galvin).

    python -m src.evaluate             # real predictions

Goal: score out-of-fold predictions with the metrics fixed in CONTRACT.md, section 7,
and write outputs/evaluation/metrics.csv. Check first with a hand-worked example:
actual [10, 20, 30] and prediction [15, 20, 25] give MAE = 10/3 minutes.
"""

import numpy as np
import pandas as pd

from src import contract
from src.paths import output_paths

# Subgroups reported next to the overall result (CONTRACT.md, section 7).
SUBGROUP_COLUMNS = ["mode_group", "residential_context"]


def weighted_error_quantile(errors, weights, share: float) -> float:
    """Smallest error whose cumulative weight reaches at least `share` of the total weight.

    This is the rule fixed in CONTRACT.md, section 7 (the EDA's weighted median rule).
    With equal weights and share 0.5 it gives the lower middle value, e.g. [1, 2, 3, 4] -> 2.
    """
    errors, weights = np.asarray(errors, dtype=float), np.asarray(weights, dtype=float)
    order = np.argsort(errors, kind="stable")
    cumulative = np.cumsum(weights[order])
    position = np.searchsorted(cumulative, share * cumulative[-1], side="left")
    return float(errors[order][position])


def _summarise_errors(rows: pd.DataFrame) -> dict:
    """All metrics for one set of trips: absolute errors in minutes, unweighted and weighted.

    bias = mean of (prediction - actual): a diagnostic of direction only (negative = the
    model predicts too short on average). It is not an accuracy metric, because over- and
    under-predictions cancel out; accuracy is judged on the absolute errors.
    """
    errors, weights = rows["abs_error"], rows[contract.WEIGHT]
    return {
        "n_trips": len(rows),
        "mae": errors.mean(),
        "median_ae": errors.median(),
        "p90_ae": errors.quantile(0.9),
        "mae_weighted": np.average(errors, weights=weights),
        "median_ae_weighted": weighted_error_quantile(errors, weights, 0.5),
        "p90_ae_weighted": weighted_error_quantile(errors, weights, 0.9),
        "bias": rows["signed_error"].mean(),
        "bias_weighted": np.average(rows["signed_error"], weights=weights),
    }


def score_predictions_by_group(predictions: pd.DataFrame, modelling_train: pd.DataFrame) -> pd.DataFrame:
    """Return one row per model (and per subgroup) with n_trips and the metrics.

    Columns: model, grouping ("all", "mode_group" or "residential_context"), group,
    n_trips, then the metrics. Every model is scored on exactly the same trips.
    """
    columns = ["TDCASEID", contract.TARGET, contract.WEIGHT, *SUBGROUP_COLUMNS]
    scored = predictions.merge(modelling_train[columns], on="TDCASEID", how="left", validate="many_to_one")
    if scored[contract.TARGET].isna().any():
        raise contract.ContractError("some predictions have no observed duration in the modelling Train table")
    trips_per_model = scored.groupby("model")["TDCASEID"].nunique()
    if trips_per_model.nunique() != 1:
        raise contract.ContractError(f"models are not scored on the same trips: {trips_per_model.to_dict()}")
    scored["signed_error"] = scored["prediction_min"] - scored[contract.TARGET]
    scored["abs_error"] = scored["signed_error"].abs()

    rows = []
    for model, model_rows in scored.groupby("model", sort=True):
        rows.append({"model": model, "grouping": "all", "group": "all", **_summarise_errors(model_rows)})
        for grouping in SUBGROUP_COLUMNS:
            for group, group_rows in model_rows.groupby(grouping, sort=True):
                rows.append({"model": model, "grouping": grouping, "group": group, **_summarise_errors(group_rows)})
    return pd.DataFrame(rows)


def bootstrap_mae_differences(predictions: pd.DataFrame, modelling_train: pd.DataFrame,
                              comparisons: list, n_resamples: int = 2000, seed: int = 0) -> pd.DataFrame:
    """Paired household bootstrap of MAE(a) - MAE(b) for each (a, b) in `comparisons`.

    Households are resampled with replacement, because trips of one household are not
    independent. Both models are scored on the same resampled households each time, so the
    interval reflects the difference itself. An interval that excludes 0 means a reliable gap.
    """
    errors = predictions.merge(modelling_train[["TDCASEID", "HOUSEID", contract.TARGET]], on="TDCASEID")
    errors["abs_error"] = (errors["prediction_min"] - errors[contract.TARGET]).abs()
    per_trip = errors.pivot(index=["TDCASEID", "HOUSEID"], columns="model", values="abs_error").reset_index()
    error_sums = per_trip.groupby("HOUSEID").sum(numeric_only=True)        # sum of errors per household
    trip_counts = per_trip.groupby("HOUSEID").size().to_numpy()
    rng = np.random.default_rng(seed)
    draws = [rng.integers(0, len(error_sums), len(error_sums)) for _ in range(n_resamples)]

    rows = []
    for a, b in comparisons:
        gap = error_sums[a].to_numpy() - error_sums[b].to_numpy()        # per household, in minutes
        resampled = [gap[d].sum() / trip_counts[d].sum() for d in draws]
        rows.append({"model": a, "compared_with": b, "n_trips": int(trip_counts.sum()),
                     "n_households": len(error_sums),
                     "mae_difference": gap.sum() / trip_counts.sum(),
                     "ci_low_95": np.percentile(resampled, 2.5), "ci_high_95": np.percentile(resampled, 97.5)})
    return pd.DataFrame(rows)


# Comparisons fixed before results: each method against the baseline, the benchmark tree
# against the main model, and the mean-based Gamma against the main model.
COMPARISONS = [
    ("median_regression", "baseline_median"),
    ("tree_median", "baseline_median"),
    ("gamma_regression", "baseline_median"),
    ("tree_median", "median_regression"),
    ("gamma_regression", "median_regression"),
]


def main() -> None:
    paths = output_paths()
    train = contract.load_modelling_table(paths["train"])
    folds = contract.read_csv(paths["folds"])
    predictions = contract.read_csv(paths["predictions"])
    contract.check_folds(folds, train)
    contract.check_predictions(predictions, folds)
    metrics = score_predictions_by_group(predictions, train)
    paths["metrics"].parent.mkdir(parents=True, exist_ok=True)
    metrics.to_csv(paths["metrics"], index=False)
    differences = bootstrap_mae_differences(predictions, train, COMPARISONS)
    differences.to_csv(paths["metrics"].parent / "mae_differences.csv", index=False)
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(metrics.round(2).to_string(index=False))
        print("\nPaired household bootstrap, MAE difference in minutes (negative = first model better):")
        print(differences.round(2).to_string(index=False))


if __name__ == "__main__":
    main()
