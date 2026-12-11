from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from supply_chain.models import Inventory, InventoryMovement, Organization, OrganizationMembership, Shipment
from supply_chain.tenant_context import organization_scope


class SyntheticHistorySeedTests(TestCase):
    @override_settings(ARES_ALLOW_SYNTHETIC_DATA=True)
    def test_seed_is_isolated_coherent_and_idempotent(self):
        user = get_user_model().objects.create_user(username="seed-admin", is_staff=True)
        call_command("seed_demo_history", confirm_synthetic=True, username=user.username, verbosity=0)
        call_command("seed_demo_history", confirm_synthetic=True, username=user.username, verbosity=0)

        organization = Organization.objects.get(slug="ares-synthetic-demo")
        self.assertTrue(organization.is_demo)
        self.assertTrue(OrganizationMembership.objects.filter(organization=organization, user=user, role="organization_admin", active=True).exists())
        self.assertEqual(Shipment.objects.count(), 0, "Default organization must not see synthetic shipments.")
        with organization_scope(organization.pk):
            self.assertEqual(Shipment.objects.count(), 18)
            inventories = list(Inventory.objects.all())
            self.assertEqual(len(inventories), 3)
            for inventory in inventories:
                movements = list(InventoryMovement.objects.filter(inventory=inventory))
                self.assertEqual(len(movements), 59)
                self.assertEqual(sum((item.quantity_delta for item in movements), Decimal("0")), inventory.quantity)
                self.assertTrue(all(item.source_name == "ARES_SYNTHETIC_DEMO" for item in movements))
                self.assertEqual(min(item.occurred_at for item in movements).isoformat(),
                                 (timezone.localdate() - timedelta(days=365)).isoformat())

    @override_settings(ARES_ALLOW_SYNTHETIC_DATA=False)
    def test_seed_refuses_when_synthetic_records_are_disabled(self):
        with self.assertRaises(Exception):
            call_command("seed_demo_history", confirm_synthetic=True)
        self.assertFalse(Organization.objects.filter(slug="ares-synthetic-demo").exists())
