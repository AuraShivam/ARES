# Predictive model evaluation

ARES exposes explicit out-of-time evaluation for the shipment-delay and material-demand models. A run saves its model version, date split, sample counts, data fingerprint, parameters, metrics, duration, and requesting account. Evaluation reads operational data and writes only the evaluation-run record; it does not revise shipments, inventory, predictions, or response workflows.

## Run an evaluation

Apply the database migrations first, then run either model from `backend/`:

```sh
python manage.py migrate
python manage.py evaluate_predictive_models --model all
python manage.py evaluate_predictive_models --model shipment_delay --as-of-date 2026-10-31
```

`--as-of-date` must be a date no later than today. It makes historical evaluations repeatable and excludes records whose labels or movements were not yet known on that date. Each command invocation creates a new persisted run, including when the result is `insufficient_data` or `failed`.

Authenticated API clients can create and inspect the same runs:

```http
POST /api/models/evaluations/
Content-Type: application/json

{"model": "shipment_delay"}
```

The model is `shipment_delay` or `material_demand`; `as_of_date` is optional and uses `YYYY-MM-DD`. The POST endpoint is limited to two runs per user per hour. `GET /api/models/evaluations/` returns the latest 50 records and accepts optional `?model=shipment_delay` and `?status=completed` filters. `GET /api/models/evaluations/<uuid>/` returns one record. All routes require authentication. Evaluation metrics are visible to authenticated ARES users because the operational records and reports are shared across the application.

Statuses are `completed`, `insufficient_data`, or `failed` after processing. An insufficient-data run includes the sample counts and threshold that prevented a benchmark. A failed run contains a safe error message; details remain in the backend log. An empty result is not treated as evidence of model quality.

## Shipment-delay backtest

- The target is whether a verified shipment's actual delivery date was later than its original promised ETA.
- Only approver-verified, delivered shipments with consistent order, ETA, and actual dates known by the selected as-of date are eligible. The verification timestamp is used to decide whether a label was available at a historical cutoff.
- Records are split chronologically at a purchase-order date boundary near 80% of distinct order dates. A training outcome is included only if both its actual delivery and its verification happened before the holdout cutoff. Supplier-history features use only outcomes delivered and verified before each order date.
- Training needs at least 40 records and 10 examples of each outcome. The holdout needs at least five late and five on-time outcomes. Otherwise no classifier-quality metrics are published.
- The current logistic-regression classifier is compared with training-set late prevalence and a point-in-time supplier late-rate baseline. Reports include confusion counts, accuracy, balanced accuracy, precision, recall, F1, ROC AUC when both classes are present, Brier score, log loss, five reliability bins, expected calibration error, and Brier improvement over each baseline.
- The conditional late-duration regressor is compared with the training-set median delay. Its tree-derived 20th–80th percentile range is reported with observed holdout coverage; these ranges are not calibrated intervals.

The probability diagnostics describe the selected holdout only. ARES does not fit a probability-calibration transform, and successful evaluation does not independently validate generalization to a new supplier mix, carrier, market, or time period.

## Material-demand backtest

- The evaluator runs three chronological rolling origins at 150, 120, and 90 days before `as_of_date`. At each origin, it trains on up to 180 calendar days and scores the following 7, 30, and 90 calendar days. Each horizon ends no later than `as_of_date`.
- A material scope needs at least 60 calendar days of training history and 10 distinct issue dates. The network evaluation requires at least three eligible materials and at least two eligible origins to be marked complete. Network and material/warehouse scope results are reported separately; a scope without sufficient data remains `insufficient_data`.
- The retained random-forest model is compared with two simple baselines: weekly seasonal naive (repeat the final seven daily quantities) and a 28-day moving average (repeat the trailing mean).
- Each horizon reports cumulative actual and forecast units, MAE, RMSE, WAPE, mean bias, sample counts and MAE improvement against both baselines. Samples are material-origin pairs, so the same material can contribute at multiple origins. If total actual consumption is zero, WAPE is `null` because its denominator is zero.
- Warehouse scopes use movements linked to that warehouse's inventory records. A movement without a warehouse contributes to the network scope only.

Days without a dated issue are treated as zero demand. Backfilled movements recorded after an origin are excluded from that origin's training data even when their business date is earlier; the data fingerprint includes record timestamps. Incomplete or unrepresentative movement history can make the model and baselines look better or worse than real consumption. These metrics are historical measurements, not a guarantee of future accuracy or a calibrated confidence score. Evaluation does not automatically select a new live model.

## Reproducibility and interpretation

The `data_fingerprint` is a SHA-256 hash of the sorted data values used for that model's evaluation; the raw rows are not copied into the run. Model random seeds and split rules are fixed. Re-running the same model version against the same fingerprint and software dependencies should reproduce the same metrics. If model behavior or evaluation rules change, update the corresponding model/evaluation version before comparing new runs.

Use a run's `parameters`, `metrics.readiness`, holdout dates, and fingerprint when reviewing results. Compare model metrics with the included baseline before considering deployment changes. The evaluation endpoint is not a training-label editor, does not change live prediction behavior, and does not automate purchasing or response actions. The dashboard's **AI control center → Model evaluation** tab can start either evaluation, view recent persisted runs, and inspect model-versus-baseline metrics. Runs remain subject to the two-per-user-per-hour API throttle and the same data-coverage requirements.
