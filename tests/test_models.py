"""Check the models using synthetic Train rows and household fold assignments."""

import logging
from statistics import median

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import GammaRegressor, QuantileRegressor
from sklearn.pipeline import Pipeline

from src import contract, models
from src.make_fixture import build_fixture


@pytest.fixture()
def example_train_and_folds():
    # In folds 2-5 the conditional median is 2 * distance_miles - 2.
    # The high outcomes in fold 4 shift the mean but leave these medians unchanged.
    rows = [(1, 0, 0), (1, 3, 95)]
    for fold in range(2, 6):
        for distance in (2, 3, 4):
            duration = 2 * distance - 2
            rows.append((fold, distance, duration + 30 if fold == 4 else duration))
    data = pd.DataFrame(rows, columns=["fold", "distance_miles", contract.TARGET]).assign(
        TDCASEID=[f"{i:03d}" for i in range(len(rows))],
        HOUSEID=[f"H{fold}" for fold, _, _ in rows],
        distance_status="recorded",
        mode_group="car_van_suv_pickup",
        departure_minute=480,
        direction="home_to_work",
        residential_context="urban",
    )
    return data.drop(columns="fold"), data[contract.FOLD_COLUMNS]


def test_baseline_uses_median_of_other_folds(example_train_and_folds):
    train, folds = example_train_and_folds
    predictions = models.predict_out_of_fold(train, folds)
    baseline = predictions.loc[predictions["model"].eq("baseline_median")]
    duration_by_trip = train.set_index("TDCASEID")[contract.TARGET]
    for fold in range(1, contract.N_FOLDS + 1):
        fit_trip_ids = folds.loc[folds["fold"].ne(fold), "TDCASEID"]
        expected = median(duration_by_trip.loc[fit_trip_ids])
        predicted = baseline.loc[baseline["fold"].eq(fold), "prediction_min"]
        assert not predicted.empty
        assert predicted.eq(expected).all()


def test_regression_learns_conditional_median_and_clips_negative_prediction(example_train_and_folds):
    train, folds = example_train_and_folds
    predictions = models.predict_out_of_fold(train, folds)
    regression = predictions.loc[predictions["model"].eq("median_regression")].set_index("TDCASEID")
    # The raw fitted line gives -2 at zero miles and 4 at three miles.
    assert regression.loc["000", "prediction_min"] == pytest.approx(0)
    assert regression.loc["001", "prediction_min"] == pytest.approx(4)


def test_tree_learns_different_medians_for_two_distance_groups():
    predictors = pd.DataFrame({
        "distance_miles": [1] * 30 + [8] * 30,
        "distance_status": "recorded",
        "mode_group": "car_van_suv_pickup",
        "departure_minute": 480,
        "direction": "home_to_work",
        "residential_context": "urban",
    })
    durations = [10] * 25 + [30] * 5 + [40] * 25 + [100] * 5

    tree = models._tree_median().fit(predictors, durations)

    assert tree.named_steps["regression"].early_stopping is False
    assert tree.predict(predictors.iloc[[0, 30]]) == pytest.approx([10, 40], abs=0.01)


def test_gamma_predicts_mean_of_positive_training_outcomes(example_train_and_folds, caplog):
    train, folds = example_train_and_folds
    train["distance_miles"] = 3
    train[contract.TARGET] = 0
    train.loc[[2, 3, 4], contract.TARGET] = [10, 20, 90]

    with caplog.at_level(logging.INFO, logger=models.__name__):
        predictions = models.predict_out_of_fold(train, folds)

    gamma = predictions.loc[predictions["model"].eq("gamma_regression")]
    # Both zero-minute trips in fold 1 receive a prediction from the other folds.
    assert gamma.loc[gamma["fold"].eq(1), "prediction_min"].tolist() == pytest.approx([40, 40])
    exclusion_logs = [message for message in caplog.messages if "zero-minute training trips" in message]
    assert len(exclusion_logs) == contract.N_FOLDS
    assert "gamma_regression fold 1: excluded 9 zero-minute training trips" in exclusion_logs


def test_gamma_uses_zero_fallback_when_training_outcomes_are_all_zero(example_train_and_folds, caplog):
    train, folds = example_train_and_folds
    fit_ids = folds.loc[folds["fold"].ne(1), "TDCASEID"]
    train.loc[train["TDCASEID"].isin(fit_ids), contract.TARGET] = 0

    predictions = models.predict_out_of_fold(train, folds)

    contract.check_predictions(predictions, folds)
    gamma = predictions.loc[predictions["model"].eq("gamma_regression")]
    assert gamma.loc[gamma["fold"].eq(1), "prediction_min"].eq(0).all()
    assert gamma.loc[gamma["fold"].ne(1), "prediction_min"].gt(0).all()
    assert "gamma_regression fold 1: no positive training durations; using 0 minutes" in caplog.messages


