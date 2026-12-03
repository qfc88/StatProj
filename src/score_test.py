"""Score the chosen models on the Test table, once (owner: Galvin; taken over by the repo owner).

    python -m src.score_test

Runs only after docs/MODEL_CHOICE.md is committed. It refits the main model and the
benchmark on all modelling Train rows, predicts the Test trips and scores them with the
metrics fixed in CONTRACT.md, section 7. Nothing here chooses a model or a setting from Test.

Outputs (outputs/evaluation/): test_metrics.csv, test_mae_differences.csv,
test_predictions.csv, test_tree_settings.csv. If test_metrics.csv already exists the script
stops, so Test is not scored again by accident.
"""

from pathlib import Path

import numpy as np
import pandas as pd

from src import contract
from src.evaluate import bootstrap_mae_differences, score_predictions_by_group
from src.models import _fit, build_models
from src.paths import output_paths

# Fixed in docs/MODEL_CHOICE.md before Test was read.
TEST_MODELS = ["median_regression", "tree_median"]
TEST_COMPARISONS = [
    ("median_regression", "baseline_median"),
    ("tree_median", "baseline_median"),
    ("tree_median", "median_regression"),
]
MODEL_CHOICE = Path(__file__).resolve().parents[1] / "docs" / "MODEL_CHOICE.md"


def predict_test(modelling_train: pd.DataFrame, modelling_test: pd.DataFrame) -> tuple:
    """Fit on all Train rows, predict every Test row. Returns (predictions, tree settings)."""
    y_train = modelling_train[contract.TARGET]
    ids = modelling_test[["TDCASEID"]]
    results = [ids.assign(model="baseline_median", prediction_min=float(y_train.median()))]
    settings = {}
    models = build_models()
    for name in TEST_MODELS:
        fitted, chosen = _fit(name, models[name], modelling_train, y_train)
        if chosen is not None:
            settings = {"model": name, **chosen}
        predicted = np.clip(fitted.predict(modelling_test[contract.PREDICTORS]), 0, None)
        results.append(ids.assign(model=name, prediction_min=predicted))
    return pd.concat(results, ignore_index=True), settings


def main() -> None:
    paths = output_paths()
    out_dir = paths["metrics"].parent
    if not MODEL_CHOICE.exists():
        raise SystemExit("docs/MODEL_CHOICE.md is missing: write down the chosen model first.")
    if (out_dir / "test_metrics.csv").exists():
        raise SystemExit(f"Test was already scored: {out_dir / 'test_metrics.csv'}. Not scoring again.")

    train = contract.load_modelling_table(paths["train"])
    test = contract.load_modelling_table(paths["test"])
    contract.check_households_separate(train, test)

    predictions, tree_settings = predict_test(train, test)
    metrics = score_predictions_by_group(predictions, test)
    differences = bootstrap_mae_differences(predictions, test, TEST_COMPARISONS)

    out_dir.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(out_dir / "test_predictions.csv", index=False)
    pd.DataFrame([tree_settings]).to_csv(out_dir / "test_tree_settings.csv", index=False)
    differences.to_csv(out_dir / "test_mae_differences.csv", index=False)
    metrics.to_csv(out_dir / "test_metrics.csv", index=False)

    print(f"Fit rows (Train): {len(train)} trips, {train['HOUSEID'].nunique()} households")
    print(f"Scored rows (Test): {len(test)} trips, {test['HOUSEID'].nunique()} households")
    print(f"Tree settings chosen by household CV on all Train rows: {tree_settings}\n")
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(metrics.round(2).to_string(index=False))
        print("\nPaired household bootstrap on Test, MAE difference in minutes (negative = first model better):")
        print(differences.round(2).to_string(index=False))


if __name__ == "__main__":
    main()
