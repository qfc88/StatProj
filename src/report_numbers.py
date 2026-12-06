"""Supporting numbers for the report: coefficients, sensitivity checks, failure cases.

    python -m src.report_numbers          # about 3 minutes (two extra tree runs)

Run after src.models, src.evaluate and src.score_test. Writes outputs/evaluation/:
- coefficients.csv      median regression fitted on all modelling Train rows, with a
                        household bootstrap 95% interval (interpretation only)
- sensitivity.csv       out-of-fold MAE under alternative decisions (Train only)
- failure_cases.csv     out-of-fold MAE by distance band, incl. > 100 miles (Train)
- data_facts.csv        rounding of the target, effective sample size, duration spread
- test_by_context.csv   Test MAE by residential context x distance band (descriptive,
                        post-hoc; nothing here changes the locked model)

The model, inputs and settings are the ones locked in docs/MODEL_CHOICE.md.
"""

import numpy as np
import pandas as pd
from sklearn.model_selection import KFold

from src import contract
from src.models import CommuteFeatures, _fit, build_models, predict_out_of_fold
from src.paths import output_paths

SEED = 42
N_BOOTSTRAP = 200
DISTANCE_BANDS = [-0.01, 10, 20, 50, 100, np.inf]
DISTANCE_BAND_LABELS = ["0-10", "10-20", "20-50", "50-100", ">100"]


def mae(predictions: pd.DataFrame, train: pd.DataFrame, model: str) -> float:
    rows = predictions[predictions["model"] == model].merge(train[["TDCASEID", contract.TARGET]], on="TDCASEID")
    return float((rows["prediction_min"] - rows[contract.TARGET]).abs().mean())


def coefficients(train: pd.DataFrame) -> pd.DataFrame:
    """Median regression on all Train rows; household bootstrap interval for each coefficient."""
    pipeline = build_models()["median_regression"]
    pipeline.fit(train[contract.PREDICTORS], train[contract.TARGET])
    names = ["intercept", *pipeline[0].transform(train[contract.PREDICTORS]).columns]
    estimate = np.r_[pipeline[-1].intercept_, pipeline[-1].coef_]

    households = train["HOUSEID"].unique()
    by_house = {h: idx for h, idx in train.groupby("HOUSEID").indices.items()}
    rng = np.random.default_rng(SEED)
    draws = []
    for _ in range(N_BOOTSTRAP):
        picked = rng.choice(households, len(households), replace=True)
        rows = train.iloc[np.concatenate([by_house[h] for h in picked])]
        fitted = build_models()["median_regression"].fit(rows[contract.PREDICTORS], rows[contract.TARGET])
        draws.append(np.r_[fitted[-1].intercept_, fitted[-1].coef_])
    draws = np.array(draws)
    return pd.DataFrame({"term": names, "estimate": estimate,
                         "ci_low_95": np.percentile(draws, 2.5, axis=0),
                         "ci_high_95": np.percentile(draws, 97.5, axis=0)})


def trip_level_folds(train: pd.DataFrame) -> pd.DataFrame:
    """Folds that ignore households (the design we rejected), to show its optimism."""
    trips = train.sort_values("TDCASEID").reset_index(drop=True)
    folds = trips[["TDCASEID", "HOUSEID"]].copy()
    for number, (_, held_out) in enumerate(KFold(5, shuffle=True, random_state=SEED).split(trips), start=1):
        folds.loc[held_out, "fold"] = number
    return folds.astype({"fold": int})


