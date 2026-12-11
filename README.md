# ARES

**Autonomous Resilient Enterprise Supply Chain** is a local-first application for monitoring supply-chain operations, assessing disruption exposure, and planning responses. The current MVP uses a Django REST Framework API, PostgreSQL, a React dashboard, and Redis for live dashboard events.

ARES is a standalone project. It does not require SAP or a direct connection to a company's ERP. Data is entered through the dashboard or authenticated API, imported from validated CSV files, or received from the public GDACS disaster feed.

## What ARES does

- **Maintains supply-chain records:** suppliers, materials, warehouses, inventory balances and movements, purchase orders and lines, shipments, and disruptions.
- **Evaluates supplier and logistics options:** record qualified supplier/material relationships, verified capacity, quotes and contracts; rank alternatives with transparent eligibility, delivery-history, lead-time, price, and linked-disruption evidence. Shipment allocations, milestones, carriers, destinations, quality inspections, and warehouse capacity are optional, source-backed records; missing information stays unknown.
- **Shows operational status:** the overview summarizes inventory, shipments, active alerts, and open disruptions. Searchable record pages support sorting and CSV export.
- **Maps network activity:** the World map plots endpoint connectors and optional source-attributed shipment paths, plus active GDACS points and validated source polygons with alert metadata. A direct connector is not a carrier route, and GDACS hazard presence alone does not establish a supplier or shipment impact.
- **Explores a supply-chain digital twin:** a live graph connects suppliers, materials, warehouses, purchase orders, shipments, and disruptions from PostgreSQL records. Its geographic view uses recorded coordinates and current GDACS source geometry; missing coordinates remain visibly unavailable.
- **Analyzes disruption exposure and what-if scenarios:** evidence distinguishes explicit operator-linked disruption, polygon intersection, policy-buffer proximity, indirect supply-chain dependency, unaffected, and unknown classifications. Supplier/warehouse failure, shipment delay, route disruption, material shortage, and demand surge simulations are saved separately and do not change operational records.
- **Assesses disruption risk:** an explainable rules engine combines event severity and confidence with linked supplier, shipment, order, material, inventory, region, and source-freshness evidence. ARES saves assessment history, opens threshold alerts, and reassesses relevant changes.
- **Forecasts shipment delays:** an experimental scikit-learn model trains from completed shipments whose actual dates were verified by an ARES approver. It can report late-delivery probability, delay estimates, supplier trends, and stock-cover context when sufficient verified examples exist.
- **Plans material demand:** an experimental model forecasts demand over 7, 30, and 90 days at network or explicit warehouse scope from dated inventory issue history. The Demand Planning page shows daily demand history, forecasts, projected stock, and reorder/safety-stock thresholds. Warehouse receipts count only when shipment lines explicitly allocate open purchase-order quantities to that warehouse. Forecasts are withheld until a scope has at least 60 days of issue history and 10 distinct consumption dates.
- **Evaluates model quality through the API, CLI, and AI Control Center:** authenticated chronological evaluation runs compare shipment-delay forecasts with transparent baselines and demand forecasts with weekly seasonal-naive and 28-day moving-average baselines across rolling origins. Saved metrics include scope, sample, model-version, and data-fingerprint details. Evaluation does not alter operational records or automatically calibrate live predictions.
- **Coordinates disruption work:** users create response plans and assign action items. Plans move through draft, approval, execution, and completion states; approver decisions and changes are audited. Email delivery and live webhook execution require explicit configuration and approval.
- **Ingests external hazard alerts:** a scheduled GDACS connector imports recent global disaster alerts and reports feed freshness. GDACS reports hazards; it does not confirm that an ARES supplier, route, or facility is affected.
- **Tracks changes and refreshes the dashboard:** direct API changes are audited. Authenticated WebSocket events tell the browser to refresh its data; 30-second polling is the fallback.
- **Runs optional AI-assisted analysis:** the AI Control Center shows measured data readiness and queues authenticated, bounded specialist workflows through role-limited read-only tools. PostgreSQL persists execution status, retry state, history, and specialist steps; independent specialists run in parallel, while procurement waits for supplier and inventory results. Operators can cancel queued jobs or request safe cancellation of running work. A human can hand a completed recommendation into an audited response-plan draft. The provider is disabled by default; explicit configuration is required before questions and selected records can be sent externally.
- **Measures resilience transparently:** a versioned organization score reports supplier diversification, inventory buffer, verified logistics performance, geographic exposure, recovery readiness, evidence coverage, and missing inputs. Saved what-if runs can be compared with the operational score using a separate inventory-buffer view; ARES does not invent an overall simulated score when not all dimensions are recalculated.
- **Supports organization workspaces:** authenticated users can switch among active organizations; backend querysets, background processing, and WebSocket groups are organization-scoped. Existing records are assigned to the default organization by a data-preserving migration.
- **Provides isolated synthetic history for demos:** `seed_demo_history` adds a clearly marked synthetic organization with dated movement and shipment examples. It is opt-in and separate from the regular demo seed; synthetic outcomes are not real-world training or evaluation evidence.

## How it works

```text
User → React dashboard → authenticated Django REST API → PostgreSQL
                                ↕
              Redis live events + change sequence ledger
                                ↑
    GDACS, change-retry, notification, and agent workers
```

