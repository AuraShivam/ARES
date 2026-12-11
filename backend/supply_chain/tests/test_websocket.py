from datetime import timedelta
from unittest.mock import patch

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token

from config.asgi import application
from supply_chain.models import DigitalTwinChangeEvent, Organization, OrganizationMembership, Supplier
from supply_chain.tenant_context import organization_dashboard_group


@database_sync_to_async
def _deactivate_membership(organization_id, user_id):
    OrganizationMembership.objects.filter(organization_id=organization_id, user_id=user_id).update(active=False)


@override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
class DashboardWebSocketTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="socket-operator",
            password="a-long-test-password-42",
        )
        self.token = Token.objects.create(user=self.user)
        self.default_organization = Organization.objects.get(is_default=True, active=True)
        OrganizationMembership.objects.get_or_create(
            organization=self.default_organization, user=self.user,
            defaults={"role": "operator", "active": True},
        )
        self.dashboard_group = organization_dashboard_group(str(self.default_organization.pk))

    def communicator(self, origin="http://localhost"):
        return WebsocketCommunicator(
            application,
            "/ws/events/",
            headers=[(b"origin", origin.encode("ascii"))],
        )

    async def authenticate(self, communicator, token=None):
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        await communicator.send_json_to({
            "type": "authenticate",
            "token": token or self.token.key,
        })
        return await communicator.receive_json_from(timeout=2)

    def test_socket_requires_authentication_message(self):
        async def scenario():
            communicator = self.communicator()
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.send_json_to({"type": "not-authenticate"})
            close = await communicator.receive_output(timeout=2)
            self.assertEqual(close["type"], "websocket.close")
            self.assertEqual(close["code"], 4401)
            await communicator.wait()

        async_to_sync(scenario)()

    def test_invalid_and_expired_tokens_are_rejected(self):
        async def reject_token(token):
            communicator = self.communicator()
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.send_json_to({"type": "authenticate", "token": token})
            close = await communicator.receive_output(timeout=2)
            self.assertEqual(close["type"], "websocket.close")
            self.assertEqual(close["code"], 4401)
            await communicator.wait()

        async_to_sync(reject_token)("not-a-token")
        expired_key = self.token.key
        Token.objects.filter(pk=self.token.pk).update(
            created=timezone.now() - timedelta(hours=9),
        )
        async_to_sync(reject_token)(expired_key)
        self.assertFalse(Token.objects.filter(key=expired_key).exists())

    def test_untrusted_origin_is_rejected(self):
        async def scenario():
            communicator = self.communicator(origin="https://attacker.invalid")
            connected, _ = await communicator.connect()
            self.assertFalse(connected)
            await communicator.wait()

        async_to_sync(scenario)()

    def test_inactive_user_cannot_open_authenticated_socket(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        async def scenario():
            communicator = self.communicator()
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.send_json_to({"type": "authenticate", "token": self.token.key})
            close = await communicator.receive_output(timeout=2)
            self.assertEqual(close["type"], "websocket.close")
            self.assertEqual(close["code"], 4401)
            await communicator.wait()

        async_to_sync(scenario)()

    def test_authenticated_clients_receive_ordered_events_and_reconnect(self):
        async def scenario():
            first = self.communicator()
            second = self.communicator()
            self.assertEqual(await self.authenticate(first), {"type": "ready"})
            self.assertEqual(await self.authenticate(second), {"type": "ready"})

            layer = get_channel_layer()
            expected = []
            for sequence in (7, 7, 8):
                await layer.group_send(self.dashboard_group, {
                    "type": "dashboard.data_changed",
                    "resource": "shipment",
                    "action": "updated",
                    "sequence": sequence,
                    "entity_id": "SHP-1",
                })
                expected.append({
                    "type": "data_changed",
                    "resource": "shipment",
                    "action": "updated",
                    "sequence": sequence,
                    "entity_id": "SHP-1",
                })

            for communicator in (first, second):
                received = [await communicator.receive_json_from(timeout=2) for _ in expected]
                self.assertEqual(received, expected)
                await communicator.disconnect()

            reconnected = self.communicator()
            self.assertEqual(await self.authenticate(reconnected), {"type": "ready"})
            await reconnected.disconnect()

        async_to_sync(scenario)()

    def test_expired_token_closes_an_established_socket(self):
        ttl_hours = settings.ARES_API_TOKEN_TTL_HOURS
        Token.objects.filter(pk=self.token.pk).update(
            created=timezone.now() - timedelta(hours=ttl_hours) + timedelta(seconds=0.25),
        )

        async def scenario():
            communicator = self.communicator()
            self.assertEqual(await self.authenticate(communicator), {"type": "ready"})
            close = await communicator.receive_output(timeout=2)
            self.assertEqual(close["type"], "websocket.close")
            self.assertEqual(close["code"], 4401)
            await communicator.wait()

        async_to_sync(scenario)()

    def test_disconnect_removes_socket_from_future_broadcasts(self):
        async def scenario():
            disconnected = self.communicator()
            remaining = self.communicator()
            self.assertEqual(await self.authenticate(disconnected), {"type": "ready"})
            self.assertEqual(await self.authenticate(remaining), {"type": "ready"})
            await disconnected.disconnect()

            await get_channel_layer().group_send(self.dashboard_group, {
                "type": "dashboard.data_changed",
                "resource": "supplier",
                "action": "updated",
                "sequence": 9,
                "entity_id": "SUP-1",
            })
            self.assertTrue(await disconnected.receive_nothing(timeout=0.05))
            message = await remaining.receive_json_from(timeout=2)
            self.assertEqual(message["sequence"], 9)
            await remaining.disconnect()

        async_to_sync(scenario)()

    def test_membership_revocation_closes_an_established_socket(self):
        async def scenario():
            communicator = self.communicator()
            self.assertEqual(await self.authenticate(communicator), {"type": "ready"})
            await _deactivate_membership(self.default_organization.pk, self.user.pk)
            await get_channel_layer().group_send(self.dashboard_group, {
                "type": "dashboard.data_changed", "resource": "supplier",
                "action": "updated", "sequence": 10, "entity_id": "SUP-1",
            })
            close = await communicator.receive_output(timeout=2)
            self.assertEqual(close["type"], "websocket.close")
            self.assertEqual(close["code"], 4403)
            await communicator.wait()

        async_to_sync(scenario)()

    def test_database_change_is_broadcast_only_after_transaction_commit(self):
        publisher_observations = []

        def observe_publish(resource, action, sequence=None, entity_id="", organization_id=None):
            publisher_observations.append((
                resource,
                action,
                sequence,
                entity_id,
                DigitalTwinChangeEvent.all_objects.filter(sequence=sequence, organization_id=organization_id).exists(),
            ))

        with patch("supply_chain.realtime_signals._publish_change", side_effect=observe_publish):
            with transaction.atomic():
                supplier = Supplier.objects.create(name="Post-commit test supplier", code="POST-COMMIT")
                self.assertEqual(publisher_observations, [])

            self.assertEqual(len(publisher_observations), 1)

        resource, action, sequence, entity_id, record_exists = publisher_observations[0]
        self.assertEqual((resource, action, entity_id), ("supplier", "created", str(supplier.pk)))
        self.assertIsNotNone(sequence)
        self.assertTrue(record_exists)