def sensitivity(train: pd.DataFrame, folds: pd.DataFrame, predictions: pd.DataFrame) -> pd.DataFrame:
    rows = [{"check": "main design (household folds)", "model": m, "mae": mae(predictions, train, m)}
            for m in ["baseline_median", "median_regression", "tree_median"]]

    capped = {"median_regression": build_models()["median_regression"]}
    capped["median_regression"].set_params(commutefeatures__distance_cap_quantile=0.99)
    p = predict_out_of_fold(train, folds, models=capped)
    rows.append({"check": "distance capped at fold p99", "model": "median_regression",
                 "mae": mae(p, train, "median_regression")})

    models = build_models()
    p = predict_out_of_fold(train, trip_level_folds(train),
                            models={k: models[k] for k in ["median_regression", "tree_median"]})
    for m in ["baseline_median", "median_regression", "tree_median"]:
        rows.append({"check": "trip-level folds (households split)", "model": m, "mae": mae(p, train, m)})
    return pd.DataFrame(rows)


def failure_cases(train: pd.DataFrame, predictions: pd.DataFrame) -> pd.DataFrame:
    trips = predictions.merge(train, on="TDCASEID")
    trips["abs_error"] = (trips["prediction_min"] - trips[contract.TARGET]).abs()
    trips["signed_error"] = trips["prediction_min"] - trips[contract.TARGET]
    trips["band"] = pd.cut(trips["distance_miles"], DISTANCE_BANDS, labels=DISTANCE_BAND_LABELS)
    trips["band"] = trips["band"].cat.add_categories("missing").fillna("missing")
    return (trips.groupby(["model", "band"], observed=True)
            .agg(n_trips=("abs_error", "size"), mae=("abs_error", "mean"),
                 median_signed_error=("signed_error", "median"),
                 median_actual=(contract.TARGET, "median"))
            .reset_index())


def data_facts(train: pd.DataFrame) -> pd.DataFrame:
    y, w = train[contract.TARGET], train[contract.WEIGHT]
    facts = {
        "train_trips": len(train), "train_households": train["HOUSEID"].nunique(),
        "share_duration_multiple_of_5": float((y % 5 == 0).mean()),
        "duration_median": float(y.median()), "duration_mean": float(y.mean()),
        "duration_p90": float(y.quantile(0.9)), "duration_max": float(y.max()),
        "share_distance_missing": float(train["distance_miles"].isna().mean()),
        "kish_effective_n": float(w.sum() ** 2 / (w ** 2).sum()),
        "share_rural_unweighted": float((train["residential_context"] == "rural").mean()),
        "share_rural_weighted": float(w[train["residential_context"] == "rural"].sum() / w.sum()),
        "median_distance_rural": float(train.loc[train["residential_context"] == "rural", "distance_miles"].median()),
        "median_distance_urban": float(train.loc[train["residential_context"] == "urban", "distance_miles"].median()),
        "median_duration_rural": float(y[train["residential_context"] == "rural"].median()),
        "median_duration_urban": float(y[train["residential_context"] == "urban"].median()),
    }
    for mode, share in train["mode_group"].value_counts(normalize=True).items():
        facts[f"share_mode_{mode}"] = float(share)
    return pd.DataFrame({"fact": facts.keys(), "value": facts.values()})


def test_by_context(test: pd.DataFrame, test_predictions: pd.DataFrame) -> pd.DataFrame:
    trips = test_predictions.merge(test, on="TDCASEID")
    trips["abs_error"] = (trips["prediction_min"] - trips[contract.TARGET]).abs()
    trips["band"] = pd.cut(trips["distance_miles"], DISTANCE_BANDS, labels=DISTANCE_BAND_LABELS)
    trips["band"] = trips["band"].cat.add_categories("missing").fillna("missing")
    return (trips.groupby(["model", "residential_context", "band"], observed=True)
            .agg(n_trips=("abs_error", "size"), mae=("abs_error", "mean"),
                 abs_error_sum=("abs_error", "sum"))
            .reset_index())


