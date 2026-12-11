# ARES

ARES (Autonomous Resilient Enterprise Supply Chain) is a hackfest MVP for supply-chain visibility and disruption response. This repository contains a Django REST API and a React dashboard.

For repository-level orientation, see the [architecture guide](../docs/engineering/architecture.md) and [delivery roadmap](../docs/operations/roadmap.md).

For a repeatable localhost demonstration, see the [demo walkthrough](../docs/operations/demo-walkthrough.md). It identifies the sample records as synthetic and explains the runtime and provider checks that remain environment-dependent.

## Current scope

- Django REST APIs for suppliers, materials, warehouses, inventory, purchase orders and their line items, shipments, disruptions, inventory movements, and audit history.
- A scheduled GDACS connector that ingests global recent disaster alerts, deduplicates source events, and reports feed freshness and sync results.
- A transparent, rule-based risk assessment endpoint that stores explainable assessment history, reassesses material GDACS event changes, and maintains threshold, deduplicated, cooldown-aware advisory alerts.
- An experimental scikit-learn shipment-delay predictor trained on demand from approver-verified delivery outcomes, with factors, conditional delay ranges, supplier trends, and stock-cover estimates when movement history is sufficient.
- An experimental scikit-learn material-demand forecast at `GET /api/inventory/forecast/` for 7-, 30-, and 90-day horizons, stockout outlook, safety stock, and advisory reorder quantities. It needs dated issue history; current balances do not count as demand observations. See the [forecast guide](../docs/product/demand-forecasting.md).
- Chronological evaluation runs for shipment-delay and demand-forecast models, with persisted out-of-time metrics, transparent baselines, probability diagnostics, and data fingerprints. See the [model evaluation guide](../docs/engineering/predictive-model-evaluation.md).
- Approver-reviewed incident outcomes and a descriptive report for comparing historical labels with the latest risk scores.
- An idempotent email outbox for risk and response-plan events, plus audited dry-run and explicitly approved webhook execution for selected response actions.
- Responsive React dashboard for network signals, demand planning, operational records, disruption assessment, creating disruptions and multi-line purchase orders, recording inventory movements, and previewing/committing validated CSV imports.
- Optional bounded specialist and coordinator runtime with authenticated execution APIs, persisted workflow stages, evidence-checked results, prompt/policy version metadata, lifecycle audit events, and read-only operational-data tools. The React AI Control Center displays readiness, saved execution stages, and model evaluations. The provider is disabled by default and sends data externally only after explicit environment opt-in.
- Interactive world map for recorded shipment endpoints, optional source-attributed shipment paths, and active GDACS points/polygons with event metadata. Endpoint connectors are distinct from actual supplied paths; ARES does not infer coordinates or routes from free-text locations.
- PostgreSQL stores ARES application data. The MVP supports records entered through its APIs, dashboard forms, and demo-data command.

Risk recommendations are advisory. A configured webhook can run only for a selected action after plan approval, a separate approver execution request, and an explicit environment-level enable flag.

## How the backend works

1. The React client sends JSON or validated CSV uploads to Django REST Framework. Login issues a time-limited API token; domain endpoints require authentication.
2. Serializers validate field values and relationships before a write. Approver-only endpoints enforce role checks on the server, so the browser cannot approve its own request by changing a payload.
3. Django stores operational records in PostgreSQL. Inventory movement writes update the balance and append the movement record in a transaction. CSV imports first create a preview; commit revalidates every row and writes the batch atomically.
4. Risk assessment and demand-planning endpoints combine saved records into advisory reports. The shipment model trains from approver-verified delivery outcomes. The demand model trains from dated issue movements. Neither invents history when training data is missing.
5. Successful changes are audited and publish small WebSocket invalidation events after commit. The browser reloads current data from the API; it keeps a 30-second polling fallback. Separate workers poll GDACS, retry event delivery, dispatch configured notifications, and process queued agent runs.

## Main workflows

