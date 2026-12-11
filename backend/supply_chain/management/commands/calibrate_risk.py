import json

from django.core.management.base import BaseCommand, CommandError
from rest_framework.exceptions import ValidationError

from supply_chain.risk_workflow import risk_calibration_report
from supply_chain.tenant_context import active_organization_ids, organization_scope


class Command(BaseCommand):
    help = "Summarize risk scores against approver-reviewed disruption outcomes."

    def handle(self, *args, **options):
        reports = []
        for organization_id in active_organization_ids():
            with organization_scope(organization_id):
                try:
                    report = risk_calibration_report()
                except ValidationError as exc:
                    raise CommandError(f"Organization {organization_id}: risk alert configuration is invalid: {exc}") from exc
                reports.append({"organization_id": str(organization_id), **report})
        self.stdout.write(json.dumps(reports, indent=2, sort_keys=True))
        if reports and all(report["labeled_cases"] == 0 for report in reports):
            self.stderr.write("No reviewed outcomes are recorded yet; calibration cannot be estimated from unlabeled data.")
