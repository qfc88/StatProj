# Model choice — written down before the Test table is used

Date: 2026-12-03. Branch: `feature/modelling-folds`.
Status: **locked**. This file is committed before any code reads `test.csv` for scoring
(`AGENTS.md`, rule 3; `CONTRACT.md`, section 7). Nothing below may change after the Test
results are seen.

## 1. What is scored on Test

| Model | Role | Estimates |
|---|---|---|
| `median_regression` | **main model** (interpretable) | conditional median |
| `tree_median` | **benchmark** (flexible) | conditional median |
| `baseline_median` | reference only: the Train median, no predictors | median |

- Both models are reported on Test. The Test results are **not** used to pick one over the
  other: the main model stays `median_regression` whatever the Test numbers show.
- `gamma_regression` is a sensitivity check only (it estimates the conditional mean, not the
  median). It is not scored on Test.
- The decision rests on the out-of-fold results on Train (5 household folds, 3,484 trips):
  MAE baseline 13.97, median_regression 9.59, tree_median 9.11, gamma_regression 10.07 minutes.
  The tree is better than the median regression by 0.48 minutes (95% paired household bootstrap
  interval −0.67 to −0.29). This difference is smaller than the ±2.5-minute rounding of the
  reported durations, so the interpretable model stays the main model.

## 2. Rows

- **Fit:** all modelling Train rows: Train, four proposal mode groups (`in_main_scope`), observed
  duration → 3,484 trips.
- **Score:** Test rows with the same filter (four mode groups, observed duration). The number of
  Test trips and households is printed by the scoring script and reported next to every result.

## 3. Inputs (`CommuteFeatures` in `src/models.py`)

The six contract predictors: `distance_miles`, `distance_status`, `mode_group`,
`departure_minute`, `direction`, `residential_context`. No other column is used; `trip_weight`
is not a predictor.

| Input | Rule |
|---|---|
| Distance | `log(1 + miles)`; missing distance filled with the median recorded distance of the fit rows. No cap (a p99 cap changed out-of-fold MAE only from 9.59 to 9.57). |
| Departure time | `sin` and `cos` of the clock angle, at 1× and 2× the daily cycle |
| Categories | one-hot; reference levels: car, distance recorded, home to work, urban |
| Interactions | log distance × mode (three non-car modes), **linear model only** |

## 4. Model settings

- `median_regression`: `QuantileRegressor(quantile=0.5, alpha=0.0, solver="highs")`.
- `tree_median`: `HistGradientBoostingRegressor(loss="quantile", quantile=0.5,
  learning_rate=0.05, max_iter=300, random_state=42)`. `min_samples_leaf` and
  `max_leaf_nodes` chosen from `TREE_GRID` = {5, 10, 20, 40} × {7, 15, 31} by a 4-fold
  cross-validation grouped by household (`GroupKFold`) on **all** Train rows, scored by MAE.
  The chosen pair is reported.
- Predictions below 0 are set to 0.

## 5. Metrics (`CONTRACT.md`, section 7, unchanged)

- **Primary:** MAE, unweighted, over all scored Test trips.
- Also: median and 90th-percentile absolute error; every metric also weighted by `trip_weight`;
  results by `mode_group` and `residential_context` with the number of trips. Groups with fewer
  than 100 trips are descriptive only.
- Uncertainty: paired household bootstrap of MAE differences (main vs baseline, tree vs baseline,
  tree vs main), the same code as for the out-of-fold results (`src/evaluate.py`).

## 6. Scoring rule

Test is scored **once**, by one script, after this file is committed. If the script has a bug, it
may be fixed and run again only for the bug fix, and the fix is described in the report. Results
are reported as they come out, also when a model does not beat the baseline.
