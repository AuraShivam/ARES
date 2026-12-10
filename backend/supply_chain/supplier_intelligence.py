"""Evidence-backed supplier qualification and performance summaries."""

from datetime import date
from decimal import Decimal
from math import atan2, cos, radians, sin, sqrt

from django.db.models import Q
from django.utils import timezone

from .models import (
    Carrier,
    Disruption,
    Shipment,
    ShipmentQualityRecord,
    Supplier,
    SupplierCapacity,
    SupplierContract,
    SupplierMaterial,
    SupplierQuote,
    Warehouse,
)


def _decimal(value):
    return str(value) if value is not None else None


def _coords(record, fallback=None):
    if record is not None and record.latitude is not None and record.longitude is not None:
        return float(record.latitude), float(record.longitude)
    if fallback is not None and fallback.latitude is not None and fallback.longitude is not None:
        return float(fallback.latitude), float(fallback.longitude)
    return None


def _distance_km(origin, destination):
    """Return straight-line distance only; this is not a route or travel estimate."""
    if not origin or not destination:
        return None
    lat1, lon1, lat2, lon2 = map(radians, (*origin, *destination))
    delta_lat, delta_lon = lat2 - lat1, lon2 - lon1
    haversine = sin(delta_lat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(delta_lon / 2) ** 2
    return round(6371.0088 * 2 * atan2(sqrt(haversine), sqrt(1 - haversine)), 1)


def supplier_performance(supplier):
    """Calculate delivery and quality metrics only from explicitly verified records."""
    deliveries = list(
        Shipment.objects.filter(
            purchase_order__supplier=supplier,
            delivery_outcome_verified=True,
            actual_delivery_date__isnull=False,
            delivery_outcome_verified_at__lte=timezone.now(),
        ).values("eta", "actual_delivery_date")
    )
    classifiable = [row for row in deliveries if row["eta"] is not None]
    on_time = sum(row["actual_delivery_date"] <= row["eta"] for row in classifiable)
    delayed_rows = [row for row in classifiable if row["actual_delivery_date"] > row["eta"]]
    delay_days = [Decimal((row["actual_delivery_date"] - row["eta"]).days) for row in delayed_rows]

    quality = list(ShipmentQualityRecord.objects.filter(
        shipment_line__shipment__purchase_order__supplier=supplier
    ).values_list("inspected_quantity", "accepted_quantity", "rejected_quantity"))
    inspected = sum((row[0] for row in quality), Decimal("0"))
    accepted = sum((row[1] for row in quality), Decimal("0"))
    rejected = sum((row[2] for row in quality), Decimal("0"))
    acceptance_rate = (accepted * 100 / inspected).quantize(Decimal("0.1")) if inspected else None

    return {
        "supplier_id": str(supplier.pk),
        "supplier_code": supplier.code,
        "source": "ARES records marked as verified; not an external rating",
        "total_verified_deliveries": len(deliveries),
        "deliveries_with_promised_date": len(classifiable),
        "on_time_deliveries": on_time,
        "delayed_deliveries": len(delayed_rows),
        "on_time_rate_percent": _decimal((Decimal(on_time) * 100 / len(classifiable)).quantize(Decimal("0.1"))) if classifiable else None,
        "average_delay_days": _decimal((sum(delay_days, Decimal("0")) / len(delay_days)).quantize(Decimal("0.1"))) if delay_days else None,
        "quality_inspected_quantity": _decimal(inspected),
        "quality_accepted_quantity": _decimal(accepted),
        "quality_rejected_quantity": _decimal(rejected),
        "quality_acceptance_rate_percent": _decimal(acceptance_rate),
        "quality_status": "measured" if inspected else "no verified quality inspections recorded",
    }


def carrier_performance(carrier: Carrier):
    """Summarize verified delivery outcomes for shipments explicitly linked to a carrier."""
    shipments = list(Shipment.objects.filter(
        carrier_record=carrier,
        delivery_outcome_verified=True,
        actual_delivery_date__isnull=False,
        delivery_outcome_verified_at__lte=timezone.now(),
    ).prefetch_related("milestones"))
    classifiable = [shipment for shipment in shipments if shipment.eta]
    on_time = sum(shipment.actual_delivery_date <= shipment.eta for shipment in classifiable)
    delay_days = [
        Decimal((shipment.actual_delivery_date - shipment.eta).days)
        for shipment in classifiable if shipment.actual_delivery_date > shipment.eta
    ]
    transit_hours = []
    for shipment in shipments:
        milestones = list(shipment.milestones.all())
        departure = [item.occurred_at for item in milestones if item.event_type in {"dispatched", "picked_up"}]
        arrival = [item.occurred_at for item in milestones if item.event_type == "delivered"]
        if departure and arrival and max(arrival) >= min(departure):
            transit_hours.append(Decimal(str((max(arrival) - min(departure)).total_seconds() / 3600)))
    return {
        "carrier_id": str(carrier.pk),
        "carrier_name": carrier.name,
        "source": "ARES shipments explicitly linked to this carrier and marked as verified",
        "total_verified_deliveries": len(shipments),
        "deliveries_with_promised_date": len(classifiable),
        "on_time_deliveries": on_time,
        "delayed_deliveries": len(delay_days),
        "on_time_rate_percent": _decimal((Decimal(on_time) * 100 / len(classifiable)).quantize(Decimal("0.1"))) if classifiable else None,
        "average_delay_days": _decimal((sum(delay_days, Decimal("0")) / len(delay_days)).quantize(Decimal("0.1"))) if delay_days else None,
        "average_observed_transit_hours": _decimal((sum(transit_hours, Decimal("0")) / len(transit_hours)).quantize(Decimal("0.1"))) if transit_hours else None,
        "transit_time_source": "Verified shipment milestones" if transit_hours else "No complete dispatched/picked-up and delivered milestone pairs recorded",
    }


def evaluate_supplier_alternatives(*, material, quantity, warehouse=None, currency="USD"):
    """Rank qualified suppliers using transparent operational facts, never guessed capacity."""
    now = timezone.now()
    today = timezone.localdate()
    qualifications = SupplierMaterial.objects.select_related(
        "supplier", "material", "supplier__location_record"
    ).filter(material=material, active=True, compatible=True)
    candidates = []

    for qualification in qualifications:
        supplier = qualification.supplier
        reasons = []
        excluded = supplier.status == "blocked"
        qualification_verified = bool(qualification.verified_at and qualification.verified_at <= now)
        conditional = not qualification_verified
        if conditional:
            reasons.append("Material compatibility record is not marked verified.")
        if supplier.status == "blocked":
            excluded = True
            reasons.append("Supplier is blocked in ARES.")
        if qualification.effective_from and qualification.effective_from > today:
            excluded = True
            reasons.append("Material qualification is not effective yet.")
        if qualification.effective_until and qualification.effective_until < today:
            excluded = True
            reasons.append("Material qualification has expired.")

        contracts = SupplierContract.objects.filter(supplier=supplier, active=True, verified_at__isnull=False, verified_at__lte=now).filter(
            Q(material__isnull=True) | Q(material=material)
        ).filter(Q(valid_from__isnull=True) | Q(valid_from__lte=today)).filter(
            Q(valid_until__isnull=True) | Q(valid_until__gte=today)
        ).order_by("-verified_at")
        contract = contracts.first()
        contract_manual_review = bool(contract and (contract.delivery_conditions.strip() or contract.procurement_restrictions.strip()))
        if contract_manual_review:
            conditional = True
            reasons.append("The active contract contains free-text delivery or procurement terms that require manual review.")
        minimum = qualification.minimum_order_quantity
        maximum = qualification.maximum_order_quantity
        if contract:
            if contract.minimum_order_quantity is not None:
                minimum = contract.minimum_order_quantity if minimum is None else max(minimum, contract.minimum_order_quantity)
            if contract.maximum_order_quantity is not None:
                maximum = contract.maximum_order_quantity if maximum is None else min(maximum, contract.maximum_order_quantity)
        quote = SupplierQuote.objects.filter(
            supplier=supplier, material=material, verified_at__isnull=False,
            verified_at__lte=now, quoted_at__lte=now,
        ).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=now)).order_by("-quoted_at").first()
        if quote and quote.minimum_order_quantity is not None:
            minimum = quote.minimum_order_quantity if minimum is None else max(minimum, quote.minimum_order_quantity)
        price = quote.unit_price if quote else (contract.agreed_unit_price if contract else None)
        price_currency = quote.currency if quote else (contract.currency or None if contract else None)
        additional_charges = quote.additional_charges if quote else Decimal("0")
        estimated_total_cost = (
            (price * quantity + additional_charges).quantize(Decimal("0.01"))
            if price is not None else None
        )

        if minimum is not None and quantity < minimum:
            excluded = True
            reasons.append("Requested quantity is below the known minimum order quantity.")
        if maximum is not None and quantity > maximum:
            excluded = True
            reasons.append("Requested quantity exceeds the known maximum order quantity.")

        capacity = SupplierCapacity.objects.filter(
            supplier=supplier, material=material, verified_at__isnull=False,
            verified_at__lte=now, available_quantity__isnull=False,
        ).filter(Q(effective_at__isnull=True) | Q(effective_at__lte=now)).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gte=now)
        ).order_by("-verified_at").first()
        capacity_status = "unknown"
        net_capacity = None
        if capacity:
            effective_capacity_unit = capacity.unit or material.unit
            if effective_capacity_unit.casefold() != material.unit.casefold():
                capacity_status = "unit_mismatch"
                conditional = True
                reasons.append(f"Capacity is verified in {effective_capacity_unit}; no unit conversion to {material.unit} is available.")
            else:
                net_capacity = capacity.available_quantity - capacity.reserved_quantity
                capacity_status = "confirmed"
                if net_capacity < quantity:
                    excluded = True
                    reasons.append("Latest verified capacity is below the requested quantity after reservations.")
                else:
                    reasons.append("Latest verified capacity covers the requested quantity.")
        else:
            conditional = True
            reasons.append("Capacity is unknown; no current verified capacity record is available.")

        performance = supplier_performance(supplier)
        disruptions = Disruption.objects.filter(
            affected_supplier=supplier, status__in=("open", "review", "mitigating")
        ).count()
        supplier_coords = _coords(supplier.location_record, supplier)
        warehouse_coords = _coords(warehouse.location_record, warehouse) if warehouse else None
        distance = _distance_km(supplier_coords, warehouse_coords)
        lead_time = qualification.lead_time_days if qualification.lead_time_days is not None else supplier.lead_time_days
        lead_time_source = "supplier-material qualification" if qualification.lead_time_days is not None else "supplier profile"
        comparable_quote = quote if quote and quote.currency.upper() == currency.upper() else None
        if quote and comparable_quote is None:
            reasons.append(f"A verified quote exists in {quote.currency}; no currency conversion was applied.")
        if disruptions:
            reasons.append(f"{disruptions} active disruption record(s) explicitly link this supplier.")
        if supplier.status == "watch":
            reasons.append("Supplier is marked watch in ARES; review its risk profile before sourcing.")
        if not reasons:
            reasons.append("No exception recorded; confirm commercial and operational details before procurement.")

        candidates.append({
            "supplier": {"id": str(supplier.pk), "code": supplier.code, "name": supplier.name, "status": supplier.status},
            "eligibility_status": "ineligible" if excluded else ("conditional" if conditional else "eligible"),
            "eligible_for_requested_quantity": not excluded and not conditional,
            "qualification": {"id": str(qualification.pk), "verified": qualification_verified, "verified_at": qualification.verified_at, "source": qualification.source_name or None},
            "minimum_order_quantity": _decimal(minimum),
            "maximum_order_quantity": _decimal(maximum),
            "capacity": {
                "status": capacity_status,
                "available_quantity": _decimal(capacity.available_quantity) if capacity else None,
                "reserved_quantity": _decimal(capacity.reserved_quantity) if capacity else None,
                "net_quantity": _decimal(net_capacity),
                "unit": (capacity.unit or material.unit) if capacity else material.unit,
                "verified_at": capacity.verified_at if capacity else None,
                "source": capacity.source_name if capacity else None,
            },
            "lead_time_days": lead_time,
            "lead_time_source": lead_time_source,
            "quote": ({
                "unit_price": _decimal(quote.unit_price), "currency": quote.currency,
                "additional_charges": _decimal(quote.additional_charges),
                "valid_until": quote.valid_until, "verified_at": quote.verified_at,
                "source": quote.source_name or None,
            } if quote else None),
            "contract": ({
                "reference": contract.contract_reference,
                "valid_from": contract.valid_from,
                "valid_until": contract.valid_until,
                "minimum_order_quantity": _decimal(contract.minimum_order_quantity),
                "maximum_order_quantity": _decimal(contract.maximum_order_quantity),
                "delivery_conditions": contract.delivery_conditions,
                "procurement_restrictions": contract.procurement_restrictions,
                "manual_review_required": bool(contract.delivery_conditions.strip() or contract.procurement_restrictions.strip()),
                "verified_at": contract.verified_at,
                "source": contract.source_name or None,
            } if contract else None),
            "price_comparison": {
                "unit_price": _decimal(price),
                "currency": price_currency,
                "estimated_total_cost": _decimal(estimated_total_cost),
                "source": "verified current quote" if quote else ("verified active contract" if contract and price is not None else None),
                "comparable_in_requested_currency": bool(price is not None and price_currency and price_currency.upper() == currency.upper()),
            },
            "performance": performance,
            "exposure": {
                "supplier_risk_score": supplier.risk_score,
                "active_explicitly_linked_disruptions": disruptions,
                "straight_line_distance_to_warehouse_km": distance,
                "distance_note": "Straight-line distance from recorded coordinates; not a carrier route, transit-time, or hazard-impact estimate." if distance is not None else "Unavailable because recorded coordinates are incomplete.",
            },
            "reasons": reasons,
        })

    def sort_key(candidate):
        performance = candidate["performance"]
        return (
            {"eligible": 0, "conditional": 1, "ineligible": 2}[candidate["eligibility_status"]],
            candidate["capacity"]["status"] != "confirmed",
            candidate["exposure"]["active_explicitly_linked_disruptions"],
            -(float(performance["on_time_rate_percent"]) if performance["on_time_rate_percent"] is not None else -1),
            candidate["lead_time_days"] if candidate["lead_time_days"] is not None else 10**6,
            float(candidate["price_comparison"]["estimated_total_cost"])
            if candidate["price_comparison"]["comparable_in_requested_currency"] else float("inf"),
            candidate["exposure"]["supplier_risk_score"],
            candidate["supplier"]["name"].casefold(),
        )

    candidates.sort(key=sort_key)
    for index, candidate in enumerate(candidates, start=1):
        candidate["rank"] = index
    return {
        "material": {"id": str(material.pk), "sku": material.sku, "name": material.name},
        "requested_quantity": _decimal(quantity),
        "currency_for_price_comparison": currency.upper(),
        "rank_method": [
            "quantity eligibility", "confirmed capacity", "active explicitly linked disruptions",
            "verified on-time delivery rate", "lead time", "verified quote or contract total in the selected currency", "supplier risk score",
        ],
        "eligibility_note": "A supplier is eligible only when its active material compatibility is verified and current verified capacity covers the request. Otherwise it is shown as conditional or ineligible.",
        "geography_note": "Straight-line distance is shown as context, not used as a route or hazard-impact claim.",
        "candidates": candidates,
    }