- **Supply-chain operations:** create or import suppliers, materials, warehouses, balances, purchase orders, shipment records, and disruptions. Purchase orders can contain multiple material lines.
- **Stock tracking:** submit a receipt, issue, or adjustment. Live movements update on-hand stock; historical movement imports keep their original business date and do not change today's balance. Link receipt history to purchase orders when possible to improve lead-time estimates.
- **Disruption review:** assess a reported event, inspect its evidence and data gaps, review threshold alerts, and have an approver record confirmed impact or no-impact outcomes.
- **Shipment delay learning:** mark delivered dates as verified only after an approver reviews evidence. Only verified completed shipments enter the experimental model's training set.
- **Demand planning:** import dated usage movements, then review 7/30/90-day forecasts, stockout estimates, safety stock, and suggested reorder quantities. Each material needs at least 60 days of history and 10 distinct issue dates; current stock by itself is insufficient.
- **Response execution:** draft and assign mitigation actions, submit the plan for approval, track progress, and inspect the audit trail. Email is disabled by default; live webhooks need a configured host allowlist, an approved active plan, a separate approver request, and an environment-level enable flag.
- **External hazard monitoring:** poll GDACS for recent global disaster alerts. These alerts provide context and are not supplier, carrier, or facility telemetry.
- **Agent workflows:** the AI Control Center submits to the PostgreSQL-backed queue. Run `python manage.py run_agent_worker` in a separate backend terminal when using `runserver`; Compose starts `agent-worker` automatically. To check provider credentials without sending an analysis request, run `python manage.py check_agent_provider --probe` after explicitly configuring a provider.
- The asynchronous coordinator runs independent specialists in parallel, waits for supplier and inventory before procurement, then uses a separate evidence evaluator that can request one bounded revision. GDACS-triggered coordinator queueing is disabled by default; enable it only with an active automation user and explicit provider external-processing opt-in. It creates no automatic simulations, approvals, or operational actions.

See the [risk guide](../docs/product/risk-intelligence.md), [demand-planning guide](../docs/product/demand-forecasting.md), [CSV import guide](../docs/product/data-imports.md), and [response-plan guide](../docs/product/response-plans.md) for model limits and operating details.

## Run locally

The backend requires Python 3.11 or newer for the predictive-risk dependencies.

Backend (from this directory):

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
# Edit .env with the PostgreSQL database and account provisioned for your environment.
# Django does not read .env automatically; export its values in this shell:
set -a
source .env
set +a
python manage.py migrate
python manage.py createsuperuser
python manage.py seed_demo
python manage.py runserver
```

The authenticated dashboard uses Redis-backed WebSocket invalidation events when available and retains 30-second polling as a fallback. `runserver` uses the in-memory channel layer when `DJANGO_DEBUG=true`; that layer is for a single local process. For multi-process runtime, set `ARES_REDIS_URL` to Redis and run Daphne/ASGI as shown in the Compose deployment guide.

Run a chronological backtest from this directory with `python manage.py evaluate_predictive_models --model all`; use `--model shipment_delay` or `--model material_demand` to run one model. Evaluations are read-only against operational records and write a saved evaluation-run record. The management command uses PostgreSQL because the run history is persisted.

In a separate backend terminal, run the public GDACS current-events GeoJSON API sync once with `python manage.py sync_gdacs_alerts`, or poll continuously with `python manage.py sync_gdacs_alerts --watch`. The connector uses the official `geteventlist/events4app` API's bounded recent collection and requires no API credential. GDACS refreshes its standard data about every six minutes; ARES enforces that minimum polling interval. Configure `ARES_GDACS_MIN_ALERT_LEVEL` as `green`, `orange`, or `red` (default `orange`) and `ARES_GDACS_POLL_INTERVAL_SECONDS` (default `360`) in the backend environment. The Data onboarding page shows the latest feed status; `GET /api/feeds/status/` returns the endpoint and status to authenticated users. See the [GDACS API quick start](../docs/product/data-imports.md#gdacs-live-feed) for source references.

Risk alerts default to score `60` with a `60` minute cooldown. Set `ARES_RISK_ALERT_SCORE_THRESHOLD` (0–100) and `ARES_RISK_ALERT_COOLDOWN_MINUTES` in the backend environment to change those values. Alerts are persisted and shown in the dashboard.

Response/risk emails are queued in the database and are not sent unless `ARES_EMAIL_DELIVERY_ENABLED=true`. Configure `ARES_NOTIFICATION_FROM_EMAIL`, `ARES_NOTIFICATION_OPERATIONS_EMAILS`, and the `EMAIL_*` provider values in the ignored local `.env` or deployment secret store, then run `python manage.py dispatch_notifications`. The command can be scheduled by a worker; overall deployment Phase 8 covers hosted scheduling and monitoring. Submissions go to users in `ares_approvers`/staff who have email addresses; decisions and task updates go to the plan creator and configured operations recipients. Missing recipients are recorded as unroutable.

Response action items default to manual tasks. For a webhook action, configure `ARES_ACTION_WEBHOOK_URL` and its exact hostname in `ARES_ACTION_WEBHOOK_ALLOWED_HOSTS`; keep any `ARES_ACTION_WEBHOOK_TOKEN` in the ignored local `.env` or deployment secret store. Live execution also requires `ARES_ACTION_EXECUTION_ENABLED=true`, an approved and active response plan, an approver request with explicit confirmation, and an `Idempotency-Key` header. Dry-run is the default and performs no side effect. Do not put credentials in action payloads.

Frontend (from the repository root, in another terminal):

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

Open the Vite URL shown in the terminal. The dashboard expects the API at `http://127.0.0.1:8000/api`; set `VITE_API_BASE_URL` if the backend runs elsewhere.

