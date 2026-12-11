"""Transparent, coverage-aware operational resilience score."""

from collections import Counter, defaultdict
from decimal import Decimal
import hashlib
import json

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .digital_twin.impact import analyze_disruption_impact
from .models import (
    Disruption, Inventory, Material, ResilienceScoreSnapshot, Shipment,
    Supplier, SupplierMaterial, Warehouse,
)


METHODOLOGY_BASE_VERSION = "ARES-RESILIENCE-v1"
DEFAULT_WEIGHTS = {
    "supplier_diversification": Decimal("20"),
    "inventory_resilience": Decimal("25"),
    "logistics_resilience": Decimal("15"),
    "geographic_exposure": Decimal("20"),
    "recovery_readiness": Decimal("20"),
}
MAX_GEOGRAPHIC_EVENTS = 25


def build_resilience_score():
    configured_weights = getattr(settings, "ARES_RESILIENCE_SCORE_WEIGHTS", {})
    if (set(configured_weights) != set(DEFAULT_WEIGHTS)
            or any(Decimal(str(value)) < 0 for value in configured_weights.values())
            or sum((Decimal(str(value)) for value in configured_weights.values()), Decimal("0")) != 100):
        raise ValueError("ARES_RESILIENCE_SCORE_WEIGHTS must define five non-negative weights that total 100.")
    weights = {key: Decimal(str(value)) for key, value in configured_weights.items()}
    weight_payload = json.dumps({key: str(weights[key]) for key in sorted(weights)}, separators=(",", ":"))
    methodology_version = f"{METHODOLOGY_BASE_VERSION}-weights-{hashlib.sha256(weight_payload.encode()).hexdigest()[:8]}"
    components = {
        "supplier_diversification": _supplier_diversification(weights["supplier_diversification"]),
        "inventory_resilience": _inventory_resilience(weights["inventory_resilience"]),
        "logistics_resilience": _logistics_resilience(weights["logistics_resilience"]),
        "geographic_exposure": _geographic_exposure(weights["geographic_exposure"]),
        "recovery_readiness": _recovery_readiness(weights["recovery_readiness"]),
    }
    available = [item for item in components.values() if item["score"] is not None]
    weighted_coverage = sum((
        Decimal(str(item["data_coverage_percent"])) * Decimal(str(item["weight_percent"]))
        for item in components.values()
    ), Decimal("0")) / Decimal("100")
    if len(available) < 3 or weighted_coverage < Decimal("50"):
        overall, overall_status = None, "insufficient_data"
    else:
        denominator = sum((Decimal(str(item["weight_percent"])) for item in available), Decimal("0"))
        overall = (sum((
            Decimal(str(item["score"])) * Decimal(str(item["weight_percent"]))
            for item in available
        ), Decimal("0")) / denominator).quantize(Decimal("0.1"))
        overall_status = "scored" if len(available) == len(components) and weighted_coverage >= Decimal("80") else "partial"
    missing = [item["key"] for item in components.values() if item["score"] is None]
    return {
        "label": "OPERATIONAL RESILIENCE SCORE",
        "methodology_version": methodology_version,
        "methodology_base_version": METHODOLOGY_BASE_VERSION,
        "score": str(overall) if overall is not None else None,
        "status": overall_status,
        "data_confidence_percent": str(weighted_coverage.quantize(Decimal("0.1"))),
        "calculated_at": timezone.now().isoformat(),
        "components": components,
        "weights": {key: str(value) for key, value in weights.items()},
        "missing_information": missing,
        "interpretation": "Operational score is computed from current ARES records. Missing dimensions are omitted and remaining component weights are renormalized; every component reports its data coverage.",
        "limitations": [
            "This v1 score is a transparent operational indicator, not a calibrated probability of disruption or a guarantee of continuity.",
            "Geographic exposure uses the current Digital Twin assessment and does not prove hazard causation.",
            "Supplier diversification uses verified material qualifications; unverified alternatives do not increase the score.",
            "The configured weights are included in each snapshot and hashed into its methodology version. A formula change requires a new base methodology version.",
        ],
    }


def create_score_snapshot(user=None):
    report = build_resilience_score()
    snapshot = ResilienceScoreSnapshot.objects.create(
        methodology_version=report["methodology_version"],
        status=report["status"],
        score=Decimal(report["score"]) if report["score"] is not None else None,
        data_confidence_percent=Decimal(report["data_confidence_percent"]),
        component_results=report,
        calculated_by=user if getattr(user, "is_authenticated", False) else None,
        calculated_at=timezone.now(),
    )
    return snapshot, report


def score_history(limit=20):
    return [{"id": str(row.pk), "methodology_version": row.methodology_version,
             "score": str(row.score) if row.score is not None else None,
             "status": row.status, "data_confidence_percent": str(row.data_confidence_percent),
             "calculated_at": row.calculated_at.isoformat()}
            for row in ResilienceScoreSnapshot.objects.order_by("-calculated_at")[:limit]]


