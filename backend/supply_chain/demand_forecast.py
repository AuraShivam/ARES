"""Material and warehouse demand forecasts with deterministic stock projections."""

import math
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
from django.db.models import Sum
from django.utils import timezone
from sklearn.ensemble import RandomForestRegressor

from .models import (
    Disruption,
    Inventory,
    InventoryMovement,
    Material,
    PredictiveEvaluationRun,
    PurchaseOrder,
    PurchaseOrderLine,
    ShipmentLine,
    Warehouse,
)


MODEL_VERSION = "ARES material demand forecast v2"
HORIZONS = (7, 30, 90)
LOOKBACK_DAYS = 180
MIN_HISTORY_DAYS = 60
MIN_ISSUE_DAYS = 10
LAG_DAYS = 28
ACTIVE_PO_STATUSES = ("approved", "in_transit", "delayed")
ACTIVE_SHIPMENT_STATUSES = ("planned", "in_transit", "delayed", "at_risk")


def _features(values, index, weekday):
    recent_7 = values[max(0, index - 7):index]
    recent_28 = values[max(0, index - LAG_DAYS):index]
    return [
        float(values[index - 1]),
        float(values[index - 7]),
        float(values[index - 14]),
        float(values[index - 28]),
        float(np.mean(recent_7)),
        float(np.mean(recent_28)),
        float(np.std(recent_28)),
        math.sin(2 * math.pi * weekday / 7),
        math.cos(2 * math.pi * weekday / 7),
    ]


def _series_for_material(history, today, lookback_days=LOOKBACK_DAYS):
    if not history:
        return None, None, 0
    first_day = min(row["occurred_at"] for row in history)
    start = max(first_day, today - timedelta(days=lookback_days - 1))
    index = pd.date_range(start=start, end=today, freq="D")
    daily = pd.Series(0.0, index=index)
    observed_days = set()
    for row in history:
        day = row["occurred_at"]
        if start <= day <= today:
            daily.loc[pd.Timestamp(day)] += abs(float(row["quantity"]))
            observed_days.add(day)
    return daily, start, len(observed_days)


def _fit_and_forecast(daily, include_tree_spread=False):
    """Fit the retained RF model; optional tree spread is explicitly uncalibrated."""
    values = daily.to_numpy(dtype=float)
    features, targets = [], []
    for index in range(LAG_DAYS, len(values)):
        features.append(_features(values, index, daily.index[index].weekday()))
        targets.append(values[index])
    if len(features) < 24:
        return None
    model = RandomForestRegressor(
        n_estimators=100,
        min_samples_leaf=2,
        max_features=0.8,
        random_state=42,
        n_jobs=1,
    )
    model.fit(features, targets)
    rolling = list(values)
    future = []
    lower = []
    upper = []
    next_day = daily.index[-1] + pd.Timedelta(days=1)
    for offset in range(90):
        index = len(rolling)
        day = next_day + pd.Timedelta(days=offset)
        row = _features(np.asarray(rolling), index, day.weekday())
        estimate = max(0.0, float(model.predict([row])[0]))
        future.append(estimate)
        if include_tree_spread:
            tree_values = np.asarray([tree.predict([row])[0] for tree in model.estimators_], dtype=float)
            lower.append(max(0.0, float(np.quantile(tree_values, 0.10))))
            upper.append(max(estimate, float(np.quantile(tree_values, 0.90))))
        rolling.append(estimate)
    if include_tree_spread:
        return {"mean": future, "tree_spread_lower": lower, "tree_spread_upper": upper}
    return future


def _open_inbound_by_material(today, material_ids):
    """Network-level open PO quantities with known dates; no warehouse is inferred."""
    inbound = defaultdict(lambda: defaultdict(float))
    orders = (
        PurchaseOrder.objects.filter(status__in=ACTIVE_PO_STATUSES, expected_date__isnull=False)
        .prefetch_related("lines")
        .order_by("expected_date", "number")
    )
    material_ids = set(material_ids)
    for order in orders:
        arrival = max(today, order.expected_date)
        lines = list(order.lines.all())
        if lines:
            for line in lines:
                remaining = max(Decimal("0"), line.quantity - line.received_quantity)
                if line.material_id in material_ids and remaining > 0:
                    inbound[line.material_id][arrival] += float(remaining)
        elif order.material_id in material_ids and order.quantity > 0:
            inbound[order.material_id][arrival] += float(order.quantity)
    return inbound


