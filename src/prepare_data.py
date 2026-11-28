"""Data preparation (owner: Jovie).

    python -m src.prepare_data

Goal: rebuild the EDA sample from Data/ and write outputs/modelling/train.csv and test.csv
in the format of CONTRACT.md, section 4.

Read in the notebook NHTS_2022_commute_duration.ipynb (search for these titles):
- "Study sample construction": age, calendar weekday and trip-purpose rules.
- "# Split the study sample by household": the exact split (sorted HOUSEID, seed 42).
- "Variable Decisions and Preprocessing": target and predictor decisions.

Expected counts are in CONTRACT.md, section 3. If a count differs, stop and report it.
Do not change a rule only to match a number.
"""

import pandas as pd

from src import contract
from src.paths import PERSON_CSV, TRIP_CSV, output_paths

EXPECTED = {"eda_trips": 4393, "train_trips": 3516, "test_trips": 877, "modelling_train_rows": 3484}

# Only the Trip columns we need. TRPMILES and ENDTIME are left out on purpose (known only after the trip).
TRIP_SOURCE_COLUMNS = [
    "TDCASEID", "HOUSEID", "PERSONID",       # IDs: trip, household, person
    "R_AGE", "TRAVDAY", "TRIPPURP",          # used by the study filters
    "TRVLCMIN",                              # target: trip duration in minutes
    "TRPTRANS", "STRTTIME", "WHYFROM", "WHYTO", "URBRUR",  # predictors (recoded later)
    "WTTRDFIN5D",                            # trip weight
]


def read_trip() -> pd.DataFrame:
    """Read the raw Trip table, every value kept as text so codes like "01" keep their zero."""
    return pd.read_csv(TRIP_CSV, usecols=TRIP_SOURCE_COLUMNS, dtype="string", keep_default_na=False)


def apply_study_filters(trip: pd.DataFrame):
    """Apply the EDA study filters in the notebook's order.

    Returns (filtered trips, list of (step, trips remaining)).
    """
    steps = [
        ("Monday-Friday (TRAVDAY 02-06)", lambda df: df["TRAVDAY"].isin(["02", "03", "04", "05", "06"])),
        # Unreadable ages become empty and are removed, as in the notebook.
        ("Adults 18+ (R_AGE >= 18)", lambda df: pd.to_numeric(df["R_AGE"], errors="coerce") >= 18),
        ("Home-based work (TRIPPURP 01)", lambda df: df["TRIPPURP"] == "01"),
    ]
    counts = [("All Trip records", len(trip))]
    for name, keep in steps:
        trip = trip.loc[keep(trip)]
        counts.append((name, len(trip)))
    return trip, counts


RANDOM_SEED = 42


def split_by_household(sample: pd.DataFrame):
    """Split trips 80/20 by household exactly as in the notebook. Returns (train, test).

    Done on all 4,393 trips, before removing other modes or missing durations.
    """
    if (sample["HOUSEID"].str.strip() == "").any():
        raise contract.ContractError("Some trips have no HOUSEID.")
    # Sorted unique households, so the result does not depend on the row order.
    household_ids = pd.Series(sorted(sample["HOUSEID"].unique()), name="HOUSEID")
    train_households = household_ids.sample(frac=0.8, random_state=RANDOM_SEED)
    in_train = sample["HOUSEID"].isin(train_households)
    return sample.loc[in_train], sample.loc[~in_train]


def add_work_distance(trips: pd.DataFrame) -> pd.DataFrame:
    """Attach GCDWORK (home-work distance) from the Person table; the number of trips must not change."""
    person = pd.read_csv(PERSON_CSV, usecols=["HOUSEID", "PERSONID", "GCDWORK"],
                         dtype="string", keep_default_na=False)
    linked = trips.merge(person, on=["HOUSEID", "PERSONID"], how="left",
                         validate="many_to_one", indicator=True)
    if len(linked) != len(trips):
        raise contract.ContractError(f"Row count changed in the Person join: {len(trips)} -> {len(linked)}")
    unmatched = int((linked["_merge"] != "both").sum())
    if unmatched:
        raise contract.ContractError(f"{unmatched} trips have no matching Person row. Stop and report.")
    return linked.drop(columns="_merge")


# CONTRACT.md, section 4. Codebook Trip sheet: 01 Car, 02 Van, 03 SUV, 04 Pickup, 07 Motorcycle,
# 08 Bus, 10 Streetcar, 11 Subway, 12 Commuter rail, 16 Ride-sharing, 17 Paratransit,
# 18 Bicycle, 20 Walked, 21 Other.
MODE_GROUP_BY_CODE = {
    "01": "car_van_suv_pickup", "02": "car_van_suv_pickup", "03": "car_van_suv_pickup", "04": "car_van_suv_pickup",
    "08": "public_transit", "10": "public_transit", "11": "public_transit", "12": "public_transit",
    "20": "walk", "18": "bike",
    "07": "other", "16": "other", "17": "other", "21": "other",
}
HOME_CODES = {"01", "02"}          # 01 at home, 02 work from home (paid)
WORK_CODES = {"03", "04", "05"}    # 03 work away from home, 04/05 other work activities
RESIDENTIAL_BY_CODE = {"01": "urban", "02": "rural"}


def _stop_if(bad: pd.Series, message: str, trips: pd.DataFrame) -> None:
    """Stop when a value is not covered by the contract, showing a few example trips."""
    if bad.any():
        examples = trips.loc[bad, "TDCASEID"].head(5).tolist()
        raise contract.ContractError(f"{int(bad.sum())} trips: {message}. Examples: {examples}")