def compare_simulation_to_baseline(operational_report, simulation):
    """Compare like-unit inventory buffers from a saved deterministic simulation."""
    projections = (simulation.result or {}).get("material_projection") or []
    material_ids = [row.get("material_id") for row in projections if row.get("material_id")]
    materials = {
        str(row.pk): row for row in Material.all_objects.filter(
            organization_id=simulation.organization_id, pk__in=material_ids,
        )
    }
    comparisons = []
    skipped = []
    for projection in projections:
        material_id = str(projection.get("material_id", ""))
        material = materials.get(material_id)
        if material is None:
            skipped.append({"material_id": material_id, "reason": "Material is not available in this organization."})
            continue
        inventories = list(Inventory.all_objects.filter(
            organization_id=simulation.organization_id, material_id=material.pk,
        ))
        thresholds = [row.reorder_point for row in inventories if row.reorder_point is not None]
        baseline = (projection.get("baseline") or {}).get("projected_available")
        simulated = (projection.get("simulated") or {}).get("projected_available")
        basis = "demand_adjusted_projection"
        if baseline is None or simulated is None:
            baseline = (projection.get("baseline") or {}).get("supply_only_available")
            simulated = (projection.get("simulated") or {}).get("supply_only_available")
            basis = "supply_only_projection"
        if not inventories or not thresholds or baseline is None or simulated is None:
            skipped.append({"material_id": material_id, "sku": material.sku,
                            "reason": "A comparable projection and verified inventory reorder point are required."})
            continue
        threshold = sum(thresholds, Decimal("0"))
        baseline_value, simulated_value = Decimal(str(baseline)), Decimal(str(simulated))
        comparisons.append({
            "material_id": material_id,
            "sku": material.sku,
            "name": material.name,
            "unit": projection.get("unit") or material.unit or "units",
            "reorder_threshold": str(threshold),
            "baseline_available": str(baseline_value),
            "simulated_available": str(simulated_value),
            "baseline_above_reorder_threshold": baseline_value > threshold,
            "simulated_above_reorder_threshold": simulated_value > threshold,
            "projection_basis": basis,
        })

    baseline_buffered = sum(1 for row in comparisons if row["baseline_above_reorder_threshold"])
    simulated_buffered = sum(1 for row in comparisons if row["simulated_above_reorder_threshold"])
    measured = len(comparisons)
    component_status = "measured" if measured else "insufficient_data"
    return {
        "label": "SIMULATED SCENARIO COMPARISON",
        "status": "partial" if measured and skipped else component_status,
        "simulation_id": str(simulation.pk),
        "scenario": simulation.scenario,
        "horizon_end": (simulation.result or {}).get("horizon_end"),
        "production_records_changed": False,
        "baseline_operational_score": operational_report["score"],
        "baseline_operational_status": operational_report["status"],
        "simulated_overall_resilience_score": None,
        "simulated_overall_score_note": "ARES reports the deterministic scenario impact separately; it does not present an overall simulated score because supplier, logistics, geographic, and recovery dimensions are not all recalculated by the simulation engine.",
        "inventory_buffer_comparison": {
            "status": component_status,
            "measured_materials": measured,
            "baseline_materials_above_reorder_threshold": baseline_buffered,
            "simulated_materials_above_reorder_threshold": simulated_buffered,
            "baseline_score": round(baseline_buffered / measured * 100, 1) if measured else None,
            "simulated_score": round(simulated_buffered / measured * 100, 1) if measured else None,
            "definition": "Percent of comparable projected materials remaining above their summed recorded inventory reorder points at the scenario horizon end.",
            "materials": comparisons,
        },
        "data_gaps": skipped,
    }


def _component(key, weight, score, numerator, denominator, indicators, missing=None):
    coverage = round((numerator / denominator) * 100, 1) if denominator else 0.0
    return {"key": key, "score": round(float(score), 1) if score is not None else None,
            "weight_percent": float(weight), "data_coverage_percent": coverage,
            "status": "measured" if score is not None else "insufficient_data",
            "evidence_coverage": {"known_records": numerator, "applicable_records": denominator},
            "indicators": indicators, "missing_information": missing or []}


def _supplier_diversification(weight):
    materials = list(Material.objects.all())
    if not materials:
        return _component("supplier_diversification", weight, None, 0, 0, {}, ["No materials are recorded."])
    today, now = timezone.localdate(), timezone.now()
    qualifications = SupplierMaterial.objects.filter(active=True, compatible=True,
        verified_at__isnull=False, verified_at__lte=now).filter(
        Q(effective_from__isnull=True) | Q(effective_from__lte=today)).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gte=today))
    counts = Counter(qualifications.values_list("material_id", flat=True))
    known = sum(1 for material in materials if counts[material.pk] > 0)
    diversified = sum(1 for material in materials if counts[material.pk] >= 2)
    measured = [material for material in materials if counts[material.pk] > 0]
    score = (diversified / len(measured) * 100) if measured else None
    missing = [] if measured else ["No current verified supplier-material qualifications are available."]
    if known < len(materials):
        missing.append(f"{len(materials) - known} material(s) have no current verified qualification.")
    return _component("supplier_diversification", weight, score, known, len(materials),
        {"materials_with_verified_supplier": known, "materials_with_two_or_more_qualified_suppliers": diversified,
         "total_materials": len(materials)}, missing)