def large_errors(predictions: pd.DataFrame, table: pd.DataFrame, partition: str) -> pd.DataFrame:
    """How much of the error comes from a few trips with an error above 60 minutes."""
    trips = predictions.merge(table, on="TDCASEID")
    trips["abs_error"] = (trips["prediction_min"] - trips[contract.TARGET]).abs()
    rows = []
    for (model, context), g in trips.groupby(["model", "residential_context"]):
        big = g["abs_error"] > 60
        rows.append({"partition": partition, "model": model, "residential_context": context,
                     "n_trips": len(g), "n_error_over_60": int(big.sum()),
                     "share_of_error_sum": float(g.loc[big, "abs_error"].sum() / g["abs_error"].sum()),
                     "mae": g["abs_error"].mean(), "mae_without_them": g.loc[~big, "abs_error"].mean()})
    return pd.DataFrame(rows)


def tree_gain_by_band(train: pd.DataFrame, predictions: pd.DataFrame) -> pd.DataFrame:
    """Where the tree's lower out-of-fold error comes from: total and per-trip gain by band,
    with a paired household bootstrap interval of the MAE difference within each band."""
    from src.diagnostics import DISTANCE_BINS, DISTANCE_LABELS
    from src.evaluate import bootstrap_mae_differences
    pair = predictions[predictions["model"].isin(["median_regression", "tree_median"])]
    trips = train[["TDCASEID", "distance_miles"]].copy()
    trips["band"] = pd.cut(trips["distance_miles"], DISTANCE_BINS, labels=DISTANCE_LABELS)
    trips["band"] = trips["band"].cat.add_categories("missing").fillna("missing").astype(str)
    trips.loc[trips["distance_miles"] > 20, "band_group"] = "over_20"
    errors = pair.merge(train[["TDCASEID", contract.TARGET]], on="TDCASEID")
    errors["abs_error"] = (errors["prediction_min"] - errors[contract.TARGET]).abs()
    wide = errors.pivot(index="TDCASEID", columns="model", values="abs_error").reset_index().merge(trips, on="TDCASEID")
    total_gain = (wide["median_regression"] - wide["tree_median"]).sum()
    rows = []
    for band, ids in [*wide.groupby("band")["TDCASEID"], ("over_20 (20-50 and >50)", wide.loc[wide["distance_miles"] > 20, "TDCASEID"])]:
        part = wide[wide["TDCASEID"].isin(ids)]
        gain = (part["median_regression"] - part["tree_median"]).sum()
        ci = bootstrap_mae_differences(pair[pair["TDCASEID"].isin(ids)], train,
                                       [("tree_median", "median_regression")], n_resamples=2000)
        rows.append({"band": band, "n_trips": len(part), "total_gain_min": gain,
                     "share_of_total_gain": gain / total_gain, "gain_per_trip": gain / len(part),
                     "tree_minus_main_mae": float(ci["mae_difference"].iloc[0]),
                     "ci_low_95": float(ci["ci_low_95"].iloc[0]), "ci_high_95": float(ci["ci_high_95"].iloc[0])})
    return pd.DataFrame(rows)


def main() -> None:
    paths = output_paths()
    out = paths["metrics"].parent
    train = contract.load_modelling_table(paths["train"])
    test = contract.load_modelling_table(paths["test"])
    folds = contract.read_csv(paths["folds"])
    predictions = contract.read_csv(paths["predictions"])

    tables = {
        "data_facts.csv": data_facts(train),
        "coefficients.csv": coefficients(train),
        "failure_cases.csv": failure_cases(train, predictions),
        "tree_gain_by_band.csv": tree_gain_by_band(train, predictions),
        "test_by_context.csv": test_by_context(test, contract.read_csv(out / "test_predictions.csv")),
        "large_errors.csv": pd.concat([
            large_errors(predictions, train, "train_out_of_fold"),
            large_errors(contract.read_csv(out / "test_predictions.csv"), test, "test")]),
        "sensitivity.csv": sensitivity(train, folds, predictions),
    }
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        for name, table in tables.items():
            table.to_csv(out / name, index=False)
            print(f"\n== {name}\n{table.round(3).to_string(index=False)}")


if __name__ == "__main__":
    main()
