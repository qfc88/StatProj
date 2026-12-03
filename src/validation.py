"""Household-grouped folds (owner: Galvin).

    python -m src.validation             # real Train table

Goal: assign every modelling Train row to one of 5 folds by HOUSEID and write
outputs/validation/folds.csv (CONTRACT.md, section 5). Use the Train table only.
"""

import pandas as pd
from sklearn.model_selection import StratifiedGroupKFold

from src import contract
from src.paths import output_paths

RANDOM_SEED = 42


def assign_household_folds(modelling_train: pd.DataFrame, n_folds: int = contract.N_FOLDS) -> pd.DataFrame:
    """Return a DataFrame with columns TDCASEID, HOUSEID, fold (1..n_folds).

    Households are never split across folds (groups = HOUSEID). Within that rule the folds
    are balanced on mode_group, so the small groups (bike 23, transit 65, walk 84 Train
    trips) appear in every fold instead of piling up in one.
    """
    trips = modelling_train.sort_values("TDCASEID").reset_index(drop=True)
    folds = trips[["TDCASEID", "HOUSEID"]].copy()
    folds["fold"] = 0
    splitter = StratifiedGroupKFold(n_splits=n_folds, shuffle=True, random_state=RANDOM_SEED)
    split = splitter.split(trips, y=trips["mode_group"], groups=trips["HOUSEID"])
    for number, (_, held_out) in enumerate(split, start=1):
        folds.loc[held_out, "fold"] = number
    return folds


def main() -> None:
    paths = output_paths()
    train = contract.load_modelling_table(paths["train"])
    folds = assign_household_folds(train)
    contract.check_folds(folds, train)
    paths["folds"].parent.mkdir(parents=True, exist_ok=True)
    folds.to_csv(paths["folds"], index=False)
    print(folds.groupby("fold").agg(trips=("TDCASEID", "size"), households=("HOUSEID", "nunique")))


if __name__ == "__main__":
    main()
