from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from supply_chain.models import Material, Organization, OrganizationMembership, PurchaseOrder, Supplier
from supply_chain.tenant_context import organization_scope


class TenantModelIsolationTests(TestCase):
    def setUp(self):
        self.org_a = Organization.objects.create(name="Tenant A", slug="tenant-a")
        self.org_b = Organization.objects.create(name="Tenant B", slug="tenant-b")
        with organization_scope(self.org_a.pk):
            self.supplier_a = Supplier.objects.create(name="Supplier A", code="SUP-A")
            self.material_a = Material.objects.create(sku="MAT-A", name="Material A")
        with organization_scope(self.org_b.pk):
            self.supplier_b = Supplier.objects.create(name="Supplier B", code="SUP-B")

    def test_orm_manager_only_returns_the_active_organization(self):
        with organization_scope(self.org_a.pk):
            self.assertEqual(list(Supplier.objects.values_list("code", flat=True)), ["SUP-A"])
        with organization_scope(self.org_b.pk):
            self.assertEqual(list(Supplier.objects.values_list("code", flat=True)), ["SUP-B"])

    def test_model_save_rejects_foreign_organization_relationship(self):
        with organization_scope(self.org_a.pk):
            with self.assertRaises(ValidationError):
                PurchaseOrder.objects.create(number="PO-CROSS", supplier=self.supplier_b,
                    material=self.material_a, quantity=Decimal("1"))


class TenantApiIsolationTests(APITestCase):
    def setUp(self):
        self.org_a = Organization.objects.create(name="API Tenant A", slug="api-tenant-a")
        self.org_b = Organization.objects.create(name="API Tenant B", slug="api-tenant-b")
        self.user = get_user_model().objects.create_user(username="tenant-user", password="long-test-password")
        OrganizationMembership.objects.create(organization=self.org_a, user=self.user, role="operator")
        self.token = Token.objects.create(user=self.user)
        with organization_scope(self.org_a.pk):
            Supplier.objects.create(name="Only Tenant A", code="API-A")
        with organization_scope(self.org_b.pk):
            Supplier.objects.create(name="Only Tenant B", code="API-B")

    def use_org(self, organization):
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}",
                                HTTP_X_ARES_ORGANIZATION=str(organization.pk))

    def test_api_reads_are_scoped_and_unmembered_org_is_rejected(self):
        self.use_org(self.org_a)
        response = self.client.get("/api/suppliers/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.data.get("results", response.data)
        self.assertEqual({row["code"] for row in rows}, {"API-A"})

        self.use_org(self.org_b)
        rejected = self.client.get("/api/suppliers/")
        self.assertEqual(rejected.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_read_only_role_cannot_record_operational_score_snapshot(self):
        OrganizationMembership.objects.filter(organization=self.org_a, user=self.user).update(role="viewer")
        self.use_org(self.org_a)
        response = self.client.post("/api/resilience/score/", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
