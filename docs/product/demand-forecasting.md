# Demand forecasting and inventory planning

ARES exposes an advisory demand forecast at `GET /api/inventory/forecast/` and in the dashboard's **Demand planning** page. It supports both network-wide and explicit warehouse/material scopes, returning 7-, 30-, and 90-day demand totals when dated issue history meets the minimum coverage requirements.

## Data requirements

The forecast uses `InventoryMovement` rows of type `issue` and their `occurred_at` business date. An issue is stored as a negative `quantity_delta`; ARES forecasts its absolute consumed quantity. A current inventory balance is not a demand observation.

Use the CSV import screen to load historical movement records. Import a `Dated inventory movements` template with a stable `source_key`, existing `material_sku` and `warehouse_code`, `movement_type`, signed `quantity_delta`, and `occurred_at` in `YYYY-MM-DD` format. Historical movement imports do not change current on-hand balances. Receipts are retained as history but are not counted as consumption. Link a receipt to its `purchase_order_number` when possible; after three linked orders, ARES uses the average of up to the six most recent actual receipt lead times for that material's preferred supplier. Otherwise it uses the supplier profile lead time, or a 14-day planning default if no preferred supplier is configured. Open approved, in-transit, and delayed purchase orders contribute to projected supply when they have an expected date.

ARES requires at least 60 calendar days of issue history and 10 distinct issue dates for a material before showing an ML forecast. If there is not enough history, forecasts, stockout dates, safety stock, and reorder quantities are `null`, with a specific explanation in the API and dashboard. The seeded demo does not invent historical movement observations.

## Model and outputs

The current scikit-learn random-forest regressor is fit separately for the selected scope and material. For a warehouse forecast, only issues recorded against that warehouse's inventory balance are included. It uses daily issue quantities, recent lags, rolling demand averages, variability, and day of week. It generates the next 90 days recursively and reports totals for each supported horizon. Training uses up to the most recent 180 calendar days of movement history.

For each material the response includes on-hand quantity, reorder point, supplier lead time, forecasted demand, projected stockout date, suggested reorder amount, safety stock estimate, a possible-idle-stock signal, history coverage, and a human-readable recommendation. The optional daily projection applies the arithmetic `opening stock + confirmed expected receipts - forecast consumption = closing stock`, while displaying reorder and safety-stock thresholds. Network projections use dated open purchase-order lines. A warehouse projection counts incoming stock only when an active shipment line allocates a purchase-order line to a shipment with that explicit destination warehouse; unallocated or undated PO lines are surfaced as data warnings and are excluded from local receipts. A linked open disruption affecting the preferred supplier adds an explicit review note; ARES does not create purchase orders or execute procurement actions.

Safety stock uses `1.65 × daily-demand standard deviation × √lead time` (an approximate 95% service buffer under a normal-demand assumption). Suggested order quantity covers forecast lead-time demand plus that buffer, less current on-hand stock and dated open inbound orders. The report identifies whether lead time came from linked receipt history, the supplier profile, or the 14-day planning default.

`model_confidence` describes data coverage only. It is not a calibrated probability that the forecast is correct. The dashboard shows daily historical consumption, forecast daily consumption, the random-forest tree spread, and the inventory projection for the selected material. Tree spread is an ensemble disagreement signal, not a calibrated prediction interval; it is not propagated into the point-estimate stock projection. The forecasts assume the imported issue history is complete and representative; missing usage records, changing production plans, seasonality beyond the modeled weekday pattern, supplier allocation, and unrecorded receipts can materially change results. Possible idle stock means no issue movement is recorded for 90 days after at least 90 days of history; it is a review cue, not a determination of obsolescence.

The **Forecast performance** panel reads the latest saved evaluation for the active model version. It compares the model against a weekly seasonal-naive and 28-day moving-average baseline at network or selected warehouse scope. Evaluation uses three rolling origins (150, 120, and 90 days before the as-of date) and 7-, 30-, and 90-day cumulative demand horizons. Model selection is not automated by these metrics. Backfilled movement rows recorded after a historical origin are excluded from that origin's training window. See the [chronological model-evaluation workflow](../engineering/predictive-model-evaluation.md).

## API

- `GET /api/inventory/forecast/` returns the supported horizons, as-of date, readiness counts, model method, data warnings, and limitations. It accepts optional `warehouse_id`, `material_id`, `horizon` (`7`, `30`, or `90`), and `include_projection` (`true` or `false`) query parameters. When a material is selected with `include_projection=true`, it returns the recent 30 daily history points, selected forecast horizon, and daily inventory projection. The endpoint requires an authenticated ARES account.
- `latest_model_evaluation` contains the latest persisted evaluation for the current forecast model version, if one exists. It can be `null` until an operator runs an evaluation.
- `GET /api/imports/templates/` lists the dated-movement CSV schema.
- `GET /api/inventory-movements/` includes both the business event date (`occurred_at`) and the time ARES recorded the row (`created_at`).

The forecast is recomputed from current PostgreSQL records on request. Results are advisory; review source coverage and the corresponding material/stock records before acting.