def _warehouse_inbound_by_material(today, material_ids, warehouse_id):
    """Only count future stock assigned by shipment allocation and explicit destination."""
    material_ids = set(material_ids)
    inbound = defaultdict(lambda: defaultdict(float))
    assigned_by_line = defaultdict(Decimal)
    allocation_rows = list(
        ShipmentLine.objects.filter(
            purchase_order_line__material_id__in=material_ids,
            purchase_order_line__purchase_order__status__in=ACTIVE_PO_STATUSES,
            shipment__destination_warehouse_id=warehouse_id,
            shipment__status__in=ACTIVE_SHIPMENT_STATUSES,
        ).select_related("shipment", "purchase_order_line__purchase_order")
        .order_by("shipment__eta", "created_at", "id")
    )
    for allocation in allocation_rows:
        order_line = allocation.purchase_order_line
        outstanding = max(Decimal("0"), order_line.quantity - order_line.received_quantity)
        remaining = max(Decimal("0"), outstanding - assigned_by_line[order_line.pk])
        allocated = min(allocation.quantity, remaining)
        if allocated <= 0:
            continue
        arrival = allocation.shipment.eta or order_line.purchase_order.expected_date
        if arrival is None:
            continue
        inbound[order_line.material_id][max(today, arrival)] += float(allocated)
        assigned_by_line[order_line.pk] += allocated

    unmapped = defaultdict(int)
    order_lines = PurchaseOrderLine.objects.filter(
        material_id__in=material_ids,
        purchase_order__status__in=ACTIVE_PO_STATUSES,
    ).select_related("purchase_order")
    for line in order_lines:
        outstanding = max(Decimal("0"), line.quantity - line.received_quantity)
        if outstanding > assigned_by_line[line.pk]:
            unmapped[line.material_id] += 1
    return inbound, unmapped


def _observed_receipt_lead_times(today):
    receipt_rows = (
        InventoryMovement.objects.filter(
            movement_type="receipt",
            occurred_at__lte=today,
            purchase_order__isnull=False,
        )
        .select_related("inventory__material", "purchase_order__supplier")
        .order_by("occurred_at")
    )
    lead_times = defaultdict(dict)
    for movement in receipt_rows:
        order = movement.purchase_order
        ordered_at = order.ordered_at or order.created_at.date()
        elapsed_days = (movement.occurred_at - ordered_at).days
        if elapsed_days < 1:
            continue
        material_id = movement.inventory.material_id
        previous = lead_times[material_id].get(order.pk)
        if previous is None or movement.occurred_at < previous[1]:
            lead_times[material_id][order.pk] = (elapsed_days, movement.occurred_at, order.supplier_id)
    return lead_times


def _inventory_projection(on_hand, forecast, inbound, today, horizon, reorder_point, safety_stock):
    balance = float(on_hand)
    rows = []
    stockout = {"date": None, "days": None}
    for index in range(min(horizon, len(forecast["mean"]))):
        day = today + timedelta(days=index + 1)
        opening = balance
        receipts = float(inbound.get(day, 0.0))
        demand = float(forecast["mean"][index])
        balance = opening + receipts - demand
        if balance <= 0 and stockout["days"] is None:
            stockout = {"date": day.isoformat(), "days": index + 1}
        rows.append({
            "date": day.isoformat(),
            "opening_inventory": round(opening, 2),
            "confirmed_expected_receipts": round(receipts, 2),
            "forecast_consumption": round(demand, 2),
            "projected_closing_inventory": round(balance, 2),
            "reorder_point": round(float(reorder_point), 2),
            "safety_stock": round(float(safety_stock), 2),
            "tree_spread_consumption_low": round(float(forecast["tree_spread_lower"][index]), 2),
            "tree_spread_consumption_high": round(float(forecast["tree_spread_upper"][index]), 2),
        })
    return rows, stockout


