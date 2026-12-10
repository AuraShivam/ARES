from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from supply_chain.models import (
    AuditEvent,
    Carrier,
    Material,
    PurchaseOrder,
    PurchaseOrderLine,
    Shipment,
    ShipmentLine,
    ShipmentMilestone,
    Supplier,
    SupplierCapacity,
    SupplierContract,
    SupplierMaterial,
    SupplierQuote,
    Warehouse,
)
from supply_chain.digital_twin.graph import build_graph


User = get_user_model()


class SupplierLogisticsApiTests(APITestCase):
    def setUp(self):
        self.operator = User.objects.create_user(
            username="p1-operator", password="a-long-test-password-42", is_staff=True
        )
        self.client.force_authenticate(self.operator)
        self.supplier = Supplier.objects.create(name="North Parts", code="NORTH")
        self.material = Material.objects.create(sku="M-100", name="Motor", unit="EA")

    def make_order(self, number, quantity=Decimal("10"), supplier=None):
        supplier = supplier or self.supplier
        order = PurchaseOrder.objects.create(
            number=number, supplier=supplier, material=self.material,
            quantity=quantity, ordered_at=timezone.localdate() - timedelta(days=15),
            expected_date=timezone.localdate() - timedelta(days=5), status="approved",
        )
        line = PurchaseOrderLine.objects.create(
            purchase_order=order, line_number=1, material=self.material,
            quantity=quantity, unit_price=Decimal("12.50"),
        )
        return order, line

    def make_shipment(self, order, reference):
        return Shipment.objects.create(
            reference=reference, purchase_order=order, origin="North Parts",
            destination="Plant A", eta=timezone.localdate() - timedelta(days=5),
            status="delivered", actual_delivery_date=timezone.localdate() - timedelta(days=3),
            delivery_outcome_verified=True, delivery_outcome_verified_at=timezone.now(),
            delivery_outcome_verified_by="reviewer", delivery_outcome_evidence="Carrier proof reviewed",
        )

    def test_supplier_evaluation_does_not_claim_unknown_capacity(self):
        verified = SupplierMaterial.objects.create(
            supplier=self.supplier, material=self.material, compatible=True, active=True,
            verified_at=timezone.now(), lead_time_days=8, source_name="buyer-confirmed",
        )
        SupplierCapacity.objects.create(
            supplier=self.supplier, material=self.material, available_quantity=Decimal("80"),
            reserved_quantity=Decimal("20"), unit="EA", verified_at=timezone.now(),
            source_name="supplier-confirmed",
        )
        SupplierQuote.objects.create(
            supplier=self.supplier, material=self.material, unit_price=Decimal("4.2500"),
            currency="USD", quoted_at=timezone.now(), valid_until=timezone.now() + timedelta(days=7),
            verified_at=timezone.now(), source_name="signed-quote",
        )
        unknown = Supplier.objects.create(name="Unknown Capacity Co", code="UNKNOWN")
        SupplierMaterial.objects.create(
            supplier=unknown, material=self.material, compatible=True, active=True,
            verified_at=timezone.now(),
        )

        response = self.client.get(
            "/api/suppliers/evaluate/",
            {"material_id": str(self.material.pk), "quantity": "50", "currency": "USD"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        candidates = response.data["candidates"]
        first, second = candidates
        self.assertEqual(first["supplier"]["id"], str(self.supplier.pk))
        self.assertEqual(first["capacity"]["status"], "confirmed")
        self.assertEqual(first["capacity"]["net_quantity"], "60.00")
        self.assertTrue(first["eligible_for_requested_quantity"])
        self.assertEqual(first["quote"]["unit_price"], "4.2500")
        self.assertEqual(second["capacity"]["status"], "unknown")
        self.assertIsNone(second["capacity"]["net_quantity"])
        self.assertEqual(second["eligibility_status"], "conditional")
        self.assertFalse(second["eligible_for_requested_quantity"])

    def test_verified_contract_limits_and_price_are_used_in_evaluation(self):
        SupplierMaterial.objects.create(
            supplier=self.supplier, material=self.material, compatible=True, active=True,
            verified_at=timezone.now(),
        )
        SupplierCapacity.objects.create(
            supplier=self.supplier, material=self.material, available_quantity=Decimal("100"),
            unit="EA", verified_at=timezone.now(),
        )
        contract = self.client.post("/api/supplier-contracts/", {
            "supplier": str(self.supplier.pk), "material": str(self.material.pk),
            "contract_reference": "FRAME-2026-01", "valid_from": (timezone.localdate() - timedelta(days=1)).isoformat(),
            "valid_until": (timezone.localdate() + timedelta(days=30)).isoformat(),
            "minimum_order_quantity": "60", "maximum_order_quantity": "90",
            "agreed_unit_price": "3.2500", "currency": "USD", "active": True,
            "verified_at": timezone.now().isoformat(), "source_name": "signed-contract",
        }, format="json")
        self.assertEqual(contract.status_code, status.HTTP_201_CREATED, contract.data)
        self.assertEqual(SupplierContract.objects.get(pk=contract.data["id"]).contract_reference, "FRAME-2026-01")

        too_small = self.client.get("/api/suppliers/evaluate/", {
            "material_id": str(self.material.pk), "quantity": "50", "currency": "USD",
        })
        self.assertEqual(too_small.data["candidates"][0]["eligibility_status"], "ineligible")
        self.assertEqual(too_small.data["candidates"][0]["minimum_order_quantity"], "60.00")

        suitable = self.client.get("/api/suppliers/evaluate/", {
            "material_id": str(self.material.pk), "quantity": "75", "currency": "USD",
        })
        candidate = suitable.data["candidates"][0]
        self.assertEqual(candidate["eligibility_status"], "eligible")
        self.assertEqual(candidate["contract"]["reference"], "FRAME-2026-01")
        self.assertEqual(candidate["price_comparison"]["source"], "verified active contract")
        self.assertEqual(candidate["price_comparison"]["estimated_total_cost"], "243.75")

    def test_shipment_allocations_are_bounded_across_split_shipments(self):
        order, line = self.make_order("PO-SPLIT", Decimal("10"))
        first = self.make_shipment(order, "SH-SPLIT-1")
        second = self.make_shipment(order, "SH-SPLIT-2")
        third = self.make_shipment(order, "SH-SPLIT-3")

        for shipment, quantity in ((first, "6"), (second, "4")):
            response = self.client.post("/api/shipment-lines/", {
                "shipment": str(shipment.pk),
                "purchase_order_line": str(line.pk),
                "quantity": quantity,
                "unit": "EA",
            }, format="json")
            self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

        mismatched_unit = self.client.post("/api/shipment-lines/", {
            "shipment": str(third.pk), "purchase_order_line": str(line.pk),
            "quantity": "1", "unit": "KG",
        }, format="json")
        self.assertEqual(mismatched_unit.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("unit", mismatched_unit.data)

        overflow = self.client.post("/api/shipment-lines/", {
            "shipment": str(third.pk),
            "purchase_order_line": str(line.pk),
            "quantity": "1",
            "unit": "EA",
        }, format="json")
        self.assertEqual(overflow.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("quantity", overflow.data)
        self.assertEqual(ShipmentLine.objects.filter(purchase_order_line=line).count(), 2)

    def test_shipment_milestone_source_events_are_idempotent(self):
        order, _ = self.make_order("PO-MILESTONE")
        shipment = self.make_shipment(order, "SH-MILESTONE")
        payload = {
            "shipment": str(shipment.pk), "event_type": "in_transit",
            "occurred_at": timezone.now().isoformat(), "source_name": "carrier-feed",
            "source_event_id": "evt-100", "details": "Departed origin",
        }
        first = self.client.post("/api/shipment-milestones/", payload, format="json")
        second = self.client.post("/api/shipment-milestones/", payload, format="json")
        self.assertEqual(first.status_code, status.HTTP_201_CREATED, first.data)
        self.assertEqual(second.status_code, status.HTTP_200_OK, second.data)
        self.assertEqual(first.data["id"], second.data["id"])
        self.assertEqual(ShipmentMilestone.objects.filter(shipment=shipment).count(), 1)
        self.assertEqual(AuditEvent.objects.filter(entity_type="supply_chain.shipmentmilestone", action="create").count(), 1)

    def test_carrier_performance_uses_linked_verified_shipments_and_milestones(self):
        order, _ = self.make_order("PO-CARRIER")
        shipment = self.make_shipment(order, "SH-CARRIER")
        carrier = Carrier.objects.create(name="North Freight", identifier="NF-1")
        shipment.carrier_record = carrier
        shipment.save(update_fields=["carrier_record", "updated_at"])
        now = timezone.now()
        ShipmentMilestone.objects.create(shipment=shipment, event_type="dispatched", occurred_at=now - timedelta(hours=48))
        ShipmentMilestone.objects.create(shipment=shipment, event_type="delivered", occurred_at=now)

        response = self.client.get(f"/api/carriers/{carrier.pk}/performance/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["total_verified_deliveries"], 1)
        self.assertEqual(response.data["delayed_deliveries"], 1)
        self.assertEqual(response.data["average_observed_transit_hours"], "48.0")

    def test_quality_and_delivery_performance_use_verified_records(self):
        order, line = self.make_order("PO-QUALITY", Decimal("10"))
        shipment = self.make_shipment(order, "SH-QUALITY")
        ShipmentLine.objects.create(shipment=shipment, purchase_order_line=line, quantity=Decimal("10"), unit="EA")
        self.client.force_authenticate(user=User.objects.create_user(
            username="not-approver", password="a-long-test-password-42"
        ))
        forbidden = self.client.post("/api/shipment-quality-records/", {
            "shipment_line": str(shipment.lines.get().pk),
            "inspection_reference": "QC-1", "inspected_quantity": "10",
            "accepted_quantity": "8", "rejected_quantity": "2",
            "inspected_at": timezone.now().isoformat(), "evidence": "Inspection report",
        }, format="json")
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.operator)
        quality = self.client.post("/api/shipment-quality-records/", {
            "shipment_line": str(shipment.lines.get().pk),
            "inspection_reference": "QC-1", "inspected_quantity": "10",
            "accepted_quantity": "8", "rejected_quantity": "2",
            "inspected_at": timezone.now().isoformat(), "evidence": "Inspection report",
        }, format="json")
        self.assertEqual(quality.status_code, status.HTTP_201_CREATED, quality.data)
        self.assertEqual(quality.data["verified_by"], self.operator.username)
        retained_line = self.client.delete(f"/api/shipment-lines/{shipment.lines.get().pk}/")
        retained_shipment = self.client.delete(f"/api/shipments/{shipment.pk}/")
        self.assertEqual(retained_line.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(retained_shipment.status_code, status.HTTP_400_BAD_REQUEST)

        performance = self.client.get(f"/api/suppliers/{self.supplier.pk}/performance/")
        self.assertEqual(performance.status_code, status.HTTP_200_OK)
        self.assertEqual(performance.data["total_verified_deliveries"], 1)
        self.assertEqual(performance.data["delayed_deliveries"], 1)
        self.assertEqual(performance.data["average_delay_days"], "2.0")
        self.assertEqual(performance.data["quality_acceptance_rate_percent"], "80.0")

    def test_legacy_shipment_string_endpoints_remain_accepted(self):
        order, _ = self.make_order("PO-LEGACY")
        response = self.client.post("/api/shipments/", {
            "reference": "SH-LEGACY", "purchase_order": str(order.pk),
            "origin": "Unmapped origin", "destination": "Unmapped destination",
            "status": "planned",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(response.data["origin"], "Unmapped origin")
        self.assertIsNone(response.data["origin_warehouse"])
        self.assertIsNone(response.data["destination_warehouse"])

    def test_explicit_shipment_relationships_and_allocations_reach_digital_twin(self):
        origin = Warehouse.objects.create(name="Origin Site", code="ORIGIN")
        destination = Warehouse.objects.create(name="Destination Site", code="DEST")
        order, line = self.make_order("PO-EXPLICIT")
        response = self.client.post("/api/shipments/", {
            "reference": "SH-EXPLICIT", "purchase_order": str(order.pk),
            "origin": "Legacy origin label", "destination": "Legacy destination label",
            "origin_warehouse": str(origin.pk), "destination_warehouse": str(destination.pk),
            "status": "planned",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        shipment_id = response.data["id"]
        allocation = self.client.post("/api/shipment-lines/", {
            "shipment": shipment_id, "purchase_order_line": str(line.pk),
            "quantity": "5", "unit": "EA",
        }, format="json")
        self.assertEqual(allocation.status_code, status.HTTP_201_CREATED, allocation.data)

        graph = build_graph()
        shipment_node_id = f"shipment:{shipment_id}"
        edges = [edge for edge in graph["edges"] if edge["source"] == shipment_node_id]
        self.assertTrue(any(edge["target"] == f"warehouse:{origin.pk}" and edge["type"] == "origin" and edge["metadata"]["resolution"] == "explicit foreign key" for edge in edges))
        self.assertTrue(any(edge["target"] == f"warehouse:{destination.pk}" and edge["type"] == "destination" and edge["metadata"]["resolution"] == "explicit foreign key" for edge in edges))
        self.assertTrue(any(edge["target"] == f"material:{self.material.pk}" and edge["type"] == "allocates" and edge["metadata"]["allocated_quantity"] == "5.00" for edge in edges))

    def test_unprivileged_user_cannot_mark_capacity_verified(self):
        viewer = User.objects.create_user(username="p1-viewer", password="a-long-test-password-42")
        self.client.force_authenticate(viewer)
        response = self.client.post("/api/supplier-capacities/", {
            "supplier": str(self.supplier.pk), "material": str(self.material.pk),
            "available_quantity": "20", "reserved_quantity": "0", "unit": "EA",
            "verified_at": timezone.now().isoformat(), "source_name": "supplier-feed",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("verified_at", response.data)