The browser loads current records through the API. The backend validates requests, applies workflow rules, and stores records in PostgreSQL. Inventory receipts, issues, and adjustments update the on-hand balance and record the movement in one transaction. Historical movement CSV imports preserve the event date without changing today's balance. They can therefore provide input to demand forecasting without corrupting the current inventory total.

Risk rules and both ML models provide **advisory** results. Shipment predictions require approver-verified delivery outcomes. Demand predictions assume the imported issue history is complete and representative. Model confidence is a data-coverage indicator, not a calibrated guarantee. The regular demo seed does not fabricate shipment labels or movement history; the separately gated synthetic-history command creates illustrative examples for demos only and does not establish real-world model quality.

## Dashboard sections

| Section | Purpose |
| --- | --- |
| Network overview | Snapshot of operational records, low stock, shipments, disruptions, and active risk alerts |
| World map | Recorded endpoints, optional supplied shipment routes, and current GDACS event points/polygons with source metadata |
| Supply chain digital twin | Live dependency graph, geographic locations/hazards, impact reasons, health KPIs, isolated simulations, and saved scenario history |
| AI control center | Data readiness, bounded evidence-backed agent runs, execution history, and chronological shipment/demand model evaluations |
| Resilience score | Versioned operational score, component evidence and coverage, missing inputs, and saved-simulation inventory-buffer comparisons |
| Risk intelligence | Explainable disruption assessments and alerts, shipment predictions, human-reviewed AI response briefings, captured outcomes, calibration summaries, and reviewed response-plan effectiveness |
| Disruptions and response plans | Record disruption events, assign mitigation work, submit plans for approval, and track actions |
| Shipments and purchase orders | Review delivery commitments, supplier links, purchase-order lines, and shipment status |
| Inventory and demand planning | Inspect warehouse balances and movement history; review forecast demand, projected stockouts, and reorder advice |
| Suppliers, materials, and warehouses | Maintain the core network entities used to connect operational records |
| Data onboarding | Download CSV templates, preview and validate imports, commit accepted rows, and inspect GDACS feed freshness |
| Notifications and audit history | Review email delivery state and inspect recorded before/after changes |

## Run the local demonstration

The recommended demo runs on `http://localhost:8080` using Docker Compose, with PostgreSQL and Redis isolated in the local Compose network. Follow the [local demo walkthrough](docs/operations/demo-walkthrough.md) for a presenter flow and the [deployment and operations guide](docs/operations/deployment.md) for setup, operations, backup, recovery, and safe shutdown. The demo is loopback-only; GitHub Pages cannot run the Django API, workers, or PostgreSQL database.

## Repository map

```text
.
├── backend/
│   ├── config/               Django settings, URL routing, ASGI, and WSGI
│   └── supply_chain/
│       ├── agents/            AI-assisted analysis and bounded agent runtime
│       ├── digital_twin/      Network graph, impact analysis, and simulations
│       ├── management/
│       │   └── commands/      Django CLI commands and background workers
│       ├── migrations/        Versioned PostgreSQL schema changes
│       └── tests/             Backend behavior and integration tests
├── frontend/
│   ├── src/app/              Dashboard shell and application orchestration
│   ├── src/features/         Feature pages and workflows
│   ├── src/lib/              Shared API and display helpers
│   └── tests/                Frontend utility tests
├── docs/
│   ├── engineering/           Architecture, implementation, security, and testing
│   ├── operations/            Demo, deployment, recovery, and roadmap
│   ├── product/               Feature behavior and data onboarding
│   └── references/            Historical project documents
├── ops/                       PostgreSQL backup and guarded restore scripts
├── compose.demo.yaml         Local demonstration services
├── compose.production.yaml   Hosted runtime example
├── compose.production.ca.example.yaml  Optional TLS proxy example
└── README.md                 Project overview and entry points
```

For the rationale behind these boundaries, what belongs in each area, and how to place future features, see the [repository structure guide](docs/engineering/repository-structure.md). Local-only configuration, caches, build output, and the ignored `.local/archive/legacy-sap-purchase-order-project/` SQLite-era archive are not part of the Git repository.

## Guides

- [Architecture and request flow](docs/engineering/architecture.md)
- [ARES logo assets and usage](docs/engineering/brand-assets.md)
- [Supply-chain digital twin](docs/engineering/digital-twin.md)
- [Backend setup and API reference](backend/README.md)
- [Shipment and disruption risk intelligence](docs/product/risk-intelligence.md)
- [Supplier and logistics intelligence](docs/product/supplier-logistics-intelligence.md)
- [Demand forecasting and inventory planning](docs/product/demand-forecasting.md)
- [Operational resilience score](docs/product/resilience-score.md)
- [Isolated synthetic demonstration data](docs/engineering/synthetic-demo-data.md)
- [CSV imports and external data](docs/product/data-imports.md)
- [Response plans and approvals](docs/product/response-plans.md)
- [Security and quality](docs/engineering/security-quality.md)
- [Testing guide](docs/engineering/testing.md)
- [Deployment, backups, and recovery](docs/operations/deployment.md)
- [Local demo walkthrough and presenter flow](docs/operations/demo-walkthrough.md)
- [Agent runtime, provider setup, and data boundaries](docs/engineering/agentic-ai-foundation.md)
- [Project roadmap and current phase status](docs/operations/roadmap.md)
- [Historical reference documents](docs/references/README.md)
