import json
from decimal import Decimal
from hashlib import sha1

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers
from .geospatial import MAX_ROUTE_GEOMETRY_POSITIONS, normalize_geojson_geometry

from .models import (
    AuditEvent, Disruption, DisruptionImpactOutcome, Inventory, InventoryMovement, Material, PurchaseOrder,
    NotificationDelivery, PurchaseOrderLine, ResponseAction, ResponseActionExecution,
    ResponsePlan, RiskAlert, RiskAssessmentSnapshot, RiskOutcome, Shipment, Supplier, Warehouse,
    PredictiveEvaluationRun, ResponsePlanEffectivenessReview, ShipmentRiskPredictionSnapshot,
    Carrier, DistributionDestination, ShipmentLine, ShipmentMilestone, ShipmentQualityRecord,
    SupplierCapacity, SupplierContract, SupplierMaterial, SupplierQuote, SupplyChainLocation,
    WarehouseCapacity,
)


class SupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Supplier
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at")

    def validate(self, attrs):
        latitude = attrs.get("latitude", getattr(self.instance, "latitude", None))
        longitude = attrs.get("longitude", getattr(self.instance, "longitude", None))
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError({"latitude": "Provide latitude and longitude together."})
        return attrs


class MaterialSerializer(serializers.ModelSerializer):
    preferred_supplier_name = serializers.CharField(source="preferred_supplier.name", read_only=True, default=None)

    class Meta:
        model = Material
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at")


class WarehouseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Warehouse
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at")

    def validate(self, attrs):
        latitude = attrs.get("latitude", getattr(self.instance, "latitude", None))
        longitude = attrs.get("longitude", getattr(self.instance, "longitude", None))
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError({"latitude": "Provide latitude and longitude together."})
        return attrs


class SourceTrackedSerializer(serializers.ModelSerializer):
    class Meta:
        fields = "__all__"
        read_only_fields = ("created_at", "updated_at")

    def validate(self, attrs):
        verified_at = attrs.get("verified_at")
        if verified_at is not None:
            request = self.context.get("request")
            user = getattr(request, "user", None)
            if not user or not user.is_authenticated or not (
                user.is_staff or user.groups.filter(name="ares_approvers").exists()
            ):
                raise serializers.ValidationError({"verified_at": "Only an ARES approver can mark a supplier or logistics source record verified."})
            if verified_at > timezone.now():
                raise serializers.ValidationError({"verified_at": "A source record cannot be verified in the future."})
        return attrs


class SupplyChainLocationSerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = SupplyChainLocation

    def validate(self, attrs):
        latitude = attrs.get("latitude", getattr(self.instance, "latitude", None))
        longitude = attrs.get("longitude", getattr(self.instance, "longitude", None))
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError({"latitude": "Provide latitude and longitude together."})
        return super().validate(attrs)


class SupplierMaterialSerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = SupplierMaterial

    def validate(self, attrs):
        minimum = attrs.get("minimum_order_quantity", getattr(self.instance, "minimum_order_quantity", None))
        maximum = attrs.get("maximum_order_quantity", getattr(self.instance, "maximum_order_quantity", None))
        start = attrs.get("effective_from", getattr(self.instance, "effective_from", None))
        end = attrs.get("effective_until", getattr(self.instance, "effective_until", None))
        if minimum is not None and maximum is not None and maximum < minimum:
            raise serializers.ValidationError({"maximum_order_quantity": "Maximum quantity must be at least the minimum quantity."})
        if start and end and end < start:
            raise serializers.ValidationError({"effective_until": "Validity cannot end before it starts."})
        return super().validate(attrs)


class SupplierCapacitySerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = SupplierCapacity

    def validate(self, attrs):
        material = attrs.get("material", getattr(self.instance, "material", None))
        unit = attrs.get("unit", getattr(self.instance, "unit", ""))
        if material and not unit:
            attrs["unit"] = material.unit
        elif material and unit.casefold() != material.unit.casefold():
            raise serializers.ValidationError({"unit": "Capacity must use the material's recorded unit; ARES does not convert units."})
        available = attrs.get("available_quantity", getattr(self.instance, "available_quantity", None))
        reserved = attrs.get("reserved_quantity", getattr(self.instance, "reserved_quantity", Decimal("0")))
        if available is not None and reserved > available:
            raise serializers.ValidationError({"reserved_quantity": "Reserved quantity cannot exceed known available capacity."})
        return super().validate(attrs)


class SupplierQuoteSerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = SupplierQuote

    def validate(self, attrs):
        quoted = attrs.get("quoted_at", getattr(self.instance, "quoted_at", None))
        expires = attrs.get("valid_until", getattr(self.instance, "valid_until", None))
        currency = attrs.get("currency", getattr(self.instance, "currency", "USD"))
        if quoted and expires and expires < quoted:
            raise serializers.ValidationError({"valid_until": "Quote validity cannot end before it was quoted."})
        if len(currency) != 3 or not currency.isalpha():
            raise serializers.ValidationError({"currency": "Provide a three-letter currency code."})
        attrs["currency"] = currency.upper()
        return super().validate(attrs)


class SupplierContractSerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = SupplierContract

    def validate(self, attrs):
        minimum = attrs.get("minimum_order_quantity", getattr(self.instance, "minimum_order_quantity", None))
        maximum = attrs.get("maximum_order_quantity", getattr(self.instance, "maximum_order_quantity", None))
        start = attrs.get("valid_from", getattr(self.instance, "valid_from", None))
        end = attrs.get("valid_until", getattr(self.instance, "valid_until", None))
        currency = attrs.get("currency", getattr(self.instance, "currency", ""))
        price = attrs.get("agreed_unit_price", getattr(self.instance, "agreed_unit_price", None))
        if minimum is not None and maximum is not None and maximum < minimum:
            raise serializers.ValidationError({"maximum_order_quantity": "Maximum quantity must be at least the minimum quantity."})
        if start and end and end < start:
            raise serializers.ValidationError({"valid_until": "Contract validity cannot end before it starts."})
        if price is not None and not currency:
            raise serializers.ValidationError({"currency": "A currency is required when an agreed price is recorded."})
        if currency and (len(currency) != 3 or not currency.isalpha()):
            raise serializers.ValidationError({"currency": "Provide a three-letter currency code."})
        if currency:
            attrs["currency"] = currency.upper()
        return super().validate(attrs)


class WarehouseCapacitySerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = WarehouseCapacity

    def validate(self, attrs):
        material = attrs.get("material", getattr(self.instance, "material", None))
        unit = attrs.get("unit", getattr(self.instance, "unit", ""))
        if material and not unit:
            attrs["unit"] = material.unit
        elif material and unit.casefold() != material.unit.casefold():
            raise serializers.ValidationError({"unit": "Material-specific warehouse capacity must use the material's recorded unit."})
        elif not material and not unit:
            raise serializers.ValidationError({"unit": "Provide a unit for warehouse capacity that is not material-specific."})
        capacity = attrs.get("capacity_quantity", getattr(self.instance, "capacity_quantity", None))
        reserved = attrs.get("reserved_quantity", getattr(self.instance, "reserved_quantity", Decimal("0")))
        if capacity is not None and reserved > capacity:
            raise serializers.ValidationError({"reserved_quantity": "Reserved quantity cannot exceed warehouse capacity."})
        return super().validate(attrs)


class DistributionDestinationSerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = DistributionDestination


class CarrierSerializer(SourceTrackedSerializer):
    class Meta(SourceTrackedSerializer.Meta):
        model = Carrier


class SupplierEvaluationQuerySerializer(serializers.Serializer):
    material_id = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    warehouse_id = serializers.UUIDField(required=False)
    currency = serializers.RegexField(regex=r"^[A-Za-z]{3}$", required=False, default="USD")


def _warehouse_code_for_label(location):
    clean_name = location.strip()
    return f"LOC-{sha1(clean_name.casefold().encode('utf-8')).hexdigest()[:12].upper()}"


def _warehouse_for_label(location):
    clean_name = location.strip()
    code = _warehouse_code_for_label(clean_name)
    warehouse, _ = Warehouse.objects.get_or_create(code=code, defaults={"name": clean_name})
    return warehouse


class InventorySerializer(serializers.ModelSerializer):
    material_sku = serializers.CharField(source="material.sku", read_only=True)
    material_name = serializers.CharField(source="material.name", read_only=True)
    warehouse_name = serializers.CharField(source="warehouse.name", read_only=True, default=None)
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True, default=None)
    below_reorder_point = serializers.BooleanField(read_only=True)
    location = serializers.CharField(required=False, allow_blank=True)
    warehouse = serializers.PrimaryKeyRelatedField(queryset=Warehouse.objects.all(), required=False, allow_null=True)

    class Meta:
        model = Inventory
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Bind related-object choices after the authenticated request has selected
        # its organization; class-level querysets would capture the default org.
        self.fields["warehouse"].queryset = Warehouse.objects.all()

    def validate(self, attrs):
        warehouse = attrs.get("warehouse", getattr(self.instance, "warehouse", None))
        location = attrs.get("location", getattr(self.instance, "location", ""))
        if "location" in attrs:
            location = location.strip()
            attrs["location"] = location
            if self.instance and "warehouse" not in attrs and location == self.instance.location:
                warehouse = self.instance.warehouse
            elif "warehouse" not in attrs:
                warehouse = Warehouse.objects.filter(code=_warehouse_code_for_label(location)).first() if location else None
        material = attrs.get("material", getattr(self.instance, "material", None))
        if not warehouse and not location:
            raise serializers.ValidationError({"warehouse": "Choose a warehouse or provide a legacy location label."})
        if warehouse and not warehouse.active and (self.instance is None or warehouse.pk != self.instance.warehouse_id):
            raise serializers.ValidationError({"warehouse": "Inactive warehouses cannot receive new inventory balances."})
        effective_location = location or (warehouse.name if warehouse else "")
        if "warehouse" in attrs and warehouse and "location" not in attrs:
            effective_location = warehouse.name
        if material and effective_location:
            duplicate_location = Inventory.objects.filter(material=material, location=effective_location)
            if self.instance:
                duplicate_location = duplicate_location.exclude(pk=self.instance.pk)
            if duplicate_location.exists():
                raise serializers.ValidationError({"location": "This material already has a balance at that location."})
        if material and warehouse:
            duplicate = Inventory.objects.filter(material=material, warehouse=warehouse)
            if self.instance:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                raise serializers.ValidationError({"warehouse": "This material already has a balance at that warehouse."})
        return attrs

    def _resolve_warehouse(self, validated_data):
        warehouse = validated_data.get("warehouse")
        location = validated_data.get("location", "")
        if warehouse is None and location:
            warehouse = _warehouse_for_label(location)
            validated_data["warehouse"] = warehouse
        if warehouse and not location:
            validated_data["location"] = warehouse.name
        return validated_data

    def create(self, validated_data):
        return super().create(self._resolve_warehouse(validated_data))

    def update(self, instance, validated_data):
        return super().update(instance, self._resolve_warehouse(validated_data))