def test_held_out_targets_cannot_change_predictions(example_train_and_folds):
    train, folds = example_train_and_folds
    original = models.predict_out_of_fold(train, folds)
    held_out_ids = folds.loc[folds["fold"].eq(1), "TDCASEID"]
    changed_train = train.copy()
    changed_train.loc[train["TDCASEID"].isin(held_out_ids), contract.TARGET] += 1000
    changed = models.predict_out_of_fold(changed_train, folds)
    assert_frame_equal(original.loc[original["fold"].eq(1)], changed.loc[changed["fold"].eq(1)])


def test_preprocessing_fits_only_on_training_rows(example_train_and_folds, monkeypatch):
    train, folds = example_train_and_folds
    train.loc[0, "mode_group"] = "public_transit"  # Seen only in the first held-out fold.
    train.loc[1, ["distance_miles", "distance_status"]] = [np.nan, "not_ascertained"]
    train.loc[2, ["distance_miles", "distance_status"]] = [np.nan, "appropriate_skip"]

    fitted = {QuantileRegressor: [], HistGradientBoostingRegressor: [], GammaRegressor: []}
    original_fit = Pipeline.fit

    def record_fit(pipeline, features, target):
        original_fit(pipeline, features, target)
        estimator = type(pipeline.named_steps["regression"])
        fitted[estimator].append((features, target, pipeline))
        return pipeline

    monkeypatch.setattr(Pipeline, "fit", record_fit)
    with pytest.warns(UserWarning, match="unknown categories"):
        predictions = models.predict_out_of_fold(train, folds)
    contract.check_predictions(predictions, folds)

    for estimator, fold_fits in fitted.items():
        assert len(fold_fits) == contract.N_FOLDS
        for fold, (features, target, pipeline) in enumerate(fold_fits, start=1):
            fit_trip_ids = folds.loc[folds["fold"].ne(fold), "TDCASEID"]
            expected = train.loc[train["TDCASEID"].isin(fit_trip_ids)]
            if estimator is GammaRegressor:
                expected = expected.loc[expected[contract.TARGET].gt(0)]
                assert pipeline.named_steps["scale"].n_samples_seen_ == len(expected)
            assert_frame_equal(features, expected[contract.PREDICTORS])
            pd.testing.assert_series_equal(target, expected[contract.TARGET])
            preprocess = pipeline.named_steps["preprocess"]
            if estimator in (QuantileRegressor, GammaRegressor):
                imputer = preprocess.named_transformers_["distance"]
                assert imputer.statistics_[0] == expected["distance_miles"].median()
            encoder = preprocess.named_transformers_["categories"]
            for column, categories in zip(encoder.feature_names_in_, encoder.categories_):
                assert set(categories) == set(expected[column])


def test_models_predict_when_training_folds_have_no_recorded_distance(example_train_and_folds):
    train, folds = example_train_and_folds
    fit_trip_ids = folds.loc[folds["fold"].ne(1), "TDCASEID"]
    train.loc[train["TDCASEID"].isin(fit_trip_ids), ["distance_miles", "distance_status"]] = [
        np.nan, "not_ascertained",
    ]
    with pytest.warns(UserWarning, match="unknown categories"):
        predictions = models.predict_out_of_fold(train, folds)
    contract.check_predictions(predictions, folds)
    assert np.isfinite(predictions["prediction_min"]).all()


def test_departure_cycle_wraps_at_midnight():
    minutes = pd.DataFrame({"departure_minute": [1439, 0, 1, 720]})
    before, midnight, after, noon = models._departure_cycle(minutes)
    np.testing.assert_allclose(midnight, [0, 1], atol=1e-12)
    np.testing.assert_allclose(noon, [0, -1], atol=1e-12)
    assert np.linalg.norm(before - midnight) == pytest.approx(np.linalg.norm(after - midnight))
    assert np.linalg.norm(before - after) < 0.01


@pytest.mark.parametrize("problem", ["household_id", "household_split", "missing_fold"])
def test_invalid_fold_assignments_are_rejected(example_train_and_folds, problem):
    train, folds = example_train_and_folds
    folds = folds.copy()
    if problem == "household_id":
        folds.loc[folds["fold"].eq(1), "HOUSEID"] = "wrong"
    elif problem == "household_split":
        folds.loc[0, "fold"] = 2
    else:
        folds.loc[folds["fold"].eq(5), "fold"] = 4
    with pytest.raises(contract.ContractError):
        models.predict_out_of_fold(train, folds)


def test_fixture_command_predicts_every_trip_for_all_models(tmp_path, monkeypatch):
    paths = {name: tmp_path / f"{name}.csv" for name in ("train", "test", "folds", "predictions")}
    build_fixture(paths)
    paths.pop("test")
    monkeypatch.setattr(models, "output_paths", lambda fixture: paths)

    models.main(fixture=True)

    folds = contract.read_csv(paths["folds"])
    predictions = contract.read_csv(paths["predictions"])
    contract.check_predictions(predictions, folds)
    assert predictions["model"].value_counts().to_dict() == {
        "baseline_median": len(folds), "median_regression": len(folds), "tree_median": len(folds),
        "gamma_regression": len(folds),
    }
    assert np.isfinite(predictions["prediction_min"]).all()
    assert predictions["prediction_min"].ge(0).all()
