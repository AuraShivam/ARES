from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.authentication import TokenAuthentication
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed

from .tenant_context import set_current_organization_id


def activate_organization_for_user(request, user):
    from .models import Organization, OrganizationMembership

    memberships = OrganizationMembership.objects.filter(
        user=user, active=True, organization__active=True,
    ).select_related("organization")
    if not memberships.exists():
        default = Organization.objects.filter(is_default=True, active=True).first()
        if default:
            role = "organization_admin" if user.is_staff or user.is_superuser else "operator"
            OrganizationMembership.objects.get_or_create(
                organization=default, user=user,
                defaults={"role": role, "active": True},
            )
            memberships = OrganizationMembership.objects.filter(
                user=user, active=True, organization__active=True,
            ).select_related("organization")

    requested = request.headers.get("X-ARES-Organization", "").strip()
    if requested:
        membership = memberships.filter(organization_id=requested).first()
        if membership is None:
            raise AuthenticationFailed("You are not an active member of the selected ARES organization.")
    else:
        membership = memberships.filter(organization__is_default=True).first()
        if membership is None:
            rows = list(memberships[:2])
            if len(rows) == 1:
                membership = rows[0]
            else:
                raise AuthenticationFailed("Select an organization with the X-ARES-Organization request header.")
    request.ares_organization = membership.organization
    request.ares_organization_role = membership.role
    set_current_organization_id(membership.organization_id)
    return membership.organization


class ExpiringTokenAuthentication(TokenAuthentication):
    model = Token

    def authenticate_credentials(self, key):
        user, token = super().authenticate_credentials(key)
        lifetime_hours = settings.ARES_API_TOKEN_TTL_HOURS
        if token.created < timezone.now() - timedelta(hours=lifetime_hours):
            token.delete()
            raise AuthenticationFailed("Your ARES session expired. Sign in again.")
        return user, token

    def authenticate(self, request):
        result = super().authenticate(request)
        if result:
            activate_organization_for_user(request, result[0])
        return result


from rest_framework.authentication import SessionAuthentication


class OrganizationSessionAuthentication(SessionAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result:
            activate_organization_for_user(request, result[0])
        return result
