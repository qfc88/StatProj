"""Hand-worked checks of the scoring rules in CONTRACT.md, section 7."""

import pandas as pd
import pytest

from src.evaluate import bootstrap_mae_differences, score_predictions_by_group, weighted_error_quantile


def _tables(actual, predicted, weights=None, modes=None):
    n = len(actual)
    ids = [f"T{i}" for i in range(n)]
    train = pd.DataFrame({
        "TDCASEID": ids,
        "duration_min": actual,
        "trip_weight": weights or [1.0] * n,
        "mode_group": modes or ["car_van_suv_pickup"] * n,
        "residential_context": ["urban"] * n,
    })
    predictions = pd.DataFrame({"TDCASEID": ids, "fold": 1, "model": "m", "prediction_min": predicted})
    return predictions, train


def test_mae_matches_the_hand_example():
    # |10-15| + |20-20| + |30-25| = 10 minutes over 3 trips
    predictions, train = _tables([10, 20, 30], [15, 20, 25])
    overall = score_predictions_by_group(predictions, train).query("grouping == 'all'").iloc[0]
    assert overall["mae"] == pytest.approx(10 / 3)
    assert overall["median_ae"] == 5
    assert overall["n_trips"] == 3


def test_bias_keeps_the_sign_but_mae_does_not():
    # prediction - actual = +20, 0, -20: they cancel in the bias, not in the MAE
    predictions, train = _tables([10, 20, 60], [30, 20, 40], weights=[1.0, 1.0, 2.0])
    overall = score_predictions_by_group(predictions, train).query("grouping == 'all'").iloc[0]
    assert overall["bias"] == pytest.approx(0)
    assert overall["mae"] == pytest.approx(40 / 3)
    assert overall["bias_weighted"] == pytest.approx((20 + 0 - 40) / 4)   # the heavy trip was under-predicted


def test_weighted_quantile_follows_the_cumulative_weight_rule():
    assert weighted_error_quantile([1, 2, 3, 4], [1, 1, 1, 1], 0.5) == 2      # cumulative 2 of 4 reaches 50%
    assert weighted_error_quantile([1, 2, 3, 4], [1, 1, 1, 7], 0.5) == 4      # one heavy trip dominates
    assert weighted_error_quantile([5, 1, 3], [1, 1, 1], 0.9) == 5            # order of input does not matter


def test_weighted_mae_uses_trip_weights():
    # errors 5, 0, 5 with weights 1, 1, 2 -> (5 + 0 + 10) / 4
    predictions, train = _tables([10, 20, 30], [15, 20, 25], weights=[1.0, 1.0, 2.0])
    overall = score_predictions_by_group(predictions, train).query("grouping == 'all'").iloc[0]
    assert overall["mae_weighted"] == pytest.approx(15 / 4)


def test_subgroups_show_their_trip_counts():
    predictions, train = _tables([10, 20, 30], [15, 20, 25], modes=["walk", "walk", "bike"])
    by_mode = score_predictions_by_group(predictions, train).query("grouping == 'mode_group'").set_index("group")
    assert by_mode.loc["walk", "n_trips"] == 2 and by_mode.loc["walk", "mae"] == pytest.approx(2.5)
    assert by_mode.loc["bike", "n_trips"] == 1 and by_mode.loc["bike", "mae"] == pytest.approx(5)


def test_bootstrap_difference_is_exact_when_the_gap_is_constant():
    # Model "a" is 2 minutes worse than "b" on every trip, so every resample gives exactly +2.
    ids = ["T1", "T2", "T3", "T4"]
    train = pd.DataFrame({"TDCASEID": ids, "HOUSEID": ["H1", "H1", "H2", "H3"], "duration_min": [10, 20, 30, 40]})
    a = pd.DataFrame({"TDCASEID": ids, "fold": 1, "model": "a", "prediction_min": [13, 23, 33, 43]})
    b = pd.DataFrame({"TDCASEID": ids, "fold": 1, "model": "b", "prediction_min": [11, 21, 31, 41]})
    result = bootstrap_mae_differences(pd.concat([a, b]), train, [("a", "b")], n_resamples=200).iloc[0]
    assert result["mae_difference"] == pytest.approx(2)
    assert result["ci_low_95"] == pytest.approx(2) and result["ci_high_95"] == pytest.approx(2)
    assert result["n_households"] == 3