class PurchaseOrderLineSerializer(serializers.ModelSerializer):
    line_number = serializers.IntegerField(required=False, min_value=1, max_value=32767)
    material_sku = serializers.CharField(source="material.sku", read_only=True)
    material_name = serializers.CharField(source="material.name", read_only=True)
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrderLine
        fields = "__all__"
        read_only_fields = ("purchase_order", "created_at", "updated_at")

    def get_line_total(self, obj):
        return str(obj.line_total)

    def validate(self, attrs):
        quantity = attrs.get("quantity", getattr(self.instance, "quantity", None))
        received = attrs.get("received_quantity", getattr(self.instance, "received_quantity", Decimal("0")))
        if quantity is not None and received > quantity:
            raise serializers.ValidationError({"received_quantity": "Received quantity cannot exceed the ordered quantity."})
        return attrs


class PurchaseOrderSerializer(serializers.ModelSerializer):
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    material_sku = serializers.CharField(source="material.sku", read_only=True)
    lines = PurchaseOrderLineSerializer(many=True, required=False)
    material = serializers.PrimaryKeyRelatedField(queryset=Material.objects.all(), required=False)
    quantity = serializers.DecimalField(max_digits=14, decimal_places=2, required=False, min_value=Decimal("0.01"))
    unit_price = serializers.DecimalField(max_digits=14, decimal_places=2, required=False, min_value=Decimal("0"))
    total_value = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrder
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].queryset = Material.objects.all()

    def validate(self, attrs):
        lines = attrs.get("lines")
        if self.instance is None and lines is None:
            missing = [field for field in ("material", "quantity") if field not in attrs]
            if missing:
                raise serializers.ValidationError({field: "Required for the legacy single-line PO format or provide lines." for field in missing})
        if lines is not None:
            if not lines:
                raise serializers.ValidationError({"lines": "A purchase order must contain at least one line."})
            for index, line in enumerate(lines, start=1):
                line.setdefault("line_number", index)
            line_numbers = [line["line_number"] for line in lines if line.get("line_number") is not None]
            if len(line_numbers) != len(set(line_numbers)):
                raise serializers.ValidationError({"lines": "Line numbers must be unique within a purchase order."})
            if self.instance:
                existing_lines = {line.line_number: line for line in self.instance.lines.prefetch_related("shipment_allocations")}
                submitted = {line["line_number"]: line for line in lines}
                for line_number, existing in existing_lines.items():
                    allocations = sum((row.quantity for row in existing.shipment_allocations.all()), Decimal("0"))
                    proposed = submitted.get(line_number)
                    if proposed is None and allocations:
                        raise serializers.ValidationError({"lines": f"Order line {line_number} has shipment allocations and cannot be removed."})
                    if proposed is not None and allocations:
                        if proposed.get("quantity", existing.quantity) < allocations:
                            raise serializers.ValidationError({"lines": f"Order line {line_number} quantity cannot be reduced below its shipment allocations."})
                        if proposed.get("material", existing.material) != existing.material:
                            raise serializers.ValidationError({"lines": f"Order line {line_number} material cannot change after shipment allocation."})
        elif self.instance:
            first = self.instance.lines.order_by("line_number").first()
            new_quantity = attrs.get("quantity", self.instance.quantity)
            if first and first.received_quantity > new_quantity:
                raise serializers.ValidationError({"quantity": "Quantity cannot be lower than the received quantity on the first line."})
            if first:
                allocated = first.shipment_allocations.aggregate(total=Sum("quantity"))["total"] or Decimal("0")
                if new_quantity < allocated:
                    raise serializers.ValidationError({"quantity": "Quantity cannot be lower than the shipment allocations on the first line."})
        return attrs

    def get_total_value(self, obj):
        if obj.lines.exists():
            return str(sum((line.line_total for line in obj.lines.all()), Decimal("0")))
        return str((obj.quantity * obj.unit_price).quantize(Decimal("0.01")))

    @transaction.atomic
    def create(self, validated_data):
        lines_data = validated_data.pop("lines", None)
        if lines_data:
            first = lines_data[0]
            validated_data["material"] = first["material"]
            validated_data["quantity"] = first["quantity"]
            validated_data["unit_price"] = first.get("unit_price", Decimal("0"))
        purchase_order = PurchaseOrder.objects.create(**validated_data)
        if lines_data:
            for index, line in enumerate(lines_data, start=1):
                line.setdefault("line_number", index)
                PurchaseOrderLine.objects.create(purchase_order=purchase_order, **line)
        else:
            PurchaseOrderLine.objects.create(
                purchase_order=purchase_order, line_number=1, material=purchase_order.material,
                quantity=purchase_order.quantity, unit_price=purchase_order.unit_price,
            )
        return purchase_order

    @transaction.atomic
    def update(self, instance, validated_data):
        # Lock existing order lines before changing/removing quantities so concurrent
        # shipment allocations cannot exceed the committed purchase-order amount.
        list(instance.lines.select_for_update().all())
        previous_order_quantity = sum((line.quantity for line in instance.lines.all()), Decimal("0"))
        previous_model_features = (instance.supplier_id, instance.ordered_at, previous_order_quantity)
        lines_data = validated_data.pop("lines", serializers.empty)
        instance = super().update(instance, validated_data)
        if lines_data is not serializers.empty:
            if not lines_data:
                raise serializers.ValidationError({"lines": "A purchase order must contain at least one line."})
            existing_lines = {line.line_number: line for line in instance.lines.all()}
            submitted_numbers = {line.get("line_number", index) for index, line in enumerate(lines_data, start=1)}
            for line_number, existing in existing_lines.items():
                allocated = existing.shipment_allocations.aggregate(total=Sum("quantity"))["total"] or Decimal("0")
                proposed = next((line for index, line in enumerate(lines_data, start=1) if line.get("line_number", index) == line_number), None)
                if allocated and line_number not in submitted_numbers:
                    raise serializers.ValidationError({"lines": f"Order line {line_number} has shipment allocations and cannot be removed."})
                if proposed is not None and allocated:
                    if proposed.get("quantity", existing.quantity) < allocated:
                        raise serializers.ValidationError({"lines": f"Order line {line_number} quantity cannot be reduced below its shipment allocations."})
                    if proposed.get("material", existing.material) != existing.material:
                        raise serializers.ValidationError({"lines": f"Order line {line_number} material cannot change after shipment allocation."})
            included_line_numbers = set()
            for index, line in enumerate(lines_data, start=1):
                line.setdefault("line_number", index)
                line_number = line["line_number"]
                included_line_numbers.add(line_number)
                existing = existing_lines.get(line_number)
                if existing:
                    for field, value in line.items():
                        setattr(existing, field, value)
                    existing.save()
                else:
                    PurchaseOrderLine.objects.create(purchase_order=instance, **line)
            instance.lines.exclude(line_number__in=included_line_numbers).delete()
            first = lines_data[0]
            instance.material = first["material"]
            instance.quantity = first["quantity"]
            instance.unit_price = first.get("unit_price", Decimal("0"))
            instance.save(update_fields=["material", "quantity", "unit_price", "updated_at"])
        elif any(field in validated_data for field in ("material", "quantity", "unit_price")):
            first = instance.lines.order_by("line_number").first()
            if first:
                first.material = instance.material
                first.quantity = instance.quantity
                first.unit_price = instance.unit_price
                first.save(update_fields=["material", "quantity", "unit_price", "updated_at"])
        current_order_quantity = sum((line.quantity for line in instance.lines.all()), Decimal("0"))
        current_model_features = (instance.supplier_id, instance.ordered_at, current_order_quantity)
        if current_model_features != previous_model_features:
            Shipment.objects.filter(
                purchase_order=instance, delivery_outcome_verified=True,
            ).update(
                delivery_outcome_verified=False,
                delivery_outcome_verified_at=None,
                delivery_outcome_verified_by="",
                delivery_outcome_evidence="",
                delivery_outcome_intervention="unknown",
                delivery_outcome_response_plan=None,
                updated_at=timezone.now(),
            )
        return instance


