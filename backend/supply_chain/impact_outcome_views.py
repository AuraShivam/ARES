"""Approver workflow for verified disruption-to-entity outcomes."""

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .digital_twin.impact import analyze_disruption_impact
from .impact_validation import impact_validation_report
from .models import (
    AuditEvent, Disruption, DisruptionImpactOutcome, Shipment, Supplier, Warehouse,
)
from .permissions import IsSupplyChainApprover, OrganizationRolePermission
from .serializers import DisruptionImpactOutcomeRequestSerializer


ENTITY_MODELS = {"supplier": Supplier, "warehouse": Warehouse, "shipment": Shipment}
ENTITY_FIELDS = {"supplier": "supplier", "warehouse": "warehouse", "shipment": "shipment"}


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated, OrganizationRolePermission])
def disruption_impact_outcomes(request):
    if request.method == "GET":
        return Response(impact_validation_report())
    if not IsSupplyChainApprover().has_permission(request, None):
        raise PermissionDenied("Recording verified disruption outcomes requires an ARES approver.")

    serializer = DisruptionImpactOutcomeRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    disruption = get_object_or_404(Disruption, pk=values["disruption_id"])
    entity_type = values["entity_type"]
    entity = get_object_or_404(ENTITY_MODELS[entity_type], pk=values["entity_id"])

    assessment = analyze_disruption_impact(disruption.pk)
    assessed = next((item for item in assessment["entities"]
                     if item["type"] == entity_type and str(item["entity_id"]) == str(entity.pk)), None)
    if assessed is None:
        raise ValidationError({"entity_id": "The selected entity is not present in the current disruption impact assessment."})

    entity_field = ENTITY_FIELDS[entity_type]
    selector = {"disruption": disruption, entity_field: entity}
    defaults = {
        "entity_type": entity_type,
        "outcome": values["outcome"],
        "predicted_classification": assessed["exposure_classification"],
        "assessment_evidence": {"reason": assessed["reason"], "evidence": assessed["evidence"],
                                "method": assessment["method"], "captured_at": timezone.now().isoformat()},
        "actual_disruption_at": values.get("actual_disruption_at"),
        "actual_recovery_at": values.get("actual_recovery_at"),
        "operational_impact": values.get("operational_impact", ""),
        "observed_inventory_impact": values.get("observed_inventory_impact", ""),
        "observed_shipment_impact": values.get("observed_shipment_impact", ""),
        "evidence_notes": values.get("evidence_notes", ""),
        "source_name": values.get("source_name", "").strip(),
        "source_key": values.get("source_key", "").strip(),
        "reviewed_by": request.user,
        "reviewed_at": timezone.now(),
    }

    with transaction.atomic():
        outcome, created = DisruptionImpactOutcome.objects.select_for_update().get_or_create(
            **selector, defaults=defaults,
        )
        before = None
        if not created:
            before = {"outcome": outcome.outcome, "predicted_classification": outcome.predicted_classification,
                      "reviewed_at": outcome.reviewed_at.isoformat()}
            for field, value in defaults.items():
                setattr(outcome, field, value)
            outcome.save(update_fields=[*defaults.keys(), "updated_at"])
        after = {"outcome_id": str(outcome.pk), "disruption_id": str(disruption.pk),
                 "entity_type": entity_type, "entity_id": str(entity.pk),
                 "outcome": outcome.outcome, "predicted_classification": outcome.predicted_classification,
                 "source_name": outcome.source_name, "reviewed_at": outcome.reviewed_at.isoformat()}
        AuditEvent.objects.create(
            entity_type="supply_chain.disruptionimpactoutcome", entity_id=str(outcome.pk),
            action="create" if created else "update", actor=request.user.get_username(),
            changes={"before": before, "after": after},
        )

    return Response({**after, "created": created}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
