# Isolated synthetic history dataset

The existing `seed_demo` command remains a small operational smoke fixture. `seed_demo_history` adds a separate organization for demos that need dated consumption and delivery examples.

## Safety and contents

The command creates or updates the organization `ares-synthetic-demo`, marked as a demo organization. It contains three suppliers, three materials, two warehouses, supplier qualifications/capacity/quotes, weekly inventory issues across 52 weeks, purchase-order lines, allocated shipments and milestones, verified illustrative delivery outcomes, and one synthetic flood scenario. Generated records use the source name `ARES_SYNTHETIC_DEMO`. No GDACS source event or live operational record is fabricated.

Run it only in a disposable demo or test environment. Both an explicit environment opt-in and command confirmation are required:

```sh
cd backend
ARES_ALLOW_SYNTHETIC_DATA=true python manage.py seed_demo_history --confirm-synthetic
```

The Docker demo example sets `ARES_ALLOW_SYNTHETIC_DATA=true`. If the local ignored `.env.demo` was copied before this setting existed, add it there intentionally. Create a Django staff user first; the command grants the existing staff account membership in the synthetic organization. It is idempotent and can be rerun to refresh generated records. Select **ARES Synthetic Demonstration** in the dashboard to view the data.

## Reset

The command does not delete records. To reset the dataset, use a fresh, isolated demo PostgreSQL database/Compose project and run the command there. Do not use `docker compose down -v` on a database volume that may contain user-entered records. Back up any demo data that needs to be retained before replacing its database.

## Interpretation

These records are for exercising screens, algorithms, and workflows. Their generated delivery outcomes and consumption patterns are not empirical evidence and must not be used to report model accuracy, supplier performance, or real-world resilience. Representative evaluation requires consented or properly licensed operational history with verified outcomes.