def _latest_evaluation_summary():
    run = PredictiveEvaluationRun.objects.filter(
        model_type="material_demand", model_version=MODEL_VERSION,
    ).first()
    if run is None:
        return None
    return {
        "status": run.status,
        "model_version": run.model_version,
        "as_of_date": run.as_of_date.isoformat(),
        "created_at": run.created_at.isoformat(),
        "sample_count": run.sample_count,
        "readiness": run.metrics.get("readiness", {}),
        "scope_metrics": run.metrics.get("scope_metrics", {}),
        "horizons": run.metrics.get("horizons", {}),
        "parameters": run.parameters,
        "error_message": run.error_message or None,
    }


def demand_forecast_report(
    today=None,
    warehouse_id=None,
    material_id=None,
    horizon=90,
    include_projection=False,
):
    """Return network or warehouse forecasts; only explicitly linked receipts enter local projections."""
    today = today or timezone.localdate()
    history_start = today - timedelta(days=LOOKBACK_DAYS - 1)
    movements = InventoryMovement.objects.filter(
        movement_type="issue",
        occurred_at__gte=history_start,
        occurred_at__lte=today,
    )
    if warehouse_id:
        movements = movements.filter(inventory__warehouse_id=warehouse_id)
    issue_rows = list(
        movements.values("inventory__material_id", "occurred_at")
        .annotate(quantity=Sum("quantity_delta"))
        .order_by("inventory__material_id", "occurred_at")
    )
    history = defaultdict(list)
    for row in issue_rows:
        history[row["inventory__material_id"]].append({
            "occurred_at": row["occurred_at"],
            "quantity": row["quantity"],
        })

    inventory_query = Inventory.objects.all()
    if warehouse_id:
        inventory_query = inventory_query.filter(warehouse_id=warehouse_id)
    balances = defaultdict(float)
    reorder_points = defaultdict(float)
    balance_counts = defaultdict(int)
    for row in inventory_query.values("material_id", "quantity", "reorder_point"):
        balances[row["material_id"]] += float(row["quantity"])
        reorder_points[row["material_id"]] += float(row["reorder_point"])
        balance_counts[row["material_id"]] += 1

    materials_query = Material.objects.select_related("preferred_supplier").all()
    if material_id:
        materials_query = materials_query.filter(pk=material_id)
    materials = list(materials_query)
    material_ids = [material.pk for material in materials]
    if warehouse_id:
        inbound_by_material, unmapped_inbound = _warehouse_inbound_by_material(today, material_ids, warehouse_id)
        warehouse = Warehouse.objects.get(pk=warehouse_id)
        scope = {"type": "warehouse", "warehouse_id": str(warehouse.pk), "warehouse_name": warehouse.name}
    else:
        inbound_by_material = _open_inbound_by_material(today, material_ids)
        unmapped_inbound = defaultdict(int)
        scope = {"type": "network", "warehouse_id": None, "warehouse_name": None}

    active_disruption_suppliers = set(
        Disruption.objects.filter(
            status__in=("open", "review", "mitigating"),
            affected_supplier_id__isnull=False,
        ).values_list("affected_supplier_id", flat=True)
    )
    receipt_lead_times = _observed_receipt_lead_times(today)
    historical_start = today - timedelta(days=29)

    results = []
    for material in materials:
        rows = history.get(material.pk, [])
        daily, start, issue_days = _series_for_material(rows, today)
        coverage_days = (today - start).days + 1 if start else 0
        ready = bool(daily is not None and coverage_days >= MIN_HISTORY_DAYS and issue_days >= MIN_ISSUE_DAYS)
        forecast = _fit_and_forecast(daily, include_tree_spread=True) if ready else None
        ready = ready and forecast is not None
        on_hand = balances[material.pk]
        reorder_point = reorder_points[material.pk]
        observed = [
            row for row in receipt_lead_times.get(material.pk, {}).values()
            if material.preferred_supplier_id and row[2] == material.preferred_supplier_id
        ]
        observed.sort(key=lambda row: row[1], reverse=True)
        if len(observed) >= 3:
            recent_receipts = observed[:6]
            lead_time = max(1, min(365, round(sum(row[0] for row in recent_receipts) / len(recent_receipts))))
            lead_time_basis = f"average of {len(recent_receipts)} linked receipt records"
        elif material.preferred_supplier_id:
            lead_time = material.preferred_supplier.lead_time_days
            lead_time_basis = "preferred supplier profile"
        else:
            lead_time = 14
            lead_time_basis = "14-day planning default; no preferred supplier"

        inbound = inbound_by_material.get(material.pk, {})
        inbound_within_lead = sum(quantity for day, quantity in inbound.items() if day <= today + timedelta(days=lead_time))
        if ready:
            history_values = daily.to_numpy(dtype=float)
            demand_std = float(np.std(history_values[-min(len(history_values), 90):]))
            lead_forecast = sum(forecast["mean"][:lead_time])
            if lead_time > len(forecast["mean"]):
                lead_forecast += (lead_time - len(forecast["mean"])) * float(np.mean(forecast["mean"][-28:]))
            safety_stock = 1.65 * demand_std * math.sqrt(lead_time)
            reorder_quantity = max(0, math.ceil(lead_forecast + safety_stock - on_hand - inbound_within_lead))
            horizon_totals = {str(days): round(sum(forecast["mean"][:days]), 2) for days in HORIZONS}
            confidence = "high" if coverage_days >= 150 and issue_days >= 30 else "moderate"
            recent_issue_days = sum(1 for row in rows if row["occurred_at"] >= today - timedelta(days=89))
            possible_idle = bool(on_hand > 0 and coverage_days >= 90 and recent_issue_days == 0)
            projection_daily, stockout = _inventory_projection(
                on_hand, forecast, inbound, today, 90, reorder_point, safety_stock,
            )
            recommendation = "No additional order is indicated by the forecast and known incoming supply."
            if reorder_quantity:
                recommendation = f"Review a reorder of {reorder_quantity:g} {material.unit} to cover estimated lead-time demand and safety stock."
            if stockout["days"] is not None and stockout["days"] <= lead_time:
                recommendation = f"Urgent review: projected stockout in {stockout['days']} days is earlier than the {lead_time}-day supplier lead time."
            linked_disruption = bool(material.preferred_supplier_id in active_disruption_suppliers)
            if linked_disruption:
                recommendation += " An open disruption is linked to the preferred supplier; review this material in the disruption workflow."
            readiness_message = "Forecast uses dated issue movements and assumes the supplied history is complete."
            warnings = ["Model spread is the 10th–90th percentile across random-forest trees; it is not a calibrated prediction interval."]
            if warehouse_id and unmapped_inbound.get(material.pk, 0):
                warnings.append(
                    f"{unmapped_inbound[material.pk]} open purchase-order line(s) lack a dated shipment allocation to this warehouse and are excluded from local receipts."
                )
            if not balance_counts[material.pk]:
                warnings.append("No current inventory balance is linked to this warehouse; on-hand stock is treated as zero.")
        else:
            horizon_totals = {str(days): None for days in HORIZONS}
            confidence = "unavailable"
            possible_idle = None
            reorder_quantity = None
            safety_stock = None
            stockout = {"date": None, "days": None}
            projection_daily = []
            recommendation = "Import dated issue movements with at least 60 days of coverage and 10 distinct consumption days to enable forecasting."
            linked_disruption = bool(material.preferred_supplier_id in active_disruption_suppliers)
            if linked_disruption:
                recommendation += " An open disruption is linked to the preferred supplier; review this material in the disruption workflow."
            if daily is None:
                readiness_message = "No dated issue movements are available for this material and scope. Current stock alone cannot support demand forecasting."
            elif coverage_days < MIN_HISTORY_DAYS:
                readiness_message = f"Only {coverage_days} days of issue history are available; at least {MIN_HISTORY_DAYS} days are required."
            elif issue_days < MIN_ISSUE_DAYS:
                readiness_message = f"Only {issue_days} distinct consumption days are available; at least {MIN_ISSUE_DAYS} are required."
            else:
                readiness_message = "The available history did not produce a usable model forecast."
            warnings = [readiness_message]
            if warehouse_id and unmapped_inbound.get(material.pk, 0):
                warnings.append(
                    f"{unmapped_inbound[material.pk]} open purchase-order line(s) lack a dated shipment allocation to this warehouse and are excluded from local receipts."
                )

        historical_daily = []
        if include_projection and daily is not None:
            history_dates = pd.date_range(start=max(daily.index[0], pd.Timestamp(historical_start)), end=pd.Timestamp(today), freq="D")
            for day in history_dates:
                historical_daily.append({"date": day.date().isoformat(), "actual_consumption": round(float(daily.loc[day]), 2)})
        forecast_daily = []
        if include_projection and ready:
            for index in range(min(horizon, len(forecast["mean"]))):
                forecast_date = today + timedelta(days=index + 1)
                forecast_daily.append({
                    "date": forecast_date.isoformat(),
                    "forecast_consumption": round(float(forecast["mean"][index]), 2),
                    "tree_spread_low": round(float(forecast["tree_spread_lower"][index]), 2),
                    "tree_spread_high": round(float(forecast["tree_spread_upper"][index]), 2),
                })
        daily_projection = projection_daily[:horizon] if include_projection and ready else []

        results.append({
            **scope,
            "material_id": str(material.pk),
            "material_sku": material.sku,
            "material_name": material.name,
            "unit": material.unit,
            "criticality": material.criticality,
            "on_hand": round(on_hand, 2),
            "inventory_balance_count": balance_counts[material.pk],
            "reorder_point": round(reorder_point, 2),
            "below_reorder_point": on_hand <= reorder_point,
            "lead_time_days": lead_time,
            "lead_time_basis": lead_time_basis,
            "linked_receipt_orders": len(observed),
            "preferred_supplier": material.preferred_supplier.name if material.preferred_supplier_id else None,
            "history_coverage_days": coverage_days,
            "consumption_days": issue_days,
            "last_issue_date": max((row["occurred_at"] for row in rows), default=None).isoformat() if rows else None,
            "forecast_available": ready,
            "readiness_message": readiness_message,
            "data_quality_warnings": warnings,
            "model_confidence": confidence,
            "forecast_units": horizon_totals,
            "stockout_date": stockout["date"],
            "days_until_stockout": stockout["days"],
            "recommended_reorder_quantity": reorder_quantity,
            "safety_stock_units": round(safety_stock, 2) if safety_stock is not None else None,
            "possible_idle_inventory": possible_idle,
            "linked_supplier_disruption": linked_disruption,
            "recommendation": recommendation,
            "forecast_uncertainty": {
                "method": "random-forest tree spread",
                "calibrated": False,
                "warning": "Tree spread is an ensemble disagreement signal, not a calibrated demand prediction interval.",
            } if ready else {"method": None, "calibrated": False, "warning": readiness_message},
            "historical_daily": historical_daily,
            "forecast_daily": forecast_daily,
            "inventory_projection_daily": daily_projection,
        })

    warehouses = list(Warehouse.objects.order_by("name").values("id", "code", "name", "active"))
    material_options = list(Material.objects.order_by("sku").values("id", "sku", "name"))
    ready_count = sum(1 for item in results if item["forecast_available"])
    return {
        "model_version": MODEL_VERSION,
        "generated_at": timezone.now().isoformat(),
        "as_of_date": today.isoformat(),
        "scope": scope,
        "selected_horizon_days": horizon,
        "projection_included": bool(include_projection),
        "horizons_days": list(HORIZONS),
        "materials_total": len(results),
        "materials_with_forecast": ready_count,
        "materials_without_sufficient_history": len(results) - ready_count,
        "minimum_history_days": MIN_HISTORY_DAYS,
        "minimum_consumption_days": MIN_ISSUE_DAYS,
        "method": "Per-scope random-forest regression over daily issue quantities, lagged usage, rolling averages, variability, and weekday; forecasts recurse over daily means. Network receipts use dated open POs. Warehouse receipts require an active shipment allocation with an explicit destination warehouse.",
        "limitations": "Confidence describes data coverage only. Random-forest tree spread is not calibrated and is not propagated through the point-estimate inventory projection. Forecasts assume dated issues are complete and representative; projections are deterministic advisory arithmetic and do not create purchase orders.",
        "latest_model_evaluation": _latest_evaluation_summary(),
        "filters": {"warehouses": warehouses, "materials": material_options},
        "materials": results,
    }
