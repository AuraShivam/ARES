from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from supply_chain.models import (
    DigitalTwinSimulation, Disruption, Inventory, Material, PurchaseOrder, ResilienceScoreSnapshot, Shipment,
    Supplier, SupplierMaterial,
)
from supply_chain.resilience_scoring import build_resilience_score


class ResilienceScoreTests(TestCase):
    def test_empty_workspace_reports_insufficient_data(self):
        report = build_resilience_score()
        self.assertEqual(report["status"], "insufficient_data")
        self.assertIsNone(report["score"])
        self.assertTrue(report["missing_information"])

    def test_score_uses_verified_qualifications_deliveries_and_current_inventory(self):
        supplier_a = Supplier.objects.create(name="Verified source A", code="SCORE-A")
        supplier_b = Supplier.objects.create(name="Verified source B", code="SCORE-B")
        material = Material.objects.create(sku="SCORE-M1", name="Critical motor", criticality="high")
        now = timezone.now()
        for supplier in (supplier_a, supplier_b):
            SupplierMaterial.objects.create(supplier=supplier, material=material, active=True, compatible=True,
                verified_at=now, lead_time_days=12, source_name="verified-test")
        Inventory.objects.create(material=material, location="Test warehouse", quantity=Decimal("80"),
            reorder_point=Decimal("25"))
        po = PurchaseOrder.objects.create(number="SCORE-PO1", supplier=supplier_a, material=material,
            quantity=Decimal("20"), status="received")
        Shipment.objects.create(reference="SCORE-S1", purchase_order=po, origin="A", destination="B",
            eta=date.today(), actual_delivery_date=date.today(), delivery_outcome_verified=True,
            delivery_outcome_verified_at=now, status="delivered")
        Disruption.objects.create(title="Linked event", disruption_type="flood", status="open",
            affected_supplier=supplier_a)
        report = build_resilience_score()
        self.assertEqual(report["status"], "scored")
        self.assertIsNotNone(report["score"])
        self.assertEqual(report["components"]["supplier_diversification"]["score"], 100.0)
        self.assertEqual(report["components"]["logistics_resilience"]["score"], 100.0)
        self.assertEqual(report["components"]["inventory_resilience"]["score"], 100.0)

    def test_invalid_weight_configuration_is_rejected(self):
        from django.test import override_settings

        with override_settings(ARES_RESILIENCE_SCORE_WEIGHTS={"inventory_resilience": 100}):
            with self.assertRaises(ValueError):
                build_resilience_score()


class ResilienceScoreApiTests(APITestCase):
    def test_get_compares_a_saved_simulation_without_creating_a_simulated_overall_score(self):
        user = get_user_model().objects.create_user(username="score-viewer", password="long-test-password", is_staff=True)
        material = Material.objects.create(sku="SCORE-SIM", name="Scenario motor", criticality="high")
        inventory = Inventory.objects.create(material=material, location="Scenario warehouse",
            quantity=Decimal("40"), reorder_point=Decimal("20"))
        simulation = DigitalTwinSimulation.objects.create(
            requested_by=user,
            scenario={"scenario_type": "supplier_failure", "entity_id": "supplier-1"},
            result={"status": "completed", "horizon_end": "2026-12-20", "material_projection": [{
                "material_id": str(material.pk), "sku": material.sku, "name": material.name, "unit": "units",
                "baseline": {"projected_available": "25"},
                "simulated": {"projected_available": "10"},
            }]},
        )
        self.client.force_authenticate(user)

        response = self.client.get(f"/api/resilience/score/?simulation_id={simulation.pk}")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        comparison = response.data["scenario_comparison"]
        self.assertEqual(comparison["inventory_buffer_comparison"]["baseline_score"], 100.0)
        self.assertEqual(comparison["inventory_buffer_comparison"]["simulated_score"], 0.0)
        self.assertIsNone(comparison["simulated_overall_resilience_score"])
        self.assertFalse(comparison["production_records_changed"])
        inventory.refresh_from_db()
        self.assertEqual(inventory.quantity, Decimal("40"))

    def test_post_records_a_versioned_score_snapshot_and_audit(self):
        user = get_user_model().objects.create_user(username="score-admin", password="long-test-password", is_staff=True)
        self.client.force_authenticate(user)
        response = self.client.post("/api/resilience/score/", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(ResilienceScoreSnapshot.objects.count(), 1)
        self.assertIn("methodology_version", response.data)
