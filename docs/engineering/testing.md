# ARES test guide

## Automated checks

GitHub Actions runs the Django checks and PostgreSQL-backed test suite, frontend unit tests and production build, dependency audits, Docker Compose configuration validation, a fresh demo-stack startup, and a Chromium browser smoke workflow. The workflow uses isolated PostgreSQL/Redis services and a fresh demo database; it does not use the developer's local `.env.demo` or database volume.

The CI browser workflow starts the Compose API and web services, loads the repeatable demo dataset, creates a temporary CI-only administrator, and checks sign-in, the map page, and the supply-chain twin. The external GDACS polling worker is not started by this check; GDACS parsing and sync failure paths remain covered with mocked upstream responses in the backend tests.

## Backend

Use a configured PostgreSQL database and Redis service for local backend checks. Run from `backend/`:

```sh
cd backend
python manage.py test supply_chain.tests
```

Django creates and removes an isolated PostgreSQL test database. The configured database role needs permission to create databases. The feed tests mock upstream responses, and notification tests mock the mail provider; the suite does not send real email or call GDACS.

The backend suite covers token login/expiry/logout, authentication and approver permissions, response-plan transitions, inventory validation, risk outcome auditing, notification recipient privacy and dispatch, action dry-run idempotency, safe API errors, GDACS sync retry/idempotency, and digital-twin relationships and simulation boundaries. Agent tests use fake providers and cover disabled-provider status, secret non-disclosure, read-only tool registration and role allowlists, idempotent execution, bounded specialist coordination, the separate evidence-evaluator revision gate, opt-in GDACS workflow queueing, durable queueing, payload cleanup, retry and stale-worker recovery, cancellation, and procurement dependency ordering. They do not call a live AI provider.

`backend/supply_chain/tests/test_websocket.py` adds authenticated socket coverage for origin validation, inactive/invalid/expired credentials, active-session expiry, multiple clients, ordered and duplicate invalidation events, reconnects, disconnect cleanup, and transaction commit ordering. Tests use an in-memory Channels layer; deployment-specific Redis behavior is exercised by the Compose smoke run in CI.

## Frontend unit tests and build

```sh
cd frontend
pnpm test
pnpm build
```

The frontend tests cover API error formatting and visible-tab dashboard polling behavior. Polling pauses while the browser tab is hidden and refreshes immediately when the tab becomes visible again. `pnpm build` compiles the production dashboard bundle.

## Browser end-to-end test

Start the local demo using the instructions in [the deployment guide](../operations/deployment.md), seed demo records, and provision a local demo user. Do not overwrite or reset an existing `.env.demo` or PostgreSQL volume. From `frontend/`, install Chromium once and run:

```sh
pnpm exec playwright install chromium
ARES_E2E_USERNAME=your-demo-user ARES_E2E_PASSWORD='your-local-demo-password' pnpm e2e
```

Set `ARES_E2E_BASE_URL` to a different local address if the dashboard is not at `http://127.0.0.1:8080`. The browser journey covers sign-in, overview loading, opening the world map, and opening the supply-chain twin. It uses the configured local demo account; credentials are not stored in the test or repository.

## Latest local verification

The latest implementation pass applied migrations `0001–0027` to a fresh temporary UTF-8 PostgreSQL cluster and passed all 104 backend tests. Django's system check and migration consistency check passed. Frontend unit tests passed (4/4), the production build passed, and the Chromium browser journey passed against a temporary Daphne API and Vite production preview backed by the disposable PostgreSQL database. The full Docker Compose image/start workflow was not run locally because the Docker daemon was unavailable. No existing ARES database or Docker volume was used.

## Environment-dependent checks

Local test execution still depends on installed backend dependencies and reachable PostgreSQL/Redis services. The CI workflow is the reproducible full-stack verification path. The agent queue uses PostgreSQL row locking and should be tested against PostgreSQL, not treated as verified by an SQLite-only run. Live GDACS availability, a live AI provider, SMTP delivery, webhook execution, off-host backups, and production monitoring require separately configured environments. Mocked feed tests and successful CI do not establish that external providers are available in a particular deployment.
