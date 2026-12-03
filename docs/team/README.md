# Team

| Name | Part | Owns | Reviews the pull requests of | Guide |
|---|---|---|---|---|
| Jovie | Data preparation | `src/prepare_data.py` | Galvin | `jovie.md` |
| Anthony | Models | `src/models.py` | Jovie | `anthony.md` |
| Galvin | Validation, scoring, final Test check, integration | `src/validation.py`, `src/evaluate.py` | Anthony | `galvin.md` |
| EDA author (team lead) | Completed EDA notebook; reviews contract changes | `NHTS_2022_commute_duration.ipynb`, `CONTRACT.md` | all | — |

Names are the nicknames used in the team. Tell your AI assistant your nickname at the
start of a session.

## How the parts connect

```text
Jovie    Data/  ──►  outputs/modelling/train.csv, test.csv
Galvin   train.csv ──► outputs/validation/folds.csv
Anthony  train.csv + folds.csv ──► outputs/predictions/predictions.csv
Galvin   predictions.csv ──► outputs/evaluation/metrics.csv  (then Test, once, at the end)
```

Every script runs on the real data, in the order of the README run table.

## Milestones

| Milestone | Done when |
|---|---|
| M1 Code runs | All four scripts run on the real data and `python -m pytest` passes |
| M2 Real tables | Jovie's tables pass the checks and reproduce the counts and fingerprint in `CONTRACT.md` |
| M3 First comparison | Baseline vs median regression scored on the real folds, in minutes |
| M4 Model chosen | All methods scored; the team writes down the chosen model **before** Test |
| M5 Final answer | Test scored once; table, figure and one failure case ready for the report |
