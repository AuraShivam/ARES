# ARES Resilience Score

ARES calculates a transparent operational resilience indicator from records in the selected organization. It is advisory and is not a calibrated probability of disruption or a guarantee of continuity.

## API

- `GET /api/resilience/score/` returns the current organization score, component evidence, coverage, missing information, methodology version, and recent snapshots.
- `POST /api/resilience/score/` records an immutable operational snapshot and audit event. Viewer memberships cannot record snapshots.
- `GET /api/resilience/score/?simulation_id=<uuid>` adds a comparison for a saved Digital Twin simulation visible to the current organization and user.

## Components

Default weights are supplier diversification 20%, inventory resilience 25%, logistics resilience 15%, geographic exposure 20%, and recovery readiness 20%. Set `ARES_RESILIENCE_SCORE_WEIGHTS` to configure all five weights; the values must be non-negative and total 100. Each report hashes the configured weights into its methodology version. Formula changes require a new base methodology version.

The score uses current verified supplier/material qualifications, recorded reorder points, approver-verified shipment outcomes, current Digital Twin exposure classifications, and recorded recovery buffers or qualified alternatives. Unknown or missing information is excluded from component scoring and reported in the response. The overall score is withheld when fewer than three components are measurable or coverage is below 50%; partial scores include only measured components and their weights are renormalized.

## Simulation comparison

The optional `simulation_id` comparison reports the baseline operational score alongside a separate inventory buffer comparison from the saved deterministic simulation. For each comparable material, ARES compares the scenario's baseline and simulated horizon-end available quantity with the sum of that material's recorded inventory reorder points. It reports the percentage of measured materials above that threshold and item-level quantities. Materials without comparable projections or reorder points appear as data gaps.

The scenario comparison does not write inventory or other operational records. ARES does not produce an overall simulated resilience score because the what-if engine does not recalculate every supplier, logistics, geographic, and recovery dimension. The simulation result is labeled separately from the operational score.

## Limits

- Geographic proximity or intersection is not proof that a facility was disrupted.
- Inventory thresholds and supplier alternatives are only as reliable as the source records.
- The comparison uses the what-if engine's horizon-end projection; it is not a day-by-day service-level forecast.
- Synthetic demo data is isolated and labeled; it must not be treated as real operations or model-validation evidence.
