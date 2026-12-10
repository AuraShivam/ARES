from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from supply_chain.demand_forecast import demand_forecast_report
from supply_chain.models import (
    Inventory,
    InventoryMovement,
    Material,
    PurchaseOrder,
    PurchaseOrderLine,
    Shipment,
    ShipmentLine,
    Supplier,
    Warehouse,
)
from supply_chain.predictive_evaluation import _demand_evaluation


class DemandForecastServiceTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.supplier = Supplier.objects.create(name="Forecast Supplier", code="FCST")
        self.material = Material.objects.create(sku="FCST-1", name="Forecast material", unit="EA")
        self.warehouse = Warehouse.objects.create(code="FCST-WH", name="Forecast warehouse")
        self.other_warehouse = Warehouse.objects.create(code="FCST-WH-2", name="Other warehouse")
        self.inventory = Inventory.objects.create(
            material=self.material, warehouse=self.warehouse, location="Forecast warehouse",
            quantity=Decimal("100"), reorder_point=Decimal("25"),
        )
        for days_ago in range(0, 91, 3):
            InventoryMovement.objects.create(
                inventory=self.inventory, movement_type="issue", quantity_delta=Decimal("-2"),
                occurred_at=self.today - timedelta(days=days_ago), reference=f"ISSUE-{days_ago}",
            )

    def test_material_forecast_includes_daily_demand_and_inventory_projection(self):
        report = demand_forecast_report(
            today=self.today, material_id=self.material.pk, horizon=7, include_projection=True,
        )

        material = report["materials"][0]
        self.assertTrue(material["forecast_available"])
        self.assertEqual(len(material["historical_daily"]), 30)
        self.assertEqual(len(material["forecast_daily"]), 7)
        self.assertEqual(len(material["inventory_projection_daily"]), 7)
        first_day = material["inventory_projection_daily"][0]
        self.assertEqual(
            first_day["projected_closing_inventory"],
            first_day["opening_inventory"] + first_day["confirmed_expected_receipts"] - first_day["forecast_consumption"],
        )
        self.assertEqual(report["scope"]["type"], "network")

    def test_warehouse_scope_uses_only_warehouse_movements_and_balance(self):
        other_inventory = Inventory.objects.create(
            material=self.material, warehouse=self.other_warehouse, location="Other warehouse",
            quantity=Decimal("20"), reorder_point=Decimal("5"),
        )
        InventoryMovement.objects.create(
            inventory=other_inventory, movement_type="issue", quantity_delta=Decimal("-50"),
            occurred_at=self.today - timedelta(days=1), reference="OTHER-ISSUE",
        )

        report = demand_forecast_report(
            today=self.today, warehouse_id=self.warehouse.pk, material_id=self.material.pk,
        )

        material = report["materials"][0]
        self.assertEqual(report["scope"]["type"], "warehouse")
        self.assertEqual(material["on_hand"], 100)
        self.assertEqual(material["consumption_days"], 31)
        self.assertTrue(material["forecast_available"])

    def test_warehouse_projection_excludes_unmapped_po_and_includes_explicit_shipment(self):
        order = PurchaseOrder.objects.create(
            number="FCST-PO", supplier=self.supplier, material=self.material,
            quantity=Decimal("40"), expected_date=self.today + timedelta(days=2), status="approved",
        )
        line = PurchaseOrderLine.objects.create(
            purchase_order=order, line_number=1, material=self.material,
            quantity=Decimal("40"), unit_price=Decimal("2.00"),
        )
        report_without_shipment = demand_forecast_report(
            today=self.today, warehouse_id=self.warehouse.pk, material_id=self.material.pk,
            horizon=7, include_projection=True,
        )
        excluded = report_without_shipment["materials"][0]
        self.assertEqual(excluded["inventory_projection_daily"][1]["confirmed_expected_receipts"], 0)
        self.assertTrue(any("lack a dated shipment allocation" in warning for warning in excluded["data_quality_warnings"]))

        shipment = Shipment.objects.create(
            reference="FCST-SH", purchase_order=order, origin="Supplier", destination="Forecast warehouse",
            destination_warehouse=self.warehouse, eta=self.today + timedelta(days=3), status="in_transit",
        )
        ShipmentLine.objects.create(shipment=shipment, purchase_order_line=line, quantity=Decimal("25"))
        report_with_shipment = demand_forecast_report(
            today=self.today, warehouse_id=self.warehouse.pk, material_id=self.material.pk,
            horizon=7, include_projection=True,
        )
        projection = report_with_shipment["materials"][0]["inventory_projection_daily"]
        self.assertEqual(projection[2]["confirmed_expected_receipts"], 25)


