"""Read and retain explainable resilience score snapshots."""

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import AuditEvent, DigitalTwinSimulation
from .permissions import OrganizationRolePermission
from .resilience_scoring import (
    build_resilience_score, compare_simulation_to_baseline, create_score_snapshot,
    score_history,
)


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated, OrganizationRolePermission])
def resilience_score(request):
    if request.method == "GET":
        report = build_resilience_score()
        response = {**report, "history": score_history()}
        simulation_id = request.query_params.get("simulation_id")
        if simulation_id:
            simulations = DigitalTwinSimulation.objects.filter(pk=simulation_id)
            if not (request.user.is_staff or request.user.is_superuser):
                simulations = simulations.filter(requested_by=request.user)
            simulation = get_object_or_404(simulations)
            response["scenario_comparison"] = compare_simulation_to_baseline(report, simulation)
        return Response(response)

    with transaction.atomic():
        snapshot, report = create_score_snapshot(request.user)
        AuditEvent.objects.create(
            entity_type="supply_chain.resiliencescoresnapshot", entity_id=str(snapshot.pk),
            action="create", actor=request.user.get_username(),
            changes={"before": None, "after": {
                "score": str(snapshot.score) if snapshot.score is not None else None,
                "status": snapshot.status, "methodology_version": snapshot.methodology_version,
                "data_confidence_percent": str(snapshot.data_confidence_percent),
            }},
        )
    return Response({**report, "snapshot_id": str(snapshot.pk), "history": score_history()},
                    status=status.HTTP_201_CREATED)