class InventoryMovementSerializer(serializers.ModelSerializer):
    material_sku = serializers.CharField(source="inventory.material.sku", read_only=True)
    warehouse_name = serializers.CharField(source="inventory.warehouse.name", read_only=True, default=None)
    resulting_quantity = serializers.DecimalField(source="balance_after", max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = InventoryMovement
        fields = "__all__"
        read_only_fields = (
            "actor", "balance_after", "source_name", "source_key", "source_updated_at",
            "created_at", "updated_at",
        )

    def validate(self, attrs):
        movement_type = attrs.get("movement_type", getattr(self.instance, "movement_type", None))
        delta = attrs.get("quantity_delta", getattr(self.instance, "quantity_delta", None))
        occurred_at = attrs.get("occurred_at", getattr(self.instance, "occurred_at", None))
        if delta is not None and delta == 0:
            raise serializers.ValidationError({"quantity_delta": "Movement quantity must be non-zero."})
        if movement_type == "receipt" and delta is not None and delta < 0:
            raise serializers.ValidationError({"quantity_delta": "Receipts must increase inventory."})
        if movement_type == "issue" and delta is not None and delta > 0:
            raise serializers.ValidationError({"quantity_delta": "Issues must use a negative quantity delta."})
        if occurred_at and occurred_at > timezone.localdate():
            raise serializers.ValidationError({"occurred_at": "An inventory movement date cannot be in the future."})
        inventory = attrs.get("inventory", getattr(self.instance, "inventory", None))
        purchase_order = attrs.get("purchase_order", getattr(self.instance, "purchase_order", None))
        if purchase_order:
            if movement_type != "receipt":
                raise serializers.ValidationError({"purchase_order": "Only receipt movements can be linked to a purchase order."})
            matches_material = purchase_order.material_id == inventory.material_id if inventory else False
            if not matches_material and inventory:
                matches_material = purchase_order.lines.filter(material_id=inventory.material_id).exists()
            if not matches_material:
                raise serializers.ValidationError({"purchase_order": "The purchase order does not include this movement's material."})
        if self.instance is None and inventory and delta is not None and inventory.quantity + delta < 0:
            raise serializers.ValidationError({"quantity_delta": "The movement would make on-hand inventory negative."})
        return attrs

    def create(self, validated_data):
        request = self.context.get("request")
        validated_data["actor"] = request.user.get_username() if request and request.user.is_authenticated else "anonymous"
        with transaction.atomic():
            inventory = Inventory.objects.select_for_update().get(pk=validated_data["inventory"].pk)
            delta = validated_data["quantity_delta"]
            if inventory.quantity + delta < 0:
                raise serializers.ValidationError({"quantity_delta": "The movement would make on-hand inventory negative."})
            validated_data["balance_after"] = inventory.quantity + delta
            movement = InventoryMovement.objects.create(**validated_data)
            inventory.quantity += delta
            inventory.save(update_fields=["quantity", "updated_at"])
        return movement


class ShipmentSerializer(serializers.ModelSerializer):
    purchase_order_number = serializers.CharField(source="purchase_order.number", read_only=True)
    allocated_quantity = serializers.SerializerMethodField()

    class Meta:
        model = Shipment
        fields = "__all__"
        read_only_fields = (
            "source_name", "source_key", "source_updated_at", "actual_delivery_date",
            "delivery_outcome_verified", "delivery_outcome_verified_at",
            "delivery_outcome_verified_by", "delivery_outcome_evidence",
            "delivery_outcome_intervention", "delivery_outcome_response_plan",
        )

    def validate(self, attrs):
        if "route_geometry" in attrs and attrs["route_geometry"] is not None:
            try:
                attrs["route_geometry"] = normalize_geojson_geometry(
                    attrs["route_geometry"],
                    allowed_types={"LineString", "MultiLineString"},
                    max_positions=MAX_ROUTE_GEOMETRY_POSITIONS,
                )
            except (TypeError, ValueError) as exc:
                raise serializers.ValidationError({"route_geometry": str(exc)}) from exc
        for latitude, longitude in (
            ("origin_latitude", "origin_longitude"),
            ("destination_latitude", "destination_longitude"),
        ):
            lat = attrs.get(latitude, getattr(self.instance, latitude, None) if self.instance else None)
            lon = attrs.get(longitude, getattr(self.instance, longitude, None) if self.instance else None)
            if (lat is None) != (lon is None):
                raise serializers.ValidationError({latitude: f"Provide {latitude} and {longitude} together."})
        return attrs

    def get_allocated_quantity(self, obj):
        return str(obj.lines.aggregate(total=Sum("quantity"))["total"] or Decimal("0"))

    def update(self, instance, validated_data):
        # If a verified shipment's model inputs change, require a fresh outcome review.
        feature_fields = (
            "purchase_order", "eta", "carrier", "carrier_record", "origin", "destination",
            "origin_warehouse", "destination_warehouse", "destination_record", "route_geometry",
            "route_geometry_source", "route_distance_km", "estimated_transit_hours", "status",
        )
        features_changed = any(
            field in validated_data and validated_data[field] != getattr(instance, field)
            for field in feature_fields
        )
        if instance.delivery_outcome_verified and features_changed:
            instance.delivery_outcome_verified = False
            instance.delivery_outcome_verified_at = None
            instance.delivery_outcome_verified_by = ""
            instance.delivery_outcome_evidence = ""
            instance.delivery_outcome_intervention = "unknown"
            instance.delivery_outcome_response_plan = None
        return super().update(instance, validated_data)


class ShipmentLineSerializer(serializers.ModelSerializer):
    purchase_order_number = serializers.CharField(source="purchase_order_line.purchase_order.number", read_only=True)
    line_number = serializers.IntegerField(source="purchase_order_line.line_number", read_only=True)
    material_sku = serializers.CharField(source="purchase_order_line.material.sku", read_only=True)
    material_name = serializers.CharField(source="purchase_order_line.material.name", read_only=True)

    class Meta:
        model = ShipmentLine
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at", "created_at", "updated_at")

    def _save_allocation(self, validated_data, instance=None):
        with transaction.atomic():
            shipment = Shipment.objects.select_for_update().get(pk=validated_data.get("shipment", instance.shipment if instance else None).pk)
            po_line = PurchaseOrderLine.objects.select_for_update().get(
                pk=validated_data.get("purchase_order_line", instance.purchase_order_line if instance else None).pk
            )
            if shipment.purchase_order_id != po_line.purchase_order_id:
                raise serializers.ValidationError({"purchase_order_line": "The allocated order line must belong to this shipment's purchase order."})
            unit = validated_data.get("unit", instance.unit if instance else "")
            if not unit:
                validated_data["unit"] = po_line.material.unit
            elif unit.casefold() != po_line.material.unit.casefold():
                raise serializers.ValidationError({"unit": "Shipment allocation must use the purchase-order material's unit; ARES does not convert units."})
            quantity = validated_data.get("quantity", instance.quantity if instance else None)
            allocated = ShipmentLine.objects.filter(purchase_order_line=po_line).exclude(pk=instance.pk if instance else None).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
            if allocated + quantity > po_line.quantity:
                raise serializers.ValidationError({"quantity": "Shipment allocations cannot exceed the purchase-order line quantity."})
            if instance:
                return super().update(instance, validated_data)
            return super().create(validated_data)

    def create(self, validated_data):
        return self._save_allocation(validated_data)

    def update(self, instance, validated_data):
        return self._save_allocation(validated_data, instance)


class ShipmentMilestoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShipmentMilestone
        fields = "__all__"
        read_only_fields = ("created_at", "updated_at")
        # Source-event duplicates are intentionally resolved by create() below.
        validators = []

    def create(self, validated_data):
        self.idempotent_replay = False
        source_name = validated_data.get("source_name", "")
        source_event_id = validated_data.get("source_event_id", "")
        if source_name and source_event_id:
            instance, created = ShipmentMilestone.objects.get_or_create(
                shipment=validated_data["shipment"], source_name=source_name,
                source_event_id=source_event_id, defaults=validated_data,
            )
            self.idempotent_replay = not created
            return instance
        return super().create(validated_data)


class ShipmentQualityRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShipmentQualityRecord
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at", "created_at", "updated_at", "verified_by")

    def validate(self, attrs):
        inspected = attrs.get("inspected_quantity", getattr(self.instance, "inspected_quantity", None))
        accepted = attrs.get("accepted_quantity", getattr(self.instance, "accepted_quantity", Decimal("0")))
        rejected = attrs.get("rejected_quantity", getattr(self.instance, "rejected_quantity", Decimal("0")))
        inspected_at = attrs.get("inspected_at", getattr(self.instance, "inspected_at", None))
        if accepted + rejected > inspected:
            raise serializers.ValidationError({"rejected_quantity": "Accepted and rejected quantities cannot exceed the inspected quantity."})
        if inspected_at and inspected_at > timezone.now():
            raise serializers.ValidationError({"inspected_at": "An inspection cannot be recorded in the future."})
        return attrs

    def _save_record(self, validated_data, instance=None):
        with transaction.atomic():
            line = ShipmentLine.objects.select_for_update().get(
                pk=validated_data.get("shipment_line", instance.shipment_line if instance else None).pk
            )
            inspected = validated_data.get("inspected_quantity", instance.inspected_quantity if instance else None)
            other_inspected = ShipmentQualityRecord.objects.filter(shipment_line=line).exclude(pk=instance.pk if instance else None).aggregate(total=Sum("inspected_quantity"))["total"] or Decimal("0")
            if other_inspected + inspected > line.quantity:
                raise serializers.ValidationError({"inspected_quantity": "Inspection records cannot cover more than the allocated shipment quantity."})
            if instance:
                return super().update(instance, validated_data)
            return super().create(validated_data)

    def create(self, validated_data):
        return self._save_record(validated_data)

    def update(self, instance, validated_data):
        return self._save_record(validated_data, instance)


class DeliveryOutcomeVerificationSerializer(serializers.Serializer):
    actual_delivery_date = serializers.DateField()
    evidence_notes = serializers.CharField(max_length=10000, allow_blank=False, trim_whitespace=True)
    intervention_status = serializers.ChoiceField(choices=Shipment.OUTCOME_INTERVENTION, default="unknown")
    response_plan_id = serializers.UUIDField(required=False, allow_null=True)


class DisruptionSerializer(serializers.ModelSerializer):
    affected_supplier_name = serializers.CharField(source="affected_supplier.name", read_only=True, default=None)
    affected_shipment_reference = serializers.CharField(source="affected_shipment.reference", read_only=True, default=None)

    class Meta:
        model = Disruption
        fields = "__all__"
        read_only_fields = ("source_name", "source_key", "source_updated_at")

    def validate(self, attrs):
        latitude = attrs.get("latitude", getattr(self.instance, "latitude", None))
        longitude = attrs.get("longitude", getattr(self.instance, "longitude", None))
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError({"latitude": "Provide latitude and longitude together."})
        return attrs


class RiskAssessmentSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = RiskAssessmentSnapshot
        fields = "__all__"


class RiskAlertSerializer(serializers.ModelSerializer):
    disruption_title = serializers.CharField(source="disruption.title", read_only=True)

    class Meta:
        model = RiskAlert
        fields = "__all__"


class RiskOutcomeSerializer(serializers.ModelSerializer):
    class Meta:
        model = RiskOutcome
        fields = "__all__"
        read_only_fields = ("reviewed_by", "reviewed_at", "created_at", "updated_at")


class PredictiveEvaluationRunSerializer(serializers.ModelSerializer):
    requested_by_username = serializers.CharField(source="requested_by.username", read_only=True, default=None)

    class Meta:
        model = PredictiveEvaluationRun
        fields = (
            "id", "created_at", "updated_at", "requested_by", "requested_by_username",
            "model_type", "status", "model_version", "as_of_date", "holdout_start_date",
            "holdout_end_date", "sample_count", "data_fingerprint", "parameters", "metrics",
            "error_code", "error_message", "duration_ms",
        )
        read_only_fields = fields


class RiskOutcomeUpsertSerializer(serializers.Serializer):
    disruption_id = serializers.UUIDField()
    outcome = serializers.ChoiceField(choices=RiskOutcome.OUTCOMES)
    evidence_notes = serializers.CharField(max_length=10000, allow_blank=False, trim_whitespace=True)
    assessment_snapshot_id = serializers.UUIDField(required=False, allow_null=True)
    response_plan_id = serializers.UUIDField(required=False, allow_null=True)
    intervention_status = serializers.ChoiceField(choices=RiskOutcome.INTERVENTION, default="unknown")


class DisruptionImpactOutcomeRequestSerializer(serializers.Serializer):
    disruption_id = serializers.UUIDField()
    entity_type = serializers.ChoiceField(choices=DisruptionImpactOutcome.ENTITY_TYPES)
    entity_id = serializers.UUIDField()
    outcome = serializers.ChoiceField(choices=DisruptionImpactOutcome.OUTCOMES)
    actual_disruption_at = serializers.DateTimeField(required=False, allow_null=True)
    actual_recovery_at = serializers.DateTimeField(required=False, allow_null=True)
    operational_impact = serializers.CharField(max_length=10000, required=False, allow_blank=True)
    observed_inventory_impact = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    observed_shipment_impact = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    evidence_notes = serializers.CharField(max_length=10000, required=False, allow_blank=True)
    source_name = serializers.CharField(max_length=120, required=False, allow_blank=True)
    source_key = serializers.CharField(max_length=160, required=False, allow_blank=True)

    def validate(self, attrs):
        if attrs.get("outcome") in {"disrupted", "partially_disrupted", "not_disrupted"}:
            if not attrs.get("source_name", "").strip() or not attrs.get("evidence_notes", "").strip():
                raise serializers.ValidationError({"evidence_notes": "Verified outcomes require a source and evidence notes."})
        start = attrs.get("actual_disruption_at")
        recovery = attrs.get("actual_recovery_at")
        if start and recovery and recovery < start:
            raise serializers.ValidationError({"actual_recovery_at": "Recovery cannot precede the actual disruption."})
        return attrs


class ResponsePlanEffectivenessRequestSerializer(serializers.Serializer):
    effectiveness = serializers.ChoiceField(choices=ResponsePlanEffectivenessReview.EFFECTIVENESS)
    evidence_notes = serializers.CharField(max_length=10000, allow_blank=False, trim_whitespace=True)


class ResponsePlanEffectivenessReviewSerializer(serializers.ModelSerializer):
    class Meta:
        model = ResponsePlanEffectivenessReview
        fields = "__all__"
        read_only_fields = fields


class ShipmentRiskPredictionSnapshotSerializer(serializers.ModelSerializer):
    captured_by_username = serializers.CharField(source="captured_by.username", read_only=True, default=None)
    verified_outcome = serializers.SerializerMethodField()

    class Meta:
        model = ShipmentRiskPredictionSnapshot
        fields = "__all__"
        read_only_fields = fields

    def get_verified_outcome(self, obj):
        shipment = obj.shipment
        if not shipment or not shipment.delivery_outcome_verified or not shipment.actual_delivery_date:
            return {"status": "pending"}
        delay_days = (shipment.actual_delivery_date - obj.eta_at_prediction).days
        return {
            "status": "verified",
            "late": delay_days > 0,
            "delay_days": max(0, delay_days),
            "actual_delivery_date": shipment.actual_delivery_date,
            "verified_at": shipment.delivery_outcome_verified_at,
            "verified_by": shipment.delivery_outcome_verified_by,
            "intervention_status": shipment.delivery_outcome_intervention,
            "response_plan_id": shipment.delivery_outcome_response_plan_id,
        }


class AuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = "__all__"
        read_only_fields = ("id", "entity_type", "entity_id", "action", "actor", "changes", "created_at")


class ReviewNotesSerializer(serializers.Serializer):
    review_notes = serializers.CharField(required=False, allow_blank=True, max_length=2000)


class RejectionNotesSerializer(serializers.Serializer):
    review_notes = serializers.CharField(max_length=2000, allow_blank=False, trim_whitespace=True)


class OutcomeSerializer(serializers.Serializer):
    outcome = serializers.CharField(max_length=5000, allow_blank=False, trim_whitespace=True)


class CancellationReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=2000, allow_blank=False, trim_whitespace=True)


