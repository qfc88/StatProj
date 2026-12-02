"""Baseline and models (owner: Anthony).

    python -m src.models             # real Train table and folds
    python -m src.models --fixture   # fake data

Goal: for every model, an out-of-fold prediction for every trip in folds.csv, written to
outputs/predictions/predictions.csv (CONTRACT.md, section 6). Suggested order:
1. baseline_median   (required) - median duration of the fit rows in each fold
2. median_regression (required) - quantile 0.5
3. tree_median       (benchmark) - gradient-boosted trees with quantile 0.5
4. gamma_regression  (log link; estimates the conditional mean of positive durations)
Imputation, encoding and scaling must be learned inside each fold's fit rows only.
"""

import argparse
import logging

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import GammaRegressor, QuantileRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

from src import contract
from src.paths import output_paths

logger = logging.getLogger(__name__)


def _departure_cycle(minutes: pd.DataFrame) -> np.ndarray:
    """Encode local clock time on a 24-hour circle."""
    angle = minutes.to_numpy() * (2 * np.pi / (24 * 60))
    return np.column_stack((np.sin(angle), np.cos(angle)))


def _preprocessor(distance, category_encoder: OneHotEncoder) -> ColumnTransformer:
    return ColumnTransformer([
        ("distance", distance, ["distance_miles"]),
        ("departure", FunctionTransformer(_departure_cycle), ["departure_minute"]),
        ("categories", category_encoder,
         ["distance_status", "mode_group", "direction", "residential_context"]),
    ])


def _linear_preprocessor() -> ColumnTransformer:
    return _preprocessor(
        SimpleImputer(strategy="median", keep_empty_features=True),
        OneHotEncoder(drop="first", handle_unknown="ignore"),
    )


def _median_regression() -> Pipeline:
    return Pipeline([
        ("preprocess", _linear_preprocessor()),
        ("regression", QuantileRegressor(quantile=0.5, alpha=0.0, solver="highs")),
    ])


def _tree_median() -> Pipeline:
    preprocess = _preprocessor(
        "passthrough",  # The tree learns how to route missing distances.
        OneHotEncoder(handle_unknown="ignore", sparse_output=False),
    )
    return Pipeline([
        ("preprocess", preprocess),
        ("regression", HistGradientBoostingRegressor(
            loss="quantile", quantile=0.5, early_stopping=False, random_state=42,
        )),
    ])


def _gamma_regression() -> Pipeline:
    return Pipeline([
        ("preprocess", _linear_preprocessor()),
        ("scale", StandardScaler(with_mean=False)),
        ("regression", GammaRegressor(alpha=0.001, solver="newton-cholesky", max_iter=1000)),
    ])


def predict_out_of_fold(modelling_train: pd.DataFrame, folds: pd.DataFrame) -> pd.DataFrame:
    """Return predictions with columns TDCASEID, fold, model, prediction_min."""
    contract.check_folds(folds, modelling_train)
    trips = folds.merge(
        modelling_train[["TDCASEID", "HOUSEID", contract.TARGET, *contract.PREDICTORS]],
        on=["TDCASEID", "HOUSEID"],
        how="left",
        validate="one_to_one",
    )
    if trips[contract.TARGET].isna().any():
        raise contract.ContractError("each fold row must match a modelling Train trip and household")

    expected_folds = range(1, contract.N_FOLDS + 1)
    if set(trips["fold"]) != set(expected_folds):
        raise contract.ContractError(f"models require all {contract.N_FOLDS} Train folds")

    model_builders = {"median_regression": _median_regression, "tree_median": _tree_median}
    predictions = {
        name: trips[["TDCASEID", "fold"]].assign(model=name, prediction_min=np.nan)
        for name in ("baseline_median", *model_builders, "gamma_regression")
    }
    for held_out_fold in expected_folds:
        held_out = trips["fold"] == held_out_fold
        fit_trips = trips.loc[~held_out]
        fit_durations = fit_trips[contract.TARGET]
        predictions["baseline_median"].loc[held_out, "prediction_min"] = fit_durations.median()

        fit_predictors = fit_trips[contract.PREDICTORS]
        held_out_predictors = trips.loc[held_out, contract.PREDICTORS]
        for name, build_model in model_builders.items():
            model = build_model()
            model.fit(fit_predictors, fit_durations)
            held_out_predictions = model.predict(held_out_predictors)
            predictions[name].loc[held_out, "prediction_min"] = np.maximum(held_out_predictions, 0.0)

        positive = fit_durations.gt(0)
        logger.info(
            "gamma_regression fold %d: excluded %d zero-minute training trips",
            held_out_fold, fit_durations.eq(0).sum(),
        )
        if positive.any():
            gamma = _gamma_regression()
            gamma.fit(fit_predictors.loc[positive], fit_durations.loc[positive])
            gamma_predictions = gamma.predict(held_out_predictors)
        else:
            logger.warning(
                "gamma_regression fold %d: no positive training durations; using 0 minutes",
                held_out_fold,
            )
            gamma_predictions = 0.0
        predictions["gamma_regression"].loc[held_out, "prediction_min"] = gamma_predictions
    return pd.concat(predictions.values(), ignore_index=True)


def main(fixture: bool) -> None:
    paths = output_paths(fixture)
    train = contract.load_modelling_table(paths["train"])
    folds = contract.read_csv(paths["folds"])
    predictions = predict_out_of_fold(train, folds)
    contract.check_predictions(predictions, folds)
    paths["predictions"].parent.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(paths["predictions"], index=False)
    print(predictions.groupby("model").size())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", action="store_true", help="use the fake data in outputs/fixture")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main(parser.parse_args().fixture)
