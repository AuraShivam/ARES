"""Organization and membership endpoints for controlled tenant administration."""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import Organization, OrganizationMembership


class OrganizationCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=180, trim_whitespace=True)
    slug = serializers.SlugField(max_length=80)


class OrganizationMembershipSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    role = serializers.ChoiceField(choices=OrganizationMembership.ROLES, default="operator")


class OrganizationMembershipUpdateSerializer(serializers.Serializer):
    membership_id = serializers.UUIDField()
    role = serializers.ChoiceField(choices=OrganizationMembership.ROLES, required=False)
    active = serializers.BooleanField(required=False)


def _membership_payload(row):
    return {"id": str(row.pk), "user_id": row.user_id, "username": row.user.get_username(),
            "display_name": row.user.get_full_name().strip() or row.user.get_username(),
            "role": row.role, "active": row.active}


def _require_organization_admin(request):
    if request.user.is_superuser:
        return
    if getattr(request, "ares_organization_role", None) != "organization_admin":
        raise PermissionDenied("Organization administration requires the organization administrator role.")


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def organizations(request):
    if request.method == "GET":
        rows = OrganizationMembership.objects.filter(user=request.user, active=True,
            organization__active=True).select_related("organization").order_by("organization__name")
        return Response({"organizations": [{"id": str(row.organization_id), "name": row.organization.name,
            "slug": row.organization.slug, "is_default": row.organization.is_default,
            "is_demo": row.organization.is_demo, "role": row.role} for row in rows]})
    _require_organization_admin(request)
    if not (request.user.is_staff or request.user.is_superuser):
        raise PermissionDenied("Creating a new organization is restricted to an ARES platform administrator.")
    serializer = OrganizationCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    with transaction.atomic():
        organization = Organization.objects.create(**serializer.validated_data)
        OrganizationMembership.objects.create(organization=organization, user=request.user, role="organization_admin")
    return Response({"id": str(organization.pk), "name": organization.name, "slug": organization.slug,
                     "is_default": organization.is_default, "is_demo": organization.is_demo,
                     "role": "organization_admin"}, status=status.HTTP_201_CREATED)


@api_view(["GET", "POST", "PATCH"])
@permission_classes([IsAuthenticated])
def organization_memberships(request):
    organization = getattr(request, "ares_organization", None)
    if organization is None:
        raise ValidationError({"organization": "Select an active organization."})
    if request.method == "GET":
        _require_organization_admin(request)
        rows = OrganizationMembership.objects.filter(organization=organization).select_related("user").order_by("user__username")
        return Response({"memberships": [_membership_payload(row) for row in rows]})
    _require_organization_admin(request)
    if request.method == "POST":
        serializer = OrganizationMembershipSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user_model = get_user_model()
        user = get_object_or_404(user_model, username=serializer.validated_data["username"])
        row, created = OrganizationMembership.objects.get_or_create(
            organization=organization, user=user,
            defaults={"role": serializer.validated_data["role"], "active": True},
        )
        if not created:
            row.role = serializer.validated_data["role"]
            row.active = True
            row.save(update_fields=["role", "active", "updated_at"])
        return Response(_membership_payload(row), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    serializer = OrganizationMembershipUpdateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    row = get_object_or_404(OrganizationMembership.objects.select_related("user"),
                             pk=serializer.validated_data["membership_id"], organization=organization)
    if row.role == "organization_admin" and (serializer.validated_data.get("role") not in (None, "organization_admin")
                                               or serializer.validated_data.get("active") is False):
        remaining_admins = OrganizationMembership.objects.filter(organization=organization, active=True,
            role="organization_admin").exclude(pk=row.pk).count()
        if not remaining_admins:
            raise ValidationError({"membership_id": "The organization must retain at least one active administrator."})
    for field in ("role", "active"):
        if field in serializer.validated_data:
            setattr(row, field, serializer.validated_data[field])
    row.save(update_fields=["role", "active", "updated_at"])
    return Response(_membership_payload(row))