class ResponseActionSerializer(serializers.ModelSerializer):
    executions = serializers.SerializerMethodField()

    class Meta:
        model = ResponseAction
        fields = "__all__"
        read_only_fields = ("id", "plan", "position", "completed_at", "created_at", "updated_at")

    def get_executions(self, obj):
        return ResponseActionExecutionSerializer(obj.executions.all(), many=True).data

    def validate_execution_payload(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Execution payload must be a JSON object.")
        try:
            encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise serializers.ValidationError("Execution payload must contain valid JSON values.") from exc
        if len(encoded) > 65536:
            raise serializers.ValidationError("Execution payload cannot exceed 64 KB.")
        return value

    def validate(self, attrs):
        if self.instance is None:
            if attrs.get("status", "pending") != "pending":
                raise serializers.ValidationError({"status": "New plan action items must start as pending."})
            return attrs

        plan = self.instance.plan
        next_status = attrs.get("status", self.instance.status)
        if plan.status in {"draft", "rejected"}:
            if next_status != "pending":
                raise serializers.ValidationError({"status": "Action items remain pending until the approved plan is started."})
            return attrs
        if plan.status != "active":
            raise serializers.ValidationError("Action items can only be changed while the plan is a draft or in progress.")

        unexpected = set(attrs) - {"status", "outcome"}
        if unexpected:
            raise serializers.ValidationError("Action details are locked after plan approval; update only status and outcome.")

        allowed_transitions = {
            "pending": {"in_progress", "blocked", "cancelled"},
            "in_progress": {"blocked", "completed", "cancelled"},
            "blocked": {"in_progress", "completed", "cancelled"},
            "completed": set(),
            "cancelled": set(),
        }
        if next_status != self.instance.status and next_status not in allowed_transitions[self.instance.status]:
            raise serializers.ValidationError({"status": f"An action cannot move from {self.instance.status} to {next_status}."})
        outcome = attrs.get("outcome", self.instance.outcome).strip()
        if next_status == "completed" and not outcome:
            raise serializers.ValidationError({"outcome": "Record the result before completing an action item."})
        return attrs

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)
        if instance.status == "completed" and instance.completed_at is None:
            instance.completed_at = timezone.now()
            instance.save(update_fields=["completed_at", "updated_at"])
        return instance