PostgreSQL 14 or newer must be available before running migrations. Configure `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, and `POSTGRES_PORT` using values from your local PostgreSQL setup or database administrator. Leave `POSTGRES_HOST` blank to use the local Unix socket; only set `POSTGRES_SSLMODE` when your database administrator specifies a TLS mode. Never commit `.env` or place real credentials in `.env.example`.

The dashboard includes searchable and sortable views for supply-chain records, CSV export for the current view, and forms for disruption intake, purchase-order creation, and inventory receipts/issues/adjustments. The CSV import screen supports downloadable templates, row validation, duplicate handling, and a review step before committing. Historical movement templates include an event date and optional purchase-order link; imported events do not change current balances. Assessment scores show their factors and advisory recommendation before a user can mark the disruption under review.

## Authentication and access

All API routes require an authenticated account except `GET /api/health/` and `POST /api/auth/login/`. Create the first administrator with `python manage.py createsuperuser`; administrators can create standard users and manage the `ares_approvers` group in Django Admin. Assign approval rights by adding a user to that group. Staff and superuser accounts can also approve or reject response plans. Review decisions record the authenticated account identity; clients cannot choose the reviewer name.

The React app signs in through `/api/auth/login/`, keeps the API token in the current browser tab's session storage, and expires tokens after eight hours by default. Logout revokes the account's active API token. Configure `ARES_API_TOKEN_TTL_HOURS` to change the lifetime. Login attempts are rate limited. `python manage.py test supply_chain.tests` runs the backend API and workflow coverage.

For a trusted local demo, `.env.example` sets `DJANGO_DEBUG=true` and Django uses a development-only fallback secret if none is supplied. Before deploying, set `DJANGO_DEBUG=false`, provide a strong unique `DJANGO_SECRET_KEY`, configure `DJANGO_ALLOWED_HOSTS` and `CORS_ALLOWED_ORIGINS`, and serve through HTTPS. `DJANGO_SECURE_SSL_REDIRECT` and `DJANGO_SECURE_HSTS_SECONDS` are available for HTTPS deployments; enable them only after the TLS endpoint is correctly configured. Do not reuse the development fallback secret.

## API overview

- CRUD: `/api/suppliers/`, `/api/materials/`, `/api/warehouses/`, `/api/inventory/`, `/api/purchase-orders/`, `/api/shipments/`, `/api/disruptions/`
- Supplier/logistics intelligence: `/api/supply-chain-locations/`, `/api/supplier-materials/`, `/api/supplier-capacities/`, `/api/supplier-quotes/`, `/api/supplier-contracts/`, `/api/warehouse-capacities/`, `/api/distribution-destinations/`, and `/api/carriers/`. `GET /api/suppliers/evaluate/?material_id=<uuid>&quantity=<decimal>&currency=USD` returns transparent alternatives; `GET /api/suppliers/<uuid>/performance/` and `/api/carriers/<uuid>/performance/` summarize verified history. See the [supplier and logistics guide](../docs/product/supplier-logistics-intelligence.md).
- Shipment logistics: `/api/shipment-lines/` allocates shipment quantities to purchase-order lines without exceeding the ordered total; `/api/shipment-milestones/` stores timestamped events and deduplicates source event IDs; `/api/shipment-quality-records/` records inspected/accepted/rejected quantities and requires an ARES approver. Shipment warehouse, destination, and carrier foreign keys are optional, while legacy endpoint/carrier text remains supported.
- `GET /api/purchase-order-lines/` lists normalized order lines. Create or replace lines through the nested `lines` array on a purchase order; an omitted line number is assigned from its position. Existing line IDs and received quantities are retained when a line number is reused.
- `POST /api/inventory-movements/` records a receipt, issue, or adjustment and atomically updates that inventory balance. Receipts need a positive `quantity_delta`, issues a negative one, and adjustments may be positive or negative. A movement that would make stock negative is rejected. The movement includes `occurred_at` (business date); a receipt may link to a purchase order.
- `GET /api/audit-events/` lists before/after snapshots for direct API create, update, and delete operations. It is read-only through the API.
- Inventory accepts either a `warehouse` ID or the legacy `location` label. Location-only requests continue to work and receive a stable generated warehouse record.
- `GET /api/overview/` for dashboard totals and open disruptions
- `POST /api/risk/assess/` with `{ "disruption_id": "<uuid>" }` or `{ "title": "...", "severity": "high", "description": "...", "affected_region": "..." }`. The response includes a point breakdown, linked evidence coverage, data gaps, and an advisory recommendation.
- `GET /api/risk/assessments/` lists stored assessment snapshots; filter with `?disruption_id=<uuid>`.
- `GET /api/risk/alerts/?status=active` lists current threshold alerts. `GET /api/risk/policy/` returns the effective alert threshold, cooldown, and risk bands.
- `GET /api/risk/outcomes/` lists reviewed labels for staff and `ares_approvers`; `POST /api/risk/outcomes/` records or corrects a verified incident outcome. Submit `{ "disruption_id": "<uuid>", "outcome": "impact", "evidence_notes": "..." }`; use `no_impact` for a verified incident with no material supply-chain impact. The dashboard's Risk intelligence page provides the reviewer workflow and calibration report.
- `GET /api/risk/calibration/` and `python manage.py calibrate_risk` summarize observed outcomes by risk band and precision/recall at the alert threshold. This is descriptive, uses only reviewer-entered labels, and does not tune or train the scoring rules.
- `GET /api/risk/predictive/` trains the experimental shipment model from verified historical delivery records and returns readiness, delay estimates, supplier trends, and stock-shortage estimates. It returns no predictions until the minimum training sample is available. `POST /api/shipments/<shipment-uuid>/verify-delivery/` lets staff or `ares_approvers` verify a delivered shipment with its actual date and evidence notes.
- `GET /api/inventory/forecast/` builds per-material demand forecasts for 7, 30, and 90 days, projected stockout dates, and advisory reorder/safety-stock estimates from dated issue movements. Predictions are withheld until each material has at least 60 history days and 10 distinct consumption days; see the [demand forecasting guide](../docs/product/demand-forecasting.md).
- `POST /api/models/evaluations/` with `{ "model": "shipment_delay" }` or `{ "model": "material_demand" }` saves a chronological evaluation run; optional `as_of_date` supports historical cutoffs. `GET /api/models/evaluations/` lists the latest 50 runs, and `GET /api/models/evaluations/<uuid>/` retrieves one. POST is limited to two evaluations per user per hour. See the [predictive model evaluation guide](../docs/engineering/predictive-model-evaluation.md).
- Agent workflow API: `POST /api/ai/executions/queue/` and `POST /api/ai/disruption-workflows/queue/` return durable queued executions. Poll `GET /api/ai/executions/<uuid>/` for state and stage results; `POST /api/ai/executions/<uuid>/cancel/` cancels queued work or requests cooperative cancellation. The old synchronous POST endpoints remain for compatibility. See the [agentic AI guide](../docs/engineering/agentic-ai-foundation.md) for retry, retention, and worker details.
- `GET /api/health/`
- `GET /api/ai/status/`, `/api/ai/tools/`, and `/api/ai/data-readiness/` report provider configuration (without checking reachability), the read-only tool registry, and current model/data coverage.
- The legacy `POST /api/ai/executions/` starts one role-scoped specialist or sequential coordinator workflow with `{ "agent_id": "coordinator", "question": "...", "specialists": ["risk_intelligence", "inventory_intelligence"] }` and an `Idempotency-Key` header. The dashboard now uses `/api/ai/executions/queue/` for asynchronous work. The `specialists` field is optional; omission selects all five if the deployment's specialist cap allows it. `GET /api/ai/executions/` and `GET /api/ai/executions/<uuid>/` show only the signed-in user's executions and persisted specialist/synthesis stages. Calls are limited to five per hour; tool calls, specialist count, timeout, and output tokens are bounded. The runtime is disabled unless an operator configures the provider and explicitly enables external processing. Recommendations always require human approval. See the [agentic AI foundation guide](../docs/engineering/agentic-ai-foundation.md).
- `python manage.py check_agent_provider --probe` explicitly sends an authenticated GET to the provider's model-list endpoint to check connectivity and credential acceptance; it does not submit an analysis prompt. Without `--probe`, the command reports configuration only.
- `GET /api/map/data/` returns shipment endpoint coordinates, optional validated route paths, and active GDACS event points/polygons with source timestamps and available source metrics.
- `GET /api/digital-twin/graph/`, `/nodes/`, and `/edges/` return the current database-derived graph with filtering and bounded pagination. `GET /api/digital-twin/entities/<type>/<uuid>/` returns one entity and its direct graph relationships.
- `GET /api/digital-twin/geo/` returns GeoJSON for supplied supplier/warehouse coordinates, shipment endpoints/paths, and current validated GDACS source geometries with lifecycle and event metadata. Coordinates are optional; ARES does not geocode names or regions, and endpoint connectors are not verified carrier routes.
- `GET /api/digital-twin/health/` returns supplier, warehouse, material, inventory, shipment, purchase-order, shortage, and missing-coordinate metrics.
- `GET /api/digital-twin/impacts/<disruption-uuid>/` returns canonical exposure classifications and structured evidence, plus legacy classification fields, and configured geographic thresholds. `GET /api/digital-twin/dependencies/<type>/<uuid>/` lists direct upstream/downstream relationships.
- `POST /api/digital-twin/simulations/` runs and stores an isolated `SIMULATED` scenario; `GET /api/digital-twin/simulations/` lists the signed-in user's simulations and `GET /api/digital-twin/simulations/<simulation-uuid>/` retrieves a result. Simulation writes do not update operational records.
- `GET /api/resilience/score/` returns a versioned, coverage-aware operational score. `POST /api/resilience/score/` records a score snapshot and audit event. Add `?simulation_id=<uuid>` to the GET request for a separate baseline-versus-simulated inventory-buffer comparison; an overall simulated score is withheld when other components are not recalculated.
- `GET /api/organizations/` lists the authenticated user's active organizations. Send `X-ARES-Organization: <organization-uuid>` with authenticated API requests to select a workspace. Organization administrators can use `/api/organizations/memberships/` to review and manage member roles. Existing records are backfilled into the default organization by migration `0027_backfill_default_organization`.
- `GET /api/digital-twin/sync/status/` reports the sequence cursor, pending publishes, and external-feed last-success status; `GET /api/digital-twin/changes/?since=<sequence>` provides recovery after a WebSocket disconnect. Run `python manage.py retry_digital_twin_events --watch` to retry undelivered invalidations.
- `GET /api/feeds/status/` returns the GDACS source's last attempt, last success, recent event count, and sync errors.
- `POST /api/auth/login/` accepts `username` and `password`, returning an expiring API token; `GET /api/auth/me/` returns the signed-in user; `POST /api/auth/logout/` revokes the token.
- `GET /api/response-plans/`, `POST /api/response-plans/`, and `GET/PATCH /api/response-plans/<plan-uuid>/` manage plans and their draft action items. A plan create request includes a disruption, plan owner, and at least one owned action.
- `POST /api/response-plans/<plan-uuid>/{submit,approve,reject,start,complete,cancel}/` performs guarded workflow transitions. Approval and rejection require staff or `ares_approvers` membership. See the [response-plan guide](../docs/product/response-plans.md) for payloads and transition fields.
- `GET /api/response-actions/`, `GET/PATCH /api/response-actions/<action-uuid>/` lists action items and updates their status/outcome while a plan is active. `POST /api/response-actions/<action-uuid>/execute/` accepts `{ "dry_run": true }` by default; live mode requires an approver and the `Idempotency-Key` header.
- `GET /api/notifications/` lists delivery state for the signed-in email recipient; staff and approvers can inspect the full outbox.
- `GET /api/imports/templates/` returns supported CSV headers and upload limits.
- `GET /api/imports/` lists recent import batches; `GET /api/imports/<batch-uuid>/` returns its row-level preview or result.
- `POST /api/imports/preview/` accepts multipart fields `entity_type`, `source_name`, `duplicate_policy`, and `file`; `POST /api/imports/<batch-uuid>/commit/` revalidates and commits an eligible preview atomically.

Purchase order creation supports the original one-material shape (`material`, `quantity`, and `unit_price`) or normalized multiple lines, for example:

```json
{
  "number": "PO-EXAMPLE-1",
  "supplier": "<supplier-uuid>",
  "currency": "USD",
  "lines": [
    { "material": "<material-uuid-1>", "quantity": "4.00", "unit_price": "12.50" },
    { "material": "<material-uuid-2>", "quantity": "2.00", "unit_price": "30.00" }
  ]
}
```

The additive migration assigns warehouses to existing location labels and creates one line for each existing purchase order, preserving the existing purchase-order header fields and API shape.

The API enforces authentication and approver permissions for the response review workflow. Deployment controls, automated security review, production secret management, and HTTPS hosting still need to be configured before exposing the app publicly.

## Data onboarding

See [the import guide](../docs/product/data-imports.md) for supported columns, natural keys, import order, duplicate policies, blank-cell behavior, and API details. Imports are supported for suppliers, materials, warehouses, inventory balances, dated inventory movements, purchase orders, shipments, and disruptions. Historical movements preserve issue and receipt event dates without modifying today's balance; linked receipt records can inform lead-time estimates. GDACS source events become advisory disruptions and retain provider attribution and source timestamps. They do not prove that a particular supplier, carrier, facility, or route is affected.

The digital twin uses nullable supplier, warehouse, and disruption coordinates added by the additive `0012_digital_twin` migration. Add only verified coordinate pairs through authenticated record APIs or CSV imports. See the [digital twin guide](../docs/engineering/digital-twin.md) for entity relationships, API queries, exposure methodology, simulation assumptions, and sequence recovery.

The deterministic disruption rules combine severity and confidence with linked supplier, shipment, order, material, inventory, region, and source-freshness evidence. Shipment-delay estimates are a separate experimental model based only on verified actual delivery dates. Demand forecasts are trained from dated issue movements. The demo seed does not contain fabricated labels or consumption history, so prediction endpoints can report that more data is needed. From this directory, run `python manage.py evaluate_risk` to see the disruption-rule scenarios and target bands. See the [risk guide](../docs/product/risk-intelligence.md) and [demand guide](../docs/product/demand-forecasting.md) for data requirements and limits; rule scenarios are not an empirical prediction-quality benchmark.

For an isolated, opt-in 12-month synthetic-history dataset, follow the [synthetic demonstration data guide](../docs/engineering/synthetic-demo-data.md). Use `python manage.py seed_demo_history --confirm-synthetic` only in a disposable demo environment after setting `ARES_ALLOW_SYNTHETIC_DATA=true` and creating a staff account. Generated records are clearly labeled and are not model-accuracy evidence.
