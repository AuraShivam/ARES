from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from supply_chain.impact_validation import impact_validation_report
from supply_chain.models import Disruption, DisruptionImpactOutcome, Supplier


User = get_user_model()


class ImpactValidationReportTests(TestCase):
    def test_unknown_outcomes_and_unknown_exposure_are_not_counted_as_negative(self):
        reviewer = User.objects.create_user(username="impact-reviewer")
        disruption = Disruption.objects.create(title="Unknown flood", disruption_type="flood")
        supplier = Supplier.objects.create(name="Unmapped supplier", code="UNMAPPED")
        DisruptionImpactOutcome.objects.create(disruption=disruption, entity_type="supplier",
            supplier=supplier, outcome="disrupted", predicted_classification="unknown_insufficient_data",
            reviewed_by=reviewer, evidence_notes="External report received", source_name="operator-verified")
        report = impact_validation_report()
        self.assertEqual(report["false_negative"], 0)
        self.assertEqual(report["insufficient_exposure_evidence"], 1)
        self.assertIsNone(report["precision"])
        self.assertEqual(report["by_hazard_type"][0]["status"], "insufficient_verified_outcomes")


class ImpactOutcomeApiTests(APITestCase):
    def setUp(self):
        self.approver = User.objects.create_user(username="impact-approver", password="long-test-password", is_staff=True)
        self.operator = User.objects.create_user(username="impact-operator", password="long-test-password")
        self.disruption = Disruption.objects.create(title="Linked port disruption", disruption_type="flood",
            affected_region="East Asia", severity="high")
        self.supplier = Supplier.objects.create(name="Linked supplier", code="LINKED-IMPACT")
        self.disruption.affected_supplier = self.supplier
        self.disruption.save()

    def payload(self, outcome):
        return {"disruption_id": str(self.disruption.pk), "entity_type": "supplier",
                "entity_id": str(self.supplier.pk), "outcome": outcome,
                "source_name": "verified operator review", "source_key": "review-1",
                "evidence_notes": "Site contact confirmed operations continued.",
                "operational_impact": "No shutdown observed."}

    def test_approver_records_evidence_and_report_uses_captured_assessment(self):
        self.client.force_authenticate(self.approver)
        response = self.client.post("/api/digital-twin/impact-outcomes/", self.payload("not_disrupted"), format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(response.data["predicted_classification"], "confirmed_operational_disruption")
        report = self.client.get("/api/digital-twin/impact-outcomes/")
        self.assertEqual(report.data["false_positive"], 1)
        self.assertEqual(report.data["precision"], 0.0)
        self.assertEqual(DisruptionImpactOutcome.objects.count(), 1)

    def test_verified_labels_require_source_evidence_and_approver(self):
        self.client.force_authenticate(self.operator)
        response = self.client.post("/api/digital-twin/impact-outcomes/", self.payload("disrupted"), format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(self.approver)
        payload = self.payload("disrupted")
        payload["evidence_notes"] = ""
        response = self.client.post("/api/digital-twin/impact-outcomes/", payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(DisruptionImpactOutcome.objects.count(), 0)

    def test_outcome_review_is_idempotent_upsert_for_entity_and_event(self):
        self.client.force_authenticate(self.approver)
        first = self.client.post("/api/digital-twin/impact-outcomes/", self.payload("not_disrupted"), format="json")
        second_payload = self.payload("partially_disrupted")
        second_payload["evidence_notes"] = "A later review confirms a partial interruption."
        second = self.client.post("/api/digital-twin/impact-outcomes/", second_payload, format="json")
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(DisruptionImpactOutcome.objects.count(), 1)
        self.assertEqual(DisruptionImpactOutcome.objects.get().outcome, "partially_disrupted")
