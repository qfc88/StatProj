"""Baseline and models (owner: Anthony).

    python -m src.models             # real Train table and folds

Goal: for every model, an out-of-fold prediction for every trip in folds.csv, written to
outputs/predictions/predictions.csv (CONTRACT.md, section 6).

| model             | role                         | estimates             |
|-------------------|------------------------------|-----------------------|
| baseline_median   | the bar to beat              | median, no predictors |
| median_regression | main model, interpretable    | conditional median    |
| tree_median       | flexible benchmark           | conditional median    |
| gamma_regression  | parametric alternative       | conditional MEAN      |

Every learned step (median distance for imputation, scaling, model fit) is fitted on the
fit rows of each fold only, so the held-out fold never influences its own prediction.
"""

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import GammaRegressor, QuantileRegressor
from sklearn.model_selection import GridSearchCV, GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from src import contract
from src.paths import output_paths

RANDOM_SEED = 42
MINUTES_PER_DAY = 1440

# One-hot categories. The first value of each list is the reference level (no column),
# so the intercept means: car trip, distance recorded, home to work, urban.
CATEGORY_LEVELS = {
    "mode_group": ["car_van_suv_pickup", "public_transit", "walk", "bike"],
    "distance_status": ["recorded", "appropriate_skip", "not_ascertained"],
    "direction": ["home_to_work", "work_to_home"],
    "residential_context": ["urban", "rural"],
}
NON_CAR_MODES = CATEGORY_LEVELS["mode_group"][1:]


class CommuteFeatures(BaseEstimator, TransformerMixin):
    """Turn the six contract predictors into numeric model inputs.

    Learned in fit (fit rows only): the median recorded distance, used to fill missing distance.
    Fixed rules (no learning): log distance, clock position of the departure time, one-hot
    categories and, when `mode_interactions` is True, log distance x mode for the linear models.
    """

    def __init__(self, mode_interactions: bool = True, distance_cap_quantile: float = None):
        self.mode_interactions = mode_interactions
        self.distance_cap_quantile = distance_cap_quantile

    def fit(self, X: pd.DataFrame, y=None):
        self.fill_distance_ = float(X["distance_miles"].median())
        # Optional cap for implausible distances (sensitivity check), learned on the fit rows.
        self.distance_cap_ = (float(X["distance_miles"].quantile(self.distance_cap_quantile))
                              if self.distance_cap_quantile else np.inf)
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        out = pd.DataFrame(index=X.index)
        distance = X["distance_miles"].fillna(self.fill_distance_).clip(upper=self.distance_cap_)
        # log(1 + miles): the first miles add more minutes than later ones, and a few
        # implausible distances (hundreds of miles) no longer dominate a linear fit.
        out["log_distance"] = np.log1p(distance)
        # Departure time on a clock face: 23:59 sits next to 00:00. The second harmonic
        # (2 x angle) lets the curve have two peaks, morning and evening.
        angle = 2 * np.pi * X["departure_minute"].astype(float) / MINUTES_PER_DAY
        out["departure_sin"], out["departure_cos"] = np.sin(angle), np.cos(angle)
        out["departure_sin2"], out["departure_cos2"] = np.sin(2 * angle), np.cos(2 * angle)
        for column, levels in CATEGORY_LEVELS.items():
            for level in levels[1:]:
                out[f"{column}={level}"] = (X[column] == level).astype(float)
        if self.mode_interactions:
            # A mile on foot or by bus takes longer than a mile by car: one slope per mode.
            for mode in NON_CAR_MODES:
                out[f"log_distance:{mode}"] = out["log_distance"] * out[f"mode_group={mode}"]
        return out


def build_models() -> dict:
    """The fitted-per-fold pipelines, keyed by the model name written to predictions.csv."""
    return {
        # Linear median regression; alpha=0 means no penalty, so coefficients stay readable in minutes.
        "median_regression": make_pipeline(
            CommuteFeatures(mode_interactions=True),
            QuantileRegressor(quantile=0.5, alpha=0.0, solver="highs"),
        ),
        # Gradient-boosted trees with the median (quantile 0.5) loss. Trees find interactions
        # themselves, so none are added. Leaf size and tree size are tuned inside each fit
        # (see TREE_GRID and _fit), never on the held-out fold.
        "tree_median": make_pipeline(
            CommuteFeatures(mode_interactions=False),
            HistGradientBoostingRegressor(
                loss="quantile", quantile=0.5, learning_rate=0.05, max_iter=300,
                max_leaf_nodes=15, min_samples_leaf=40, random_state=RANDOM_SEED,
            ),
        ),
        # Gamma GLM with log link: models the conditional MEAN of positive durations.
        "gamma_regression": make_pipeline(
            CommuteFeatures(mode_interactions=True),
            StandardScaler(),
            GammaRegressor(alpha=1e-4, max_iter=1000),
        ),
    }


