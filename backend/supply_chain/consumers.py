import asyncio
from datetime import timedelta

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed

from .authentication import ExpiringTokenAuthentication
from .models import Organization, OrganizationMembership
from .tenant_context import organization_dashboard_group


DASHBOARD_GROUP = "ares.dashboard.events"


@database_sync_to_async
def _user_for_token(key, organization_id=None):
    try:
        user, _token = ExpiringTokenAuthentication().authenticate_credentials(key)
    except AuthenticationFailed:
        return None
    if not user.is_active:
        return None
    memberships = OrganizationMembership.objects.filter(
        user=user, active=True, organization__active=True,
    ).select_related("organization")
    if not memberships.exists():
        default = Organization.objects.filter(is_default=True, active=True).first()
        if default:
            role = "organization_admin" if user.is_staff or user.is_superuser else "operator"
            OrganizationMembership.objects.get_or_create(
                organization=default, user=user, defaults={"role": role, "active": True},
            )
            memberships = OrganizationMembership.objects.filter(
                user=user, active=True, organization__active=True,
            ).select_related("organization")
    membership = memberships.filter(organization_id=organization_id).first() if organization_id else memberships.filter(organization__is_default=True).first()
    if membership is None:
        rows = list(memberships[:2])
        membership = rows[0] if len(rows) == 1 else None
    if membership is None:
        return None
    expires_at = _token.created + timedelta(hours=settings.ARES_API_TOKEN_TTL_HOURS)
    remaining_seconds = max(0, (expires_at - timezone.now()).total_seconds())
    return user, str(membership.organization_id), remaining_seconds


@database_sync_to_async
def _has_active_membership(user_id, organization_id):
    return OrganizationMembership.objects.filter(
        user_id=user_id, organization_id=organization_id,
        active=True, organization__active=True,
    ).exists()


class DashboardEventsConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.user = None
        self.organization_id = None
        self.joined_group_name = None
        self.authenticating = False
        self.joined_group = False
        self.auth_timeout = asyncio.create_task(self._close_if_unauthenticated())
        await self.accept()

    async def _close_if_unauthenticated(self):
        await asyncio.sleep(5)
        if self.user is None:
            await self.close(code=4401)

    async def receive_json(self, content, **kwargs):
        if self.user is not None or self.authenticating:
            return
        if not isinstance(content, dict) or content.get("type") != "authenticate":
            await self.close(code=4401)
            return

        key = content.get("token")
        if not isinstance(key, str) or not key or len(key) > 128:
            await self.close(code=4401)
            return

        organization_id = content.get("organization_id")
        if organization_id is not None and (not isinstance(organization_id, str) or len(organization_id) > 64):
            await self.close(code=4401)
            return

        self.authenticating = True
        self.auth_timeout.cancel()
        authenticated = await _user_for_token(key, organization_id)
        if authenticated is None:
            await self.close(code=4401)
            return

        user, organization_id, remaining_seconds = authenticated
        self.user = user
        self.organization_id = organization_id
        self.joined_group_name = organization_dashboard_group(organization_id)
        self.expiry_timeout = asyncio.create_task(self._close_when_token_expires(remaining_seconds))
        await self.channel_layer.group_add(self.joined_group_name, self.channel_name)
        self.joined_group = True
        await self.send_json({"type": "ready"})

    async def _close_when_token_expires(self, remaining_seconds):
        await asyncio.sleep(remaining_seconds)
        await self.close(code=4401)

    async def dashboard_data_changed(self, event):
        if self.user is not None:
            if not await _has_active_membership(self.user.pk, self.organization_id):
                await self.close(code=4403)
                return
            await self.send_json({
                "type": "data_changed",
                "resource": event["resource"],
                "action": event["action"],
                "sequence": event.get("sequence"),
                "entity_id": event.get("entity_id", ""),
            })

    async def disconnect(self, close_code):
        if hasattr(self, "auth_timeout"):
            self.auth_timeout.cancel()
        if hasattr(self, "expiry_timeout"):
            self.expiry_timeout.cancel()
        if self.joined_group and self.joined_group_name:
            await self.channel_layer.group_discard(self.joined_group_name, self.channel_name)