class DemandForecastApiTests(APITestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="forecast-reader", password="unused")
        self.client.force_authenticate(user)
        self.warehouse = Warehouse.objects.create(code="API-WH", name="API warehouse")
        self.material = Material.objects.create(sku="API-1", name="API material")

    def test_forecast_endpoint_accepts_scope_and_horizon_filters(self):
        response = self.client.get("/api/inventory/forecast/", {
            "warehouse_id": str(self.warehouse.pk),
            "material_id": str(self.material.pk),
            "horizon": "7",
            "include_projection": "true",
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["selected_horizon_days"], 7)
        self.assertTrue(response.data["projection_included"])
        self.assertEqual(response.data["scope"]["warehouse_id"], str(self.warehouse.pk))

    def test_forecast_endpoint_rejects_invalid_horizon_and_unknown_scope(self):
        invalid_horizon = self.client.get("/api/inventory/forecast/?horizon=14")
        self.assertEqual(invalid_horizon.status_code, status.HTTP_400_BAD_REQUEST)

        unknown_warehouse = self.client.get("/api/inventory/forecast/?warehouse_id=00000000-0000-0000-0000-000000000001")
        self.assertEqual(unknown_warehouse.status_code, status.HTTP_404_NOT_FOUND)


class RollingOriginDemandEvaluationTests(TestCase):
    def test_evaluation_reports_rolling_origins_for_network_and_warehouse(self):
        as_of = timezone.localdate()
        supplier = Supplier.objects.create(name="Evaluation Supplier", code="EVAL")
        warehouse = Warehouse.objects.create(code="EVAL-WH", name="Evaluation warehouse")
        created_before_origins = timezone.now() - timedelta(days=400)
        movements = []
        for material_index in range(3):
            material = Material.objects.create(sku=f"EVAL-{material_index}", name=f"Evaluation {material_index}")
            inventory = Inventory.objects.create(
                material=material, warehouse=warehouse, location=f"Evaluation {material_index}",
                quantity=Decimal("100"), reorder_point=Decimal("10"),
            )
            for days_ago in range(330, -1, -1):
                movements.append(InventoryMovement(
                    inventory=inventory, movement_type="issue", quantity_delta=Decimal("-1"),
                    occurred_at=as_of - timedelta(days=days_ago), reference=f"EVAL-{material_index}-{days_ago}",
                ))
        InventoryMovement.objects.bulk_create(movements)
        InventoryMovement.objects.all().update(created_at=created_before_origins)

        with patch("supply_chain.predictive_evaluation._fit_and_forecast", return_value=[1.0] * 90):
            result = _demand_evaluation(as_of)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["parameters"]["rolling_origin_offsets_days"], [150, 120, 90])
        self.assertEqual(len(result["metrics"]["rolling_origin"]["folds"]), 3)
        self.assertEqual(result["metrics"]["scope_metrics"]["network"]["status"], "completed")
        self.assertEqual(result["metrics"]["scope_metrics"]["warehouse"]["status"], "completed")
        self.assertEqual(result["metrics"]["scope_metrics"]["network"]["horizons"]["7"]["model"]["material_count"], 9)

        InventoryMovement.objects.all().update(created_at=timezone.now())
        with patch("supply_chain.predictive_evaluation._fit_and_forecast", return_value=[1.0] * 90):
            backfilled_result = _demand_evaluation(as_of)
        self.assertEqual(backfilled_result["status"], "insufficient_data")
        self.assertEqual(backfilled_result["metrics"]["readiness"]["network_materials_with_eligible_training_history"], 0)
