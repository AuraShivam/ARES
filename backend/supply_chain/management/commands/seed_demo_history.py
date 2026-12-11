"""Create an isolated, clearly synthetic 12-month ARES demonstration dataset."""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from supply_chain.models import (
    Carrier, Disruption, Inventory, InventoryMovement, Material, Organization,
    OrganizationMembership, PurchaseOrder, PurchaseOrderLine, Shipment,
    ShipmentLine, ShipmentMilestone, Supplier, SupplierCapacity, SupplierMaterial,
    SupplierQuote, Warehouse, WarehouseCapacity,
)
from supply_chain.tenant_context import organization_scope


SOURCE = "ARES_SYNTHETIC_DEMO"
ORGANIZATION_SLUG = "ares-synthetic-demo"


class Command(BaseCommand):
    help = "Seed a separate synthetic organization with coherent 12-month movement and delivery history."

    def add_arguments(self, parser):
        parser.add_argument("--confirm-synthetic", action="store_true", help="Confirm synthetic records may be generated.")
        parser.add_argument("--username", help="Add this existing user as demo-organization administrator; defaults to active staff users.")

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.ARES_ALLOW_SYNTHETIC_DATA or not options["confirm_synthetic"]:
            raise CommandError("Synthetic data is disabled. Set ARES_ALLOW_SYNTHETIC_DATA=true in the isolated demo environment and pass --confirm-synthetic.")

        User = get_user_model()
        if options["username"]:
            users = list(User.objects.filter(username=options["username"], is_active=True))
            if not users:
                raise CommandError("The requested active username was not found.")
        else:
            users = list(User.objects.filter(is_active=True, is_staff=True))
        if not users:
            raise CommandError("Create an active staff account first or pass --username.")

        organization, _ = Organization.objects.get_or_create(
            slug=ORGANIZATION_SLUG,
            defaults={"name": "ARES Synthetic Demonstration", "active": True, "is_demo": True},
        )
        if not organization.is_demo:
            raise CommandError("The reserved synthetic-demo organization slug belongs to a non-demo organization.")
        organization.active = True
        organization.name = "ARES Synthetic Demonstration"
        organization.save(update_fields=["active", "name", "updated_at"])
        for user in users:
            OrganizationMembership.objects.update_or_create(
                organization=organization, user=user,
                defaults={"role": "organization_admin", "active": True},
            )

        with organization_scope(organization.pk):
            self._seed_records()
        self.stdout.write(self.style.SUCCESS(
            "Synthetic ARES history is ready in the separate 'ARES Synthetic Demonstration' organization. "
            "Switch to that organization in the dashboard; generated records are marked ARES_SYNTHETIC_DEMO."
        ))

    def _seed_records(self):
        now = timezone.now()
        suppliers = []
        for index, (code, name, country, days) in enumerate([
            ("SYN-SUP-01", "Demo North Components", "Germany", 12),
            ("SYN-SUP-02", "Demo Pacific Materials", "Taiwan", 24),
            ("SYN-SUP-03", "Demo Alpine Industrial", "Austria", 16),
        ], start=1):
            supplier, _ = Supplier.objects.update_or_create(code=code, defaults={
                "name": name, "country": country, "region": "Synthetic demo", "risk_score": 12 + index * 13,
                "lead_time_days": days, "status": "active", "source_name": SOURCE, "source_key": code,
            })
            suppliers.append(supplier)

        materials = []
        for index, (sku, name, unit) in enumerate([
            ("SYN-MTR-01", "Demo drive motor", "EA"),
            ("SYN-RES-02", "Demo engineering resin", "KG"),
            ("SYN-CTL-03", "Demo control module", "EA"),
        ]):
            material, _ = Material.objects.update_or_create(sku=sku, defaults={
                "name": name, "category": "Synthetic demonstration", "unit": unit,
                "criticality": "high" if index < 2 else "medium", "preferred_supplier": suppliers[index],
                "source_name": SOURCE, "source_key": sku,
            })
            materials.append(material)

        warehouses = []
        for code, name, country, lat, lon in [
            ("SYN-WH-01", "Demo Hamburg distribution center", "Germany", "53.5511", "9.9937"),
            ("SYN-WH-02", "Demo Singapore hub", "Singapore", "1.3521", "103.8198"),
        ]:
            warehouse, _ = Warehouse.objects.update_or_create(code=code, defaults={
                "name": name, "country": country, "region": "Synthetic demo", "latitude": Decimal(lat),
                "longitude": Decimal(lon), "active": True, "source_name": SOURCE, "source_key": code,
            })
            warehouses.append(warehouse)

        carrier, _ = Carrier.objects.update_or_create(identifier="SYN-CARRIER-01", defaults={
            "name": "Demo Freight Network", "service_type": "Synthetic multimodal service", "active": True,
            "verified_at": now, "source_name": SOURCE, "source_key": "SYN-CARRIER-01",
        })

        for material_index, material in enumerate(materials):
            for supplier_index, supplier in enumerate(suppliers):
                SupplierMaterial.objects.update_or_create(
                    supplier=supplier, material=material,
                    defaults={"compatible": True, "active": True, "minimum_order_quantity": Decimal("50"),
                              "maximum_order_quantity": Decimal("2000"), "lead_time_days": 12 + supplier_index * 6,
                              "verified_at": now, "source_name": SOURCE,
                              "source_key": f"qualification:{supplier.pk}:{material.pk}"},
                )
                self._upsert_source(SupplierCapacity, f"capacity:{supplier.pk}:{material.pk}", {
                    "supplier": supplier, "material": material, "available_quantity": Decimal("1500"),
                    "reserved_quantity": Decimal("100"), "unit": material.unit, "verified_at": now,
                    "effective_at": now - timedelta(days=1), "expires_at": now + timedelta(days=30),
                })
            self._upsert_source(SupplierQuote, f"quote:{suppliers[material_index].pk}:{material.pk}", {
                "supplier": suppliers[material_index], "material": material,
                "unit_price": Decimal("85.00") + Decimal(material_index * 20), "currency": "USD",
                "quoted_at": now, "valid_until": now + timedelta(days=30), "verified_at": now,
            })

        today = timezone.localdate()
        start = today - timedelta(days=364)
        for material_index, material in enumerate(materials):
            warehouse = warehouses[material_index % len(warehouses)]
            location = warehouse.name
            opening = Decimal("420") + Decimal(material_index * 80)
            balance = opening
            inventory, _ = Inventory.objects.update_or_create(
                material=material, location=location,
                defaults={"warehouse": warehouse, "quantity": opening, "reorder_point": Decimal("180"),
                          "unit_cost": Decimal("85.00") + Decimal(material_index * 20),
                          "source_name": SOURCE, "source_key": f"inventory:{material.sku}:{warehouse.code}"},
            )
            self._upsert_movement(inventory, f"opening:{material.sku}", "adjustment", opening, balance, start - timedelta(days=1), "Opening synthetic balance")

            for week in range(52):
                movement_date = start + timedelta(days=week * 7)
                consumption = Decimal(18 + ((week + material_index * 3) % 8))
                balance -= consumption
                if balance < 0:
                    raise CommandError("Synthetic history generator would create a negative stock balance.")
                self._upsert_movement(inventory, f"issue:{material.sku}:{week:02d}", "issue", -consumption, balance,
                                      movement_date, "Synthetic weekly material consumption")

                if week in {4, 12, 20, 28, 36, 44}:
                    order_number = f"SYN-PO-{material.sku}-{week:02d}"
                    ordered_at = movement_date - timedelta(days=18)
                    received_at = movement_date + timedelta(days=week % 3)
                    order_quantity = Decimal("260")
                    supplier = suppliers[(material_index + week // 8) % len(suppliers)]
                    po, _ = PurchaseOrder.objects.update_or_create(number=order_number, defaults={
                        "supplier": supplier, "material": material, "quantity": order_quantity,
                        "ordered_at": ordered_at, "expected_date": movement_date,
                        "status": "received", "currency": "USD", "unit_price": Decimal("85.00") + Decimal(material_index * 20),
                        "source_name": SOURCE, "source_key": order_number,
                    })
                    po_line, _ = PurchaseOrderLine.objects.update_or_create(
                        purchase_order=po, line_number=1,
                        defaults={"material": material, "quantity": order_quantity, "received_quantity": order_quantity,
                                  "unit_price": po.unit_price},
                    )
                    eta = movement_date
                    actual = received_at
                    shipment_ref = f"SYN-SHP-{material.sku}-{week:02d}"
                    shipment, _ = Shipment.objects.update_or_create(reference=shipment_ref, defaults={
                        "purchase_order": po, "origin": supplier.country, "destination": warehouse.name,
                        "destination_warehouse": warehouse, "carrier": carrier.name, "carrier_record": carrier,
                        "eta": eta, "actual_delivery_date": actual, "delivery_outcome_verified": True,
                        "delivery_outcome_verified_at": now, "delivery_outcome_verified_by": "ARES synthetic generator",
                        "delivery_outcome_evidence": "Synthetic training example; not an operational delivery record.",
                        "status": "delivered", "risk_score": 10 + (week % 5) * 7,
                        "source_name": SOURCE, "source_key": shipment_ref,
                    })
                    ShipmentLine.objects.update_or_create(
                        shipment=shipment, purchase_order_line=po_line,
                        defaults={"quantity": order_quantity, "unit": material.unit, "source_name": SOURCE,
                                  "source_key": f"shipment-line:{shipment_ref}"},
                    )
                    for milestone_type, occurred_at, source_event_id in [
                        ("dispatched", self._aware_at(ordered_at), f"{shipment_ref}:dispatch"),
                        ("delivered", self._aware_at(actual), f"{shipment_ref}:delivered"),
                    ]:
                        ShipmentMilestone.objects.update_or_create(
                            shipment=shipment, source_name=SOURCE, source_event_id=source_event_id,
                            defaults={"event_type": milestone_type, "occurred_at": occurred_at,
                                      "location": warehouse.name if milestone_type == "delivered" else supplier.country,
                                      "details": "Synthetic demonstration milestone."},
                        )
                    balance += order_quantity
                    self._upsert_movement(inventory, f"receipt:{material.sku}:{week:02d}", "receipt", order_quantity,
                                          balance, actual, "Synthetic receipt linked to completed purchase order", po)

            inventory.quantity = balance
            inventory.save(update_fields=["quantity", "updated_at"])

        for warehouse in warehouses:
            for material in materials:
                self._upsert_source(WarehouseCapacity, f"warehouse-capacity:{warehouse.pk}:{material.pk}", {
                    "warehouse": warehouse, "material": material, "capacity_quantity": Decimal("2500"),
                    "reserved_quantity": Decimal("300"), "unit": material.unit, "verified_at": now,
                    "effective_at": now - timedelta(days=1), "expires_at": now + timedelta(days=365),
                })

        disruption, _ = Disruption.objects.update_or_create(
            source_name=SOURCE, source_key="scenario:synthetic-flood-supplier-01", defaults={
                "title": "Synthetic flood scenario near a demo supplier", "disruption_type": "flood",
                "description": "Synthetic scenario for demonstrating risk and response workflows. Not a GDACS event.",
                "affected_region": "Demo Central Europe", "severity": "high", "status": "open",
                "confidence": 70, "affected_supplier": suppliers[0],
            },
        )
        self.stdout.write(f"Seeded {len(materials)} materials, {len(suppliers)} suppliers, 52 weeks of issues per material, linked receipt shipments, and disruption {disruption.pk}.")

    @staticmethod
    def _aware_at(value):
        return timezone.make_aware(datetime.combine(value, time.min), timezone.get_current_timezone())

    @staticmethod
    def _upsert_source(model, source_key, defaults):
        record = model.objects.filter(source_name=SOURCE, source_key=source_key).first()
        if record is None:
            return model.objects.create(source_name=SOURCE, source_key=source_key, **defaults)
        for field, value in defaults.items():
            setattr(record, field, value)
        record.save()
        return record

    @staticmethod
    def _upsert_movement(inventory, source_key, movement_type, delta, balance, occurred_at, notes, purchase_order=None):
        values = {"inventory": inventory, "purchase_order": purchase_order, "movement_type": movement_type,
                  "quantity_delta": delta, "balance_after": balance, "occurred_at": occurred_at,
                  "reference": source_key[:80], "notes": notes, "actor": "ARES synthetic generator"}
        movement = InventoryMovement.objects.filter(source_name=SOURCE, source_key=source_key).first()
        if movement is None:
            InventoryMovement.objects.create(source_name=SOURCE, source_key=source_key, **values)
        else:
            for field, value in values.items():
                setattr(movement, field, value)
            movement.save()