def _inventory_resilience(weight):
    rows = list(Inventory.objects.select_related("material").filter(material__criticality__in=("high", "medium")))
    measurable = [row for row in rows if row.reorder_point is not None]
    healthy = sum(1 for row in measurable if row.quantity > row.reorder_point)
    score = healthy / len(measurable) * 100 if measurable else None
    missing = [] if measurable else ["No inventory rows with reorder points are available for high- or medium-criticality materials."]
    return _component("inventory_resilience", weight, score, len(measurable), len(rows),
        {"balances_above_reorder_point": healthy, "measured_inventory_balances": len(measurable),
         "critical_materials_with_inventory": len(rows)}, missing)


def _logistics_resilience(weight):
    all_delivered = Shipment.objects.filter(status="delivered").count()
    verified = list(Shipment.objects.filter(status="delivered", delivery_outcome_verified=True,
        delivery_outcome_verified_at__isnull=False, actual_delivery_date__isnull=False, eta__isnull=False))
    on_time = sum(1 for row in verified if row.actual_delivery_date <= row.eta)
    score = on_time / len(verified) * 100 if verified else None
    missing = [] if verified else ["No approver-verified delivered shipments with promised dates are available."]
    return _component("logistics_resilience", weight, score, len(verified), all_delivered,
        {"verified_deliveries": len(verified), "on_time_deliveries": on_time,
         "late_deliveries": len(verified) - on_time}, missing)


def _geographic_exposure(weight):
    facility_count = Supplier.objects.count() + Warehouse.objects.count()
    if not facility_count:
        return _component("geographic_exposure", weight, None, 0, 0, {}, ["No suppliers or warehouses are recorded."])
    events = list(Disruption.objects.filter(status__in=("open", "review", "mitigating")).order_by("-updated_at")[:MAX_GEOGRAPHIC_EVENTS])
    if not events:
        return _component("geographic_exposure", weight, None, 0, facility_count,
            {"active_disruptions": 0}, ["No active disruption is available to assess current geographic exposure."])
    assessed, exposed, evaluated = set(), set(), 0
    for event in events:
        report = analyze_disruption_impact(event.pk)
        for entity in report["entities"]:
            if entity["type"] not in {"supplier", "warehouse"}:
                continue
            entity_key = (str(event.pk), entity["type"], str(entity["entity_id"]))
            classification = entity["exposure_classification"]
            if classification in {"unknown_insufficient_data"}:
                continue
            assessed.add(entity_key)
            if classification in {"confirmed_operational_disruption", "confirmed_geographical_intersection",
                                  "potential_geographical_exposure", "indirect_supply_chain_dependency"}:
                exposed.add(entity_key)
        evaluated += 1
    score = max(0.0, (len(assessed) - len(exposed)) / len(assessed) * 100) if assessed else None
    expected = facility_count * len(events)
    missing = [] if assessed else ["No facility could be classified with sufficient location or relationship evidence."]
    if len(events) == MAX_GEOGRAPHIC_EVENTS:
        missing.append(f"Assessment capped at the {MAX_GEOGRAPHIC_EVENTS} most recently updated active disruptions.")
    result = _component("geographic_exposure", weight, score, len(assessed), expected,
        {"active_disruptions_assessed": evaluated, "active_disruptions_available": Disruption.objects.filter(status__in=("open", "review", "mitigating")).count(),
         "facilities_classified": len(assessed), "facilities_potentially_exposed": len(exposed)}, missing)
    return result


def _recovery_readiness(weight):
    from .models import Material
    materials = list(Material.objects.filter(criticality__in=("high", "medium")))
    if not materials:
        return _component("recovery_readiness", weight, None, 0, 0, {}, ["No high- or medium-criticality materials are recorded."])
    today, now = timezone.localdate(), timezone.now()
    verified = SupplierMaterial.objects.filter(active=True, compatible=True,
        verified_at__isnull=False, verified_at__lte=now).filter(
        Q(effective_from__isnull=True) | Q(effective_from__lte=today)).filter(
        Q(effective_until__isnull=True) | Q(effective_until__gte=today))
    supplier_counts = Counter(verified.values_list("material_id", flat=True))
    inventory_by_material = defaultdict(list)
    for row in Inventory.objects.filter(material_id__in=[item.pk for item in materials]):
        inventory_by_material[row.material_id].append(row)
    measurable = [item for item in materials if supplier_counts[item.pk] or inventory_by_material[item.pk]]
    ready = 0
    for item in measurable:
        stock_buffered = any(row.quantity > row.reorder_point for row in inventory_by_material[item.pk])
        alternatives_verified = supplier_counts[item.pk] >= 2
        ready += bool(stock_buffered or alternatives_verified)
    score = ready / len(measurable) * 100 if measurable else None
    missing = [] if measurable else ["No inventory balances or verified alternatives are recorded for critical materials."]
    return _component("recovery_readiness", weight, score, len(measurable), len(materials),
        {"critical_materials_with_a_recovery_buffer_or_two_qualified_suppliers": ready,
         "measurable_critical_materials": len(measurable), "total_critical_materials": len(materials)}, missing)