class ResponsePlanSerializer(serializers.ModelSerializer):
    disruption_title = serializers.CharField(source="disruption.title", read_only=True)
    disruption_severity = serializers.CharField(source="disruption.severity", read_only=True)
    assessment_risk_score = serializers.IntegerField(source="assessment_snapshot.risk_score", read_only=True, default=None)
    actions = ResponseActionSerializer(many=True, required=False)
    latest_effectiveness_review = serializers.SerializerMethodField()
    effectiveness_review_history = serializers.SerializerMethodField()

    class Meta:
        model = ResponsePlan
        fields = "__all__"
        read_only_fields = (
            "id", "created_by", "status", "submitted_at", "reviewed_by", "reviewed_at", "review_notes",
            "assessment_snapshot", "agent_execution", "source_recommendation_index", "agent_recommendation",
            "completed_at", "created_at", "updated_at",
        )

    def validate(self, attrs):
        actions = attrs.get("actions")
        if self.instance is None:
            if not actions:
                raise serializers.ValidationError({"actions": "Add at least one owned action item to the response plan."})
        else:
            if self.instance.status not in {"draft", "rejected"}:
                raise serializers.ValidationError("Only draft or rejected plans can be edited.")
            if actions is not None and not actions:
                raise serializers.ValidationError({"actions": "A response plan must keep at least one action item."})
        return attrs

    def get_latest_effectiveness_review(self, obj):
        review = obj.effectiveness_reviews.first()
        return ResponsePlanEffectivenessReviewSerializer(review).data if review else None

    def get_effectiveness_review_history(self, obj):
        reviews = obj.effectiveness_reviews.all()[:5]
        return ResponsePlanEffectivenessReviewSerializer(reviews, many=True).data

    @transaction.atomic
    def create(self, validated_data):
        action_data = validated_data.pop("actions", [])
        plan = ResponsePlan.objects.create(**validated_data)
        for position, action in enumerate(action_data, start=1):
            ResponseAction.objects.create(plan=plan, position=position, **action)
        return plan

    @transaction.atomic
    def update(self, instance, validated_data):
        action_data = validated_data.pop("actions", None)
        plan = super().update(instance, validated_data)
        if action_data is not None:
            plan.actions.all().delete()
            for position, action in enumerate(action_data, start=1):
                ResponseAction.objects.create(plan=plan, position=position, **action)
        return plan


class ResponseActionExecutionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ResponseActionExecution
        fields = (
            "id", "idempotency_key", "adapter", "mode", "status", "requested_by", "approved_by",
            "attempt_count", "result_summary", "error_code", "started_at", "completed_at", "created_at",
        )
        read_only_fields = fields


class ResponseActionExecutionRequestSerializer(serializers.Serializer):
    dry_run = serializers.BooleanField(required=False, default=True)


class NotificationDeliverySerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationDelivery
        fields = (
            "id", "notification_type", "recipient_email", "subject", "message", "status",
            "attempt_count", "last_attempt_at", "next_attempt_at", "sent_at", "error_code", "created_at",
        )
        read_only_fields = fields
