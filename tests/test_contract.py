"""The real modelling tables must pass every contract check, and the checks must catch broken files.

The tables are rebuilt from Data/ once per test session (src.prepare_data) and written to a
temporary folder, so these tests never touch outputs/ and never read Test durations.
"""

import pandas as pd
import pytest

from src import contract
from src.prepare_data import build_modelling_tables
from src.validation import assign_household_folds


@pytest.fixture(scope="session")
def real_paths(tmp_path_factory):
    root = tmp_path_factory.mktemp("real")
    paths = {"train": root / "train.csv", "test": root / "test.csv", "folds": root / "folds.csv"}
    train, test = build_modelling_tables()
    train.to_csv(paths["train"], index=False)
    test.to_csv(paths["test"], index=False)
    assign_household_folds(contract.load_modelling_table(paths["train"])).to_csv(paths["folds"], index=False)
    return paths


def _check_predictions_for(folds: pd.DataFrame) -> pd.DataFrame:
    """A minimal predictions table in the contract format (one constant), used only to test the check."""
    return folds[["TDCASEID", "fold"]].assign(model="constant_check", prediction_min=0.0)


def test_real_tables_pass_all_checks(real_paths):
    train_all = contract.read_csv(real_paths["train"])
    test_all = contract.read_csv(real_paths["test"])
    contract.check_trip_table(train_all, "train")
    contract.check_trip_table(test_all, "test")
    contract.check_households_separate(train_all, test_all)
    assert contract.train_household_fingerprint(train_all["HOUSEID"]) == contract.EXPECTED_TRAIN_HOUSEHOLD_SHA256
    train = contract.load_modelling_table(real_paths["train"])
    folds = contract.read_csv(real_paths["folds"])
    contract.check_folds(folds, train)
    contract.check_predictions(_check_predictions_for(folds), folds)


def test_leading_zeros_are_kept(real_paths):
    train = contract.read_csv(real_paths["train"])
    assert train["PERSONID"].str.len().eq(2).all()
    assert train["trptrans_code"].str.len().eq(2).all()


def test_household_split_across_folds_is_rejected(real_paths):
    train = contract.load_modelling_table(real_paths["train"])
    folds = contract.read_csv(real_paths["folds"])
    household = folds.groupby("HOUSEID").filter(lambda g: len(g) > 1)["HOUSEID"].iloc[0]
    first_trip = folds.index[folds["HOUSEID"] == household][0]
    folds.loc[first_trip, "fold"] = folds.loc[first_trip, "fold"] % contract.N_FOLDS + 1
    with pytest.raises(contract.ContractError):
        contract.check_folds(folds, train)


def test_distance_with_skip_status_is_rejected(real_paths):
    train = contract.read_csv(real_paths["train"])
    skipped = train.index[train["distance_status"] != "recorded"][0]
    train.loc[skipped, "distance_miles"] = 3.0
    with pytest.raises(contract.ContractError):
        contract.check_trip_table(train)


def test_missing_start_time_allowed_only_without_duration(real_paths):
    train = contract.read_csv(real_paths["train"])
    first = train.index[train["duration_min"].notna()][0]
    train.loc[first, "departure_minute"] = None          # STRTTIME = -9, duration still observed
    with pytest.raises(contract.ContractError):
        contract.check_trip_table(train)
    train.loc[first, "duration_min"] = None              # TRVLCMIN = -9 as well: allowed
    contract.check_trip_table(train)


def test_fingerprint_ignores_order_and_duplicates():
    assert contract.train_household_fingerprint(["B", "A", "A"]) == \
        contract.train_household_fingerprint(["A", "B"])


def test_missing_prediction_is_rejected(real_paths):
    folds = contract.read_csv(real_paths["folds"])
    predictions = _check_predictions_for(folds).iloc[1:]
    with pytest.raises(contract.ContractError):
        contract.check_predictions(predictions, folds)
