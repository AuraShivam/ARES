"""Read-only data coverage report for planned agent and predictive capabilities."""

from datetime import timedelta

from django.db.models import Count, Min, Q
from django.utils import timezone

from .demand_forecast import MIN_HISTORY_DAYS, MIN_ISSUE_DAYS, LOOKBACK_DAYS
from .gdacs_feed import FEED_KEY
from .agents.providers import provider_readiness
from .models import (
    Disruption,
    ExternalFeed,
    ExternalFeedEvent,
    Inventory,
    InventoryMovement,
    Material,
    PurchaseOrder,
    PurchaseOrderLine,
    Shipment,
    ShipmentLine,
    ShipmentMilestone,
    ShipmentQualityRecord,
    Supplier,
    SupplierCapacity,
    SupplierContract,
    SupplierMaterial,
    SupplierQuote,
    SupplyChainLocation,
    Warehouse,
    WarehouseCapacity,
    Carrier,
    DistributionDestination,
)
from .predictive_risk import MIN_ROWS_PER_CLASS, MIN_TRAINING_ROWS, MIN_LATE_ROWS_FOR_DURATION


def _coverage_status(ready, available):
    if ready:
        return "ready"
    if available:
        return "limited"
    return "blocked"


def build_agent_data_readiness(today=None):
    """Summarize persisted evidence and known data gaps without inventing values."""
    today = today or timezone.localdate()
    history_start = today - timedelta(days=LOOKBACK_DAYS - 1)

    suppliers = Supplier.objects.count()
    materials = Material.objects.count()
    warehouses = Warehouse.objects.count()
    inventory_records = Inventory.objects.count()
    movements = InventoryMovement.objects.count()
    purchase_orders = PurchaseOrder.objects.count()
    purchase_order_lines = PurchaseOrderLine.objects.count()
    shipments = Shipment.objects.count()
    disruptions = Disruption.objects.count()
    now = timezone.now()
    qualified_supplier_material_pairs = SupplierMaterial.objects.filter(active=True, compatible=True).count()
    verified_supplier_material_pairs = SupplierMaterial.objects.filter(
        active=True, compatible=True, verified_at__isnull=False, verified_at__lte=now,
    ).filter(Q(effective_from__isnull=True) | Q(effective_from__lte=today)).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gte=today)
    ).count()
    current_supplier_capacity_records = SupplierCapacity.objects.filter(
        available_quantity__isnull=False, verified_at__isnull=False, verified_at__lte=now,
    ).filter(Q(effective_at__isnull=True) | Q(effective_at__lte=now)).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gte=now)
    ).count()
    current_supplier_quotes = SupplierQuote.objects.filter(
        verified_at__isnull=False, verified_at__lte=now, quoted_at__lte=now,
    ).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=now)).count()
    current_supplier_contracts = SupplierContract.objects.filter(
        active=True, verified_at__isnull=False, verified_at__lte=now,
    ).filter(Q(valid_from__isnull=True) | Q(valid_from__lte=today)).filter(
        Q(valid_until__isnull=True) | Q(valid_until__gte=today)
    ).count()
    shipment_allocations = ShipmentLine.objects.count()
    shipment_milestones = ShipmentMilestone.objects.count()
    shipment_quality_records = ShipmentQualityRecord.objects.count()
    warehouse_capacity_records = WarehouseCapacity.objects.count()
    carriers = Carrier.objects.count()
    distribution_destinations = DistributionDestination.objects.count()
    normalized_locations = SupplyChainLocation.objects.count()

    issue_profiles = InventoryMovement.objects.filter(
        movement_type="issue",
        occurred_at__gte=history_start,
        occurred_at__lte=today,
    ).values("inventory__material_id").annotate(
        issue_days=Count("occurred_at", distinct=True),
        first_issue=Min("occurred_at"),
    )
    forecast_ready_materials = 0
    materials_with_history = 0
    for row in issue_profiles:
        coverage_days = (today - row["first_issue"]).days + 1
        issue_days = row["issue_days"]
        materials_with_history += 1
        if coverage_days >= MIN_HISTORY_DAYS and issue_days >= MIN_ISSUE_DAYS:
            forecast_ready_materials += 1

    warehouse_issue_profiles = InventoryMovement.objects.filter(
        movement_type="issue",
        occurred_at__gte=history_start,
        occurred_at__lte=today,
        inventory__warehouse__isnull=False,
    ).values("inventory__material_id", "inventory__warehouse_id").annotate(
        issue_days=Count("occurred_at", distinct=True),
        first_issue=Min("occurred_at"),
    )
    warehouse_history_scopes = 0
    warehouse_ready_scopes = 0
    for row in warehouse_issue_profiles:
        warehouse_history_scopes += 1
        coverage_days = (today - row["first_issue"]).days + 1
        if coverage_days >= MIN_HISTORY_DAYS and row["issue_days"] >= MIN_ISSUE_DAYS:
            warehouse_ready_scopes += 1
    warehouse_inventory_scopes = set(Inventory.objects.filter(
        warehouse__isnull=False,
    ).values_list("material_id", "warehouse_id"))
    warehouse_inventory_scopes.update(InventoryMovement.objects.filter(
        movement_type="issue",
        occurred_at__gte=history_start,
        occurred_at__lte=today,
        inventory__warehouse__isnull=False,
    ).values_list("inventory__material_id", "inventory__warehouse_id").distinct())

    verified = list(Shipment.objects.filter(
        delivery_outcome_verified=True,
        status="delivered",
        eta__isnull=False,
        actual_delivery_date__isnull=False,
    ).select_related("purchase_order").order_by("actual_delivery_date", "eta", "reference"))
    eligible_verified = []
    inconsistent_verified = 0
    for shipment in verified:
        order = shipment.purchase_order
        order_date = order.ordered_at or (order.created_at.date() if order.created_at else shipment.created_at.date())
        if shipment.eta < order_date or shipment.actual_delivery_date < order_date:
            inconsistent_verified += 1
            continue
        eligible_verified.append(shipment)
    late_deliveries = sum(item.actual_delivery_date > item.eta for item in eligible_verified)
    on_time_deliveries = len(eligible_verified) - late_deliveries
    shipment_model_ready = (
        len(eligible_verified) >= MIN_TRAINING_ROWS
        and late_deliveries >= MIN_ROWS_PER_CLASS
        and on_time_deliveries >= MIN_ROWS_PER_CLASS
    )

    supplier_ids_with_history = {item.purchase_order.supplier_id for item in eligible_verified}
    material_supplier_count = Material.objects.filter(preferred_supplier__isnull=False).count()
    materials_without_preferred_supplier = materials - material_supplier_count
    open_purchase_orders = PurchaseOrder.objects.filter(
        status__in=("approved", "in_transit", "delayed")
    ).count()
    active_shipments = Shipment.objects.filter(
        status__in=("planned", "in_transit", "delayed", "at_risk")
    )

    source_tracked_models = (
        Supplier, Material, Warehouse, Inventory, InventoryMovement,
        PurchaseOrder, Shipment, Disruption, SupplyChainLocation, SupplierMaterial,
        SupplierCapacity, SupplierQuote, SupplierContract, WarehouseCapacity,
        DistributionDestination, Carrier, ShipmentLine, ShipmentMilestone, ShipmentQualityRecord,
    )
    source_tracked_total = sum(model.objects.count() for model in source_tracked_models)
    records_with_source = sum(
        model.objects.exclude(source_name="").count() for model in source_tracked_models
    )

    feed = ExternalFeed.objects.filter(key=FEED_KEY).first()
    active_feed_events = 0
    # Expired-event filtering is datetime-based; retain alerts without an expiry.
    if feed:
        active_feed_events = ExternalFeedEvent.objects.filter(
            feed=feed,
            lifecycle="active",
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gte=now)).count()

    supplier_coordinates = Supplier.objects.filter(
        Q(latitude__isnull=False, longitude__isnull=False)
        | Q(location_record__latitude__isnull=False, location_record__longitude__isnull=False)
    ).count()
    warehouse_coordinates = Warehouse.objects.filter(
        Q(latitude__isnull=False, longitude__isnull=False)
        | Q(location_record__latitude__isnull=False, location_record__longitude__isnull=False)
    ).count()
    shipment_origins_with_coordinates = (
        Q(origin_latitude__isnull=False, origin_longitude__isnull=False)
        | Q(origin_warehouse__latitude__isnull=False, origin_warehouse__longitude__isnull=False)
        | Q(origin_warehouse__location_record__latitude__isnull=False,
            origin_warehouse__location_record__longitude__isnull=False)
    )
    shipment_destinations_with_coordinates = (
        Q(destination_latitude__isnull=False, destination_longitude__isnull=False)
        | Q(destination_warehouse__latitude__isnull=False, destination_warehouse__longitude__isnull=False)
        | Q(destination_warehouse__location_record__latitude__isnull=False,
            destination_warehouse__location_record__longitude__isnull=False)
        | Q(destination_record__location_record__latitude__isnull=False,
            destination_record__location_record__longitude__isnull=False)
    )
    shipment_endpoint_pairs = Shipment.objects.filter(
        shipment_origins_with_coordinates & shipment_destinations_with_coordinates
    ).count()
    shipments_with_route_geometry = Shipment.objects.exclude(route_geometry__isnull=True).count()
    source_attributed_route_geometry = Shipment.objects.exclude(route_geometry__isnull=True).exclude(
        route_geometry_source=""
    ).count()
    active_disruptions = Disruption.objects.exclude(status="resolved").count()
    materials_with_inventory = Inventory.objects.values("material_id").distinct().count()

    forecast_ready = materials > 0 and forecast_ready_materials == materials
    risk_model_ready = shipment_model_ready
    gdacs_ready = bool(feed and feed.status == "ok")
    supplier_available = suppliers > 0
    logistics_available = shipments > 0
    procurement_available = open_purchase_orders > 0
    provider = provider_readiness()
    agent_runtime_configured = provider["status"] == "configured"

    return {
        "generated_at": timezone.now(),
        "as_of_date": today,
        "scope": "Counts and coverage are computed from current ARES PostgreSQL records; they do not certify external truth.",
        "entities": {
            "suppliers": suppliers,
            "materials": materials,
            "warehouses": warehouses,
            "inventory_records": inventory_records,
            "inventory_movements": movements,
            "purchase_orders": purchase_orders,
            "purchase_order_lines": purchase_order_lines,
            "shipments": shipments,
            "shipment_allocations": shipment_allocations,
            "shipment_milestones": shipment_milestones,
            "shipment_quality_records": shipment_quality_records,
            "carriers": carriers,
            "distribution_destinations": distribution_destinations,
            "normalized_locations": normalized_locations,
            "supplier_material_qualifications": qualified_supplier_material_pairs,
            "supplier_capacity_records": SupplierCapacity.objects.count(),
            "supplier_quotes": SupplierQuote.objects.count(),
            "supplier_contracts": SupplierContract.objects.count(),
            "warehouse_capacity_records": warehouse_capacity_records,
            "disruptions": disruptions,
        },
        "capabilities": {
            "deterministic_risk_assessment": {
                "status": "ready" if active_disruptions else "limited",
                "implementation": "available",
                "evidence": {"open_disruptions": active_disruptions, "all_disruptions": disruptions},
                "limitations": ["Rule-based scores are advisory and use only recorded evidence."],
            },
            "demand_forecasting": {
                "status": _coverage_status(forecast_ready, forecast_ready_materials > 0),
                "implementation": "experimental_model_available",
                "evidence": {
                    "materials_total": materials,
                    "materials_with_issue_history": materials_with_history,
                    "materials_meeting_history_threshold": forecast_ready_materials,
                    "warehouse_material_scopes_total": len(warehouse_inventory_scopes),
                    "warehouse_scopes_with_issue_history": warehouse_history_scopes,
                    "warehouse_scopes_meeting_history_threshold": warehouse_ready_scopes,
                    "minimum_history_days": MIN_HISTORY_DAYS,
                    "minimum_distinct_issue_days": MIN_ISSUE_DAYS,
                    "lookback_days": LOOKBACK_DAYS,
                    "issue_movements_in_lookback": InventoryMovement.objects.filter(
                        movement_type="issue", occurred_at__gte=history_start, occurred_at__lte=today
                    ).count(),
                },
                "limitations": ["Forecasts are withheld per material until both history thresholds are met; no accuracy claim is made."],
            },
            "shipment_delay_prediction": {
                "status": "ready" if risk_model_ready else "limited" if eligible_verified else "blocked",
                "implementation": "experimental_model_available",
                "evidence": {
                    "verified_eligible_deliveries": len(eligible_verified),
                    "late_deliveries": late_deliveries,
                    "on_time_deliveries": on_time_deliveries,
                    "inconsistent_verified_records_excluded": inconsistent_verified,
                    "minimum_total": MIN_TRAINING_ROWS,
                    "minimum_per_class": MIN_ROWS_PER_CLASS,
                    "duration_model_minimum_late_deliveries": MIN_LATE_ROWS_FOR_DURATION,
                    "duration_model_ready": late_deliveries >= MIN_LATE_ROWS_FOR_DURATION,
                },
                "limitations": ["Only approver-verified delivered outcomes count; probabilities are experimental and not independently calibrated."],
            },
            "supplier_intelligence": {
                "status": "limited" if supplier_available else "blocked",
                "implementation": "qualification_capacity_quote_contract_models_and_evaluation_api_available",
                "evidence": {
                    "suppliers": suppliers,
                    "suppliers_with_verified_delivery_history": len(supplier_ids_with_history),
                    "materials_with_preferred_supplier": material_supplier_count,
                    "materials_without_preferred_supplier": materials_without_preferred_supplier,
                    "qualified_supplier_material_pairs": qualified_supplier_material_pairs,
                    "verified_current_supplier_material_pairs": verified_supplier_material_pairs,
                    "supplier_capacity_records": SupplierCapacity.objects.count(),
                    "current_verified_supplier_capacity_records": current_supplier_capacity_records,
                    "supplier_quote_records": SupplierQuote.objects.count(),
                    "current_verified_supplier_quotes": current_supplier_quotes,
                    "supplier_contract_records": SupplierContract.objects.count(),
                    "current_verified_active_contracts": current_supplier_contracts,
                    "evaluation_api_available": True,
                },
                "limitations": [
                    "Capacity, quotes, contracts, and compatibility count as confirmed only when current and explicitly approver-verified.",
                    "Alternative rankings are advisory and do not create, approve, or execute procurement orders.",
                    "The current AI supplier specialist still reads its existing supplier/history tools; it is not yet wired to the new evaluation API.",
                ],
            },
            "inventory_intelligence": {
                "status": "ready" if inventory_records and materials > 0 and materials_with_inventory == materials and forecast_ready_materials == materials else "limited" if inventory_records else "blocked",
                "implementation": "current_balances_available_forecasts_data_dependent",
                "evidence": {
                    "inventory_records": inventory_records,
                    "materials_with_inventory": materials_with_inventory,
                    "materials_with_forecast_history": materials_with_history,
                    "materials_with_forecast_ready_history": forecast_ready_materials,
                    "dated_issue_history_window_start": history_start,
                },
                "limitations": ["A current stock balance alone does not establish historical demand."],
            },
            "logistics_intelligence": {
                "status": "limited" if logistics_available else "blocked",
                "implementation": "shipment_records_available_route_optimization_unavailable",
                "evidence": {
                    "shipments": shipments,
                    "active_shipments": active_shipments.count(),
                    "active_shipments_with_eta": active_shipments.filter(eta__isnull=False).count(),
                    "shipments_with_both_endpoint_coordinates": shipment_endpoint_pairs,
                    "shipments_with_recorded_route_geometry": shipments_with_route_geometry,
                    "shipments_with_source_attributed_route_geometry": source_attributed_route_geometry,
                    "route_alternatives_available": False,
                },
                "limitations": ["Route geometry is optional, source-attributed operator data; no external route validation/provider, live carrier tracking, live traffic, or route-alternative provider is available."],
            },
            "procurement_intelligence": {
                "status": "limited" if procurement_available else "blocked",
                "implementation": "purchase_order_records_available",
                "evidence": {
                    "purchase_orders": purchase_orders,
                    "active_purchase_orders": open_purchase_orders,
                    "purchase_order_lines": purchase_order_lines,
                    "materials_without_preferred_supplier": materials_without_preferred_supplier,
                    "current_verified_supplier_quotes": current_supplier_quotes,
                },
                "limitations": ["Historical PO prices remain historical; only verified current supplier quote or contract records represent current pricing, and no currency conversion is applied."],
            },
            "disaster_intelligence": {
                "status": "ready" if gdacs_ready else "limited" if feed else "blocked",
                "implementation": "gdacs_connector_available",
                "evidence": {
                    "feed_status": feed.status if feed else "never",
                    "last_success_at": feed.last_success_at if feed else None,
                    "active_feed_events": active_feed_events,
                    "disruptions": disruptions,
                    "suppliers_with_coordinates": supplier_coordinates,
                    "warehouses_with_coordinates": warehouse_coordinates,
                },
                "limitations": ["A GDACS alert or geographic proximity is contextual evidence and does not prove operational impact."],
            },
            "agent_runtime": {
                "status": "configured" if agent_runtime_configured else "unavailable",
                "implementation": "bounded_agent_runtime_with_sequential_coordinator",
                "evidence": {
                    "provider": provider["provider"],
                    "model": provider["model"],
                    "missing_configuration": provider["missing_configuration"],
                },
                "limitations": [
                    "Configuration status does not verify provider network reachability." if agent_runtime_configured else "The runtime will not execute until provider configuration and external-processing opt-in are complete.",
                    "Coordinator specialists run sequentially and remain advisory; route planning, supplier-alternative optimization, and write actions are not available in this runtime.",
                ],
            },
        },
        "data_quality": {
            "records_with_source_provenance": records_with_source,
            "source_tracked_records": source_tracked_total,
            "records_without_source_provenance": source_tracked_total - records_with_source,
            "materials_without_preferred_supplier": materials_without_preferred_supplier,
            "inventory_records_without_warehouse": Inventory.objects.filter(warehouse__isnull=True).count(),
            "shipments_without_eta": Shipment.objects.filter(eta__isnull=True).count(),
            "shipments_without_complete_endpoints": shipments - shipment_endpoint_pairs,
            "open_disruptions_without_linked_supplier_or_shipment": Disruption.objects.exclude(status="resolved").filter(
                affected_supplier__isnull=True, affected_shipment__isnull=True
            ).count(),
        },
        "source_freshness": [{
            "key": FEED_KEY,
            "name": feed.name if feed else "GDACS recent disasters",
            "status": feed.status if feed else "never",
            "enabled": feed.enabled if feed else False,
            "last_attempt_at": feed.last_attempt_at if feed else None,
            "last_success_at": feed.last_success_at if feed else None,
            "consecutive_failures": feed.consecutive_failures if feed else 0,
            "events_seen_last_sync": feed.events_seen if feed else 0,
        }],
        "data_model_gaps": [
            "The AI supplier specialist does not yet call the alternative evaluation API or inspect capacity, quote, and contract records.",
            "Shipment routes may be recorded with source attribution, but there is no external route validation/provider, live carrier tracking, or live traffic feed.",
            "Customer/order demand and production schedules are not represented as dedicated entities.",
            "Only approver-verified shipment outcomes and dated inventory issue movements are eligible training evidence.",
        ],
    }
