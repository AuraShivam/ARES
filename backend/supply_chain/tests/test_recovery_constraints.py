from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from supply_chain.digital_twin.recovery import _simulate_procurement, _simulate_redistribution
from supply_chain.models import (
    Inventory, Material, PurchaseOrder, Shipment, Supplier, SupplierCapacity,
    SupplierContract, SupplierMaterial, SupplierQuote, Warehouse,
    WarehouseCapacity,
)


class RecoveryConstraintTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.failed = Supplier.objects.create(name="Failed source", code="FAIL")
        self.alternative = Supplier.objects.create(name="Alternative source", code="ALT")
        self.material = Material.objects.create(sku="M-REC", name="Recovery motor", unit="EA")
        self.warehouse = Warehouse.objects.create(code="WH-DEST", name="Destination")
        self.source_warehouse = Warehouse.objects.create(code="WH-SRC", name="Source")
        self.inventory = Inventory.objects.create(material=self.material, warehouse=self.source_warehouse,
                                                  location="Source", quantity=Decimal("100"), reorder_point=0)
        self.open_order = PurchaseOrder.objects.create(number="PO-FAILED", supplier=self.failed,
            material=self.material, quantity=Decimal("10"), status="approved",
            expected_date=timezone.localdate() + timedelta(days=10))
        history_order = PurchaseOrder.objects.create(number="PO-HISTORY", supplier=self.alternative,
            material=self.material, quantity=Decimal("20"), status="received",
            ordered_at=timezone.localdate() - timedelta(days=30), currency="USD", unit_price=Decimal("12"))
        Shipment.objects.create(reference="SH-HISTORY", purchase_order=history_order, origin="A",
            destination="B", eta=timezone.localdate() - timedelta(days=5),
            actual_delivery_date=timezone.localdate() - timedelta(days=4), status="delivered",
            delivery_outcome_verified=True, delivery_outcome_verified_at=now)
        self.profiles = {(self.material.pk, self.alternative.pk): [{
            "supplier": self.alternative, "shipment": Shipment.objects.get(reference="SH-HISTORY"),
            "order": history_order, "quantity": Decimal("20"), "unit_price": Decimal("12"),
            "currency": "USD", "lead_days": 26, "late": False,
        }]}
        self.scenario = {"scenario_type": "supplier_failure", "entity_id": str(self.failed.pk),
                         "horizon_days": 30}
        self.option = {"material_id": str(self.material.pk), "supplier_id": str(self.alternative.pk),
                       "quantity": Decimal("10"), "lead_time_days": 7, "source_reference": "buyer review"}
        self.projection = {"material_id": str(self.material.pk), "simulated": {
            "projected_available": "-10", "supply_only_available": None,
            "removed_on_hand": "0", "deferred_inbound": "10",
        }}

    def test_procurement_caps_quantity_to_current_verified_capacity(self):
        SupplierMaterial.objects.create(supplier=self.alternative, material=self.material,
            active=True, compatible=True, verified_at=timezone.now())
        SupplierCapacity.objects.create(supplier=self.alternative, material=self.material,
            available_quantity=Decimal("8"), reserved_quantity=Decimal("1"), unit="EA",
            verified_at=timezone.now())
        with self.assertRaisesRegex(ValueError, "verified net supplier capacity"):
            _simulate_procurement(self.scenario, self.option, {str(self.material.pk): self.material},
                {str(self.material.pk): self.projection}, self.profiles,
                timezone.localdate() + timedelta(days=30), 0)

    def test_procurement_uses_verified_quote_instead_of_operator_price(self):
        SupplierMaterial.objects.create(supplier=self.alternative, material=self.material,
            active=True, compatible=True, verified_at=timezone.now())
        SupplierCapacity.objects.create(supplier=self.alternative, material=self.material,
            available_quantity=Decimal("50"), unit="EA", verified_at=timezone.now())
        SupplierQuote.objects.create(supplier=self.alternative, material=self.material,
            unit_price=Decimal("4.2500"), currency="USD", additional_charges=Decimal("3"),
            quoted_at=timezone.now(), valid_until=timezone.now() + timedelta(days=10),
            verified_at=timezone.now(), source_name="verified-quote")
        option = {**self.option, "estimated_unit_cost": Decimal("100"), "currency": "USD"}
        result = _simulate_procurement(self.scenario, option, {str(self.material.pk): self.material},
            {str(self.material.pk): self.projection}, self.profiles,
            timezone.localdate() + timedelta(days=30), 0)
        self.assertEqual(result["metrics"]["estimated_cost"], "45.50")
        self.assertEqual(result["metrics"]["cost_basis"], "verified_current_supplier_quote")
        self.assertEqual(result["evidence"]["current_operational_terms"]["capacity"]["status"], "confirmed")

    def test_procurement_enforces_verified_contract_minimum(self):
        SupplierMaterial.objects.create(supplier=self.alternative, material=self.material,
            active=True, compatible=True, verified_at=timezone.now())
        SupplierContract.objects.create(supplier=self.alternative, material=self.material,
            contract_reference="C-1", minimum_order_quantity=Decimal("12"),
            valid_from=timezone.localdate() - timedelta(days=1), verified_at=timezone.now())
        with self.assertRaisesRegex(ValueError, "below the verified minimum"):
            _simulate_procurement(self.scenario, self.option, {str(self.material.pk): self.material},
                {str(self.material.pk): self.projection}, self.profiles,
                timezone.localdate() + timedelta(days=30), 0)

    def test_redistribution_respects_verified_destination_capacity(self):
        WarehouseCapacity.objects.create(warehouse=self.warehouse, material=self.material,
            capacity_quantity=Decimal("20"), reserved_quantity=Decimal("2"), unit="EA",
            verified_at=timezone.now(), source_name="warehouse-audit")
        with self.assertRaisesRegex(ValueError, "verified free destination capacity"):
            _simulate_redistribution(
                {"scenario_type": "material_shortage"}, None,
                {"material_id": str(self.material.pk), "source_warehouse_id": str(self.source_warehouse.pk),
                 "destination_warehouse_id": str(self.warehouse.pk), "quantity": Decimal("25"),
                 "transfer_days": 2, "source_reference": "warehouse review"},
                {str(self.material.pk): self.material}, {str(self.material.pk): self.projection},
                timezone.localdate() + timedelta(days=30), 0, {})


class RecoveryConstraintApiTests(APITestCase):
    def test_supplier_alternative_api_still_reports_unknown_capacity_as_conditional(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user(username="recovery-operator", password="long-test-password")
        self.client.force_authenticate(user)
        supplier = Supplier.objects.create(name="Unknown Co", code="UNKNOWN-REC")
        material = Material.objects.create(sku="M-UNKNOWN-REC", name="Unknown capacity material")
        SupplierMaterial.objects.create(supplier=supplier, material=material, verified_at=timezone.now())
        response = self.client.get("/api/suppliers/evaluate/", {
            "material_id": str(material.pk), "quantity": "10", "currency": "USD",
        })
        self.assertEqual(response.status_code, 200)
        candidate = response.data["candidates"][0]
        self.assertEqual(candidate["capacity"]["status"], "unknown")
        self.assertEqual(candidate["eligibility_status"], "conditional")