def recode(trips: pd.DataFrame) -> pd.DataFrame:
    """Turn raw codes into the columns of CONTRACT.md, section 4."""
    out = trips[["TDCASEID", "HOUSEID", "PERSONID"]].copy()

    # Target: minutes; -9 (not ascertained) becomes empty, 0 is kept.
    minutes = pd.to_numeric(trips["TRVLCMIN"])
    _stop_if(minutes.lt(0) & minutes.ne(-9), "TRVLCMIN has an unexpected negative code", trips)
    out["duration_min"] = minutes.mask(minutes.eq(-9))

    # Distance: -1 and -9 are kept as statuses; distance_miles is filled only when recorded.
    gcd = trips["GCDWORK"]
    gcd_number = pd.to_numeric(gcd, errors="coerce")
    status = pd.Series(pd.NA, index=trips.index, dtype="string")
    status[gcd_number >= 0] = "recorded"
    status[gcd == "-1"] = "appropriate_skip"
    status[gcd == "-9"] = "not_ascertained"
    _stop_if(status.isna(), "GCDWORK has an unexpected value", trips)
    out["distance_miles"] = gcd_number.where(status == "recorded")
    out["distance_status"] = status

    # Mode: keep the original code and add the proposal's mode group.
    out["trptrans_code"] = trips["TRPTRANS"]
    out["mode_group"] = trips["TRPTRANS"].map(MODE_GROUP_BY_CODE).astype("string")
    _stop_if(out["mode_group"].isna(), "TRPTRANS code not in the contract's mode groups", trips)
    out["in_main_scope"] = out["mode_group"] != "other"

    # Departure time: HHMM text -> minutes after midnight; -9 (not ascertained) becomes empty.
    start = trips["STRTTIME"]
    known = start != "-9"
    _stop_if(known & ~start.str.fullmatch(r"\d{4}"), "STRTTIME is not HHMM", trips)
    hour = pd.to_numeric(start.str[:2].where(known))
    minute = pd.to_numeric(start.str[2:].where(known))
    _stop_if((hour > 23) | (minute > 59), "STRTTIME has an impossible time", trips)
    out["departure_minute"] = (hour * 60 + minute).astype("Int64")

    # Direction: from home to a work place, or the reverse.
    from_home, to_work = trips["WHYFROM"].isin(HOME_CODES), trips["WHYTO"].isin(WORK_CODES)
    from_work, to_home = trips["WHYFROM"].isin(WORK_CODES), trips["WHYTO"].isin(HOME_CODES)
    direction = pd.Series(pd.NA, index=trips.index, dtype="string")
    direction[from_home & to_work] = "home_to_work"
    direction[from_work & to_home] = "work_to_home"
    _stop_if(direction.isna(), "WHYFROM/WHYTO is not a home-work pair", trips)
    out["direction"] = direction

    out["residential_context"] = trips["URBRUR"].map(RESIDENTIAL_BY_CODE).astype("string")
    _stop_if(out["residential_context"].isna(), "URBRUR is not 01 or 02", trips)

    # Weekday trip weight: for weighted summaries only, never a predictor.
    out["trip_weight"] = pd.to_numeric(trips["WTTRDFIN5D"])
    return out[contract.TRIP_COLUMNS].reset_index(drop=True)


def build_modelling_tables():
    """Return (train, test) DataFrames with the columns in contract.TRIP_COLUMNS.

    1. Read the Trip columns as text.
    2. Apply the EDA filters and check the 4,393 trips.
    3. Split households exactly as in the notebook, before any mode or target filter.
    4. Join GCDWORK from Person on HOUSEID + PERSONID (many-to-one, row count kept).
    5. Recode columns as listed in CONTRACT.md, section 4.
    """
    sample, counts = apply_study_filters(read_trip())
    for step, n in counts:
        print(f"{step:34s} {n:>7,}")
    _check_count("EDA sample trips", len(sample), EXPECTED["eda_trips"])

    train_raw, test_raw = split_by_household(sample)
    _check_count("Train trips", len(train_raw), EXPECTED["train_trips"])
    _check_count("Test trips", len(test_raw), EXPECTED["test_trips"])

    train = recode(add_work_distance(train_raw))
    test = recode(add_work_distance(test_raw))
    _check_count("Modelling Train rows", len(contract.modelling_rows(train)), EXPECTED["modelling_train_rows"])
    print("\nFirst 5 Train rows:")
    print(train.head(5).to_string())
    return train, test


def _check_count(label: str, actual: int, expected: int) -> None:
    """Print a count next to its expected value; stop if they differ (never adjust a rule to match)."""
    print(f"{label:34s} {actual:>7,}  (expected {expected:,})")
    if actual != expected:
        raise contract.ContractError(f"{label}: got {actual}, expected {expected}. Stop and report.")


def main() -> None:
    train, test = build_modelling_tables()
    contract.check_trip_table(train, "train")
    contract.check_trip_table(test, "test")
    contract.check_households_separate(train, test)
    fingerprint = contract.train_household_fingerprint(train["HOUSEID"])
    if fingerprint != contract.EXPECTED_TRAIN_HOUSEHOLD_SHA256:
        raise contract.ContractError("Train households differ from the EDA split. Stop and report.")
    paths = output_paths()
    paths["train"].parent.mkdir(parents=True, exist_ok=True)
    train.to_csv(paths["train"], index=False)
    test.to_csv(paths["test"], index=False)
    print("Train trips:", len(train), "| Test trips:", len(test),
          "| modelling Train rows:", len(contract.modelling_rows(train)))


if __name__ == "__main__":
    main()
