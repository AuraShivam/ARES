from django.contrib.auth import authenticate
from rest_framework import serializers, status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
    throttle_classes,
)
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from .models import Organization, OrganizationMembership


class LoginRateThrottle(AnonRateThrottle):
    scope = "auth_login"


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, trim_whitespace=False)


def user_payload(user, active_organization_id=None):
    memberships = list(OrganizationMembership.objects.filter(
        user=user, active=True, organization__active=True,
    ).select_related("organization").order_by("organization__name"))
    if not memberships:
        default = Organization.objects.filter(is_default=True, active=True).first()
        if default:
            OrganizationMembership.objects.get_or_create(
                organization=default, user=user,
                defaults={"role": "organization_admin" if user.is_staff or user.is_superuser else "operator"},
            )
            memberships = list(OrganizationMembership.objects.filter(
                user=user, active=True, organization__active=True,
            ).select_related("organization"))
    default_membership = next((item for item in memberships if item.organization.is_default), None)
    organizations = [{"id": str(item.organization_id), "name": item.organization.name,
                      "slug": item.organization.slug, "is_demo": item.organization.is_demo,
                      "is_default": item.organization.is_default, "role": item.role}
                     for item in memberships]
    active_membership = next((item for item in memberships if str(item.organization_id) == str(active_organization_id)), None)
    if active_membership is None:
        active_membership = default_membership
    organization_role = active_membership.role if active_membership else None
    return {
        "id": user.pk,
        "username": user.get_username(),
        "display_name": user.get_full_name().strip() or user.get_username(),
        "is_approver": bool(user.is_staff or user.groups.filter(name="ares_approvers").exists()
                             or organization_role in {"organization_admin", "risk_analyst"}),
        "organization_role": organization_role,
        "organizations": organizations,
        "default_organization_id": str(default_membership.organization_id) if default_membership else None,
        "active_organization_id": str(active_organization_id) if active_organization_id else (str(default_membership.organization_id) if default_membership else None),
    }


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([LoginRateThrottle])
def login(request):
    serializer = LoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = authenticate(request, **serializer.validated_data)
    if user is None or not user.is_active:
        return Response({"detail": "Invalid username or password."}, status=status.HTTP_401_UNAUTHORIZED)

    # Keep one active API token per account so a fresh login invalidates an old one.
    Token.objects.filter(user=user).delete()
    token = Token.objects.create(user=user)
    return Response({"token": token.key, "user": user_payload(user)})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def current_user(request):
    return Response(user_payload(request.user, getattr(getattr(request, "ares_organization", None), "pk", None)))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def logout(request):
    Token.objects.filter(user=request.user).delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
