# Supplier and logistics intelligence

ARES now supports evidence-backed supplier qualification and richer shipment records through additive PostgreSQL models and authenticated APIs. Existing supplier, warehouse, purchase-order, and shipment records remain valid; optional relationships stay empty until a user supplies an authoritative match.

## Supplier records

- `SupplierMaterial` records an active/inactive compatibility relationship, optional minimum and maximum order quantities, lead time, validity dates, source, and approver verification time.
- `SupplierCapacity` records a material-specific capacity snapshot, reserved quantity, unit, effective/expiry dates, source, and verification time. Capacity without a current verified quantity is reported as **unknown**.
- `SupplierQuote` records decimal unit price, currency, minimum order, additional charges, quoted/valid dates, source, and verification time.
- `SupplierContract` records an operator-entered reference, optional material, term dates, quantity limits, agreed unit price/currency, delivery conditions, and procurement restrictions. ARES does not create contract data or infer contractual terms.
- `WarehouseCapacity` records a verified warehouse or material-specific capacity snapshot. Existing warehouse active status remains the operational availability field.
- `SupplyChainLocation` is a normalized, source-attributed location with optional coordinates. Supplier, warehouse, and distribution-destination records can link to it. No location or coordinates are backfilled from names.

Only staff or members of the `ares_approvers` group may set `verified_at` on these source records. Other authenticated users can record unverified information, which does not count as confirmed capacity, a current quote, or an active contract in the supplier evaluation.

## Supplier evaluation and performance

`GET /api/suppliers/evaluate/?material_id=<uuid>&quantity=<decimal>&currency=USD&warehouse_id=<uuid>` ranks active, compatible supplier-material records. Candidate results include:

- Quantity eligibility and reasons.
- Minimum/maximum order limits.
- Current verified capacity, reservations, and remaining quantity, or an explicit unknown state.
- Configured lead time and its source.
- Current verified quote or active contract pricing, with no automatic currency conversion.
- Verified delivery and quality history.
- Explicitly linked active disruptions and optional straight-line distance from recorded coordinates to a selected warehouse.

The rank order is returned with the response: quantity eligibility, confirmed capacity, active supplier-linked disruption count, verified on-time rate, lead time, comparable total price, then the existing supplier risk score. A distance value is informational only; it is not a carrier route, transit estimate, or hazard-impact conclusion. The result is decision support, not a procurement order or approval.

`GET /api/suppliers/<supplier-uuid>/performance/` summarizes only shipment outcomes marked verified by an ARES approver. Delivery performance excludes records without an ETA from on-time/late percentages. Quality performance uses approver-only `ShipmentQualityRecord` inspection quantities. If no verified records exist, the API returns counts of zero and null rates rather than fabricating a metric.

`GET /api/carriers/<carrier-uuid>/performance/` reports outcomes from verified shipments explicitly linked to that carrier. Observed transit duration is calculated only when a shipment has a dispatched/picked-up milestone and a delivered milestone; no transit value is inferred from ETA or route geometry.

## Shipment and logistics records

- `Carrier` stores a carrier identity and optional contact/service details. The existing shipment `carrier` text field remains for API compatibility; `carrier_record` is an optional explicit foreign key.
- `DistributionDestination` stores a normalized destination identity and can link to `SupplyChainLocation`.
- `Shipment.origin_warehouse`, `destination_warehouse`, and `destination_record` provide optional explicit relationships. Existing origin/destination labels and endpoint coordinates are preserved.
- Route geometry, distance, expected transit hours, and source update time are optional and must come from an identified source. ARES does not generate routes, traffic, or carrier tracking.
- `ShipmentLine` allocates a shipment quantity to a purchase-order line. It supports split deliveries while enforcing, in a transaction, that all allocations against an order line do not exceed its ordered quantity. Quantities must use the purchase-order material's recorded unit; ARES does not silently convert units. The shipment and order line must belong to the same purchase order.
- `ShipmentMilestone` stores timestamped shipment events. When both `source_name` and `source_event_id` are supplied, duplicate source events resolve to the existing record.
- `ShipmentQualityRecord` captures inspected, accepted, and rejected quantities for an allocated shipment line. Writes are restricted to approvers; each inspection quantity is bounded by the shipment-line allocation.

No shipment-line allocations, supplier qualification, capacity, quotes, contracts, route details, or quality results are inferred during migration. Legacy shipment labels remain available and continue to be used where the new explicit foreign keys are empty.

## API resources

All endpoints below require authentication. Standard list/retrieve/create/update/delete behavior applies unless noted.

| Resource | API path |
| --- | --- |
| Normalized locations | `/api/supply-chain-locations/` |
| Supplier/material qualifications | `/api/supplier-materials/` |
| Supplier capacity snapshots | `/api/supplier-capacities/` |
| Supplier quotes | `/api/supplier-quotes/` |
| Supplier contracts | `/api/supplier-contracts/` |
| Warehouse capacity snapshots | `/api/warehouse-capacities/` |
| Distribution destinations | `/api/distribution-destinations/` |
| Carriers | `/api/carriers/` |
| Shipment allocations | `/api/shipment-lines/` |
| Shipment milestones | `/api/shipment-milestones/` |
| Shipment quality records | `/api/shipment-quality-records/` (approver role required) |
| Supplier alternatives | `/api/suppliers/evaluate/` (GET) |
| Supplier performance | `/api/suppliers/<uuid>/performance/` (GET) |
| Carrier performance | `/api/carriers/<uuid>/performance/` (GET) |

For example, after adding a material qualification and a current verified capacity snapshot, request:

```text
GET /api/suppliers/evaluate/?material_id=<material-uuid>&quantity=250&currency=USD
```

The evaluation does not change operational records. An operator must confirm evidence and use existing ARES workflows for subsequent response actions.

## Source and migration notes

Migration `0020_distributiondestination_and_more` adds the optional relationships and supporting entities without rewriting or deleting operational data. Existing suppliers and warehouses are not assigned generated location records, and existing shipments are not assigned guessed warehouses or shipment-line quantities. See [Digital Twin relationship behavior](../engineering/digital-twin.md) for how explicit links and legacy endpoint matching are represented.