# Tree settings tried inside each fit. min_samples_leaf includes small values so that rare
# groups (bike: about 18 trips per fit) can get their own leaves; max_leaf_nodes limits
# how complex each tree can be.
TREE_GRID = {
    "histgradientboostingregressor__min_samples_leaf": [5, 10, 20, 40],
    "histgradientboostingregressor__max_leaf_nodes": [7, 15, 31],
}
INNER_FOLDS = 4


def _fit(name: str, pipeline, rows: pd.DataFrame, target: pd.Series):
    """Fit one model on the fit rows of a fold. Returns (fitted model, chosen settings or None).

    For the tree, the settings are chosen by an inner cross-validation on the fit rows only,
    grouped by household, scored by MAE. The held-out fold is never seen.
    """
    if name != "tree_median":
        return pipeline.fit(rows[contract.PREDICTORS], target), None
    search = GridSearchCV(pipeline, TREE_GRID, cv=GroupKFold(n_splits=INNER_FOLDS),
                          scoring="neg_mean_absolute_error", n_jobs=-1)
    search.fit(rows[contract.PREDICTORS], target, groups=rows["HOUSEID"])
    chosen = {key.split("__")[1]: value for key, value in search.best_params_.items()}
    return search.best_estimator_, chosen


def predict_out_of_fold(modelling_train: pd.DataFrame, folds: pd.DataFrame,
                        models: dict = None, log: list = None) -> pd.DataFrame:
    """Return predictions with columns TDCASEID, fold, model, prediction_min.

    `models` defaults to build_models(); pass another dict to run a sensitivity variant.
    If `log` is a list, the tree settings chosen in each fold are appended to it.
    """
    trips = folds.merge(modelling_train, on=["TDCASEID", "HOUSEID"], how="left", validate="one_to_one")
    if trips[contract.TARGET].isna().any():
        raise contract.ContractError("every fold row must match a modelling Train trip")

    results = []
    for fold in sorted(trips["fold"].unique()):
        held_out = trips["fold"] == fold
        fit_rows, test_rows = trips.loc[~held_out], trips.loc[held_out]
        y_fit = fit_rows[contract.TARGET]
        ids = test_rows[["TDCASEID", "fold"]]

        results.append(ids.assign(model="baseline_median", prediction_min=float(y_fit.median())))
        for name, pipeline in (models or build_models()).items():
            rows, target = fit_rows, y_fit
            if name.startswith("gamma_regression"):
                # Gamma needs durations > 0; the 0-minute trips are left out of the fit
                # but every held-out trip still gets a prediction.
                rows, target = fit_rows.loc[y_fit > 0], y_fit.loc[y_fit > 0]
            fitted, chosen = _fit(name, pipeline, rows, target)
            if chosen is not None and log is not None:
                log.append({"fold": fold, "model": name, **chosen})
            predicted = np.clip(fitted.predict(test_rows[contract.PREDICTORS]), 0, None)
            results.append(ids.assign(model=name, prediction_min=predicted))
    return pd.concat(results, ignore_index=True)[contract.PREDICTION_COLUMNS]


def main() -> None:
    paths = output_paths()
    train = contract.load_modelling_table(paths["train"])
    folds = contract.read_csv(paths["folds"])
    contract.check_folds(folds, train)
    tree_settings = []
    predictions = predict_out_of_fold(train, folds, log=tree_settings)
    contract.check_predictions(predictions, folds)
    paths["predictions"].parent.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(paths["predictions"], index=False)
    settings = pd.DataFrame(tree_settings)
    settings.to_csv(paths["predictions"].parent / "tree_settings.csv", index=False)
    print(predictions.groupby("model").size())
    print("\nTree settings chosen by inner CV in each fold:")
    print(settings.to_string(index=False))


if __name__ == "__main__":
    main()
