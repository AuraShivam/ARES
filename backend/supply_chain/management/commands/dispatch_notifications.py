from django.core.management.base import BaseCommand, CommandError

from supply_chain.notifications import dispatch_notifications
from supply_chain.tenant_context import active_organization_ids, organization_scope


class Command(BaseCommand):
    help = "Deliver queued ARES notification emails with retry and idempotency tracking."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100, help="Maximum notifications to attempt (1–1000).")

    def handle(self, *args, **options):
        results = []
        for organization_id in active_organization_ids():
            with organization_scope(organization_id):
                results.append({"organization_id": str(organization_id), **dispatch_notifications(options["limit"])})
        if results and all(result["status"] == "disabled" for result in results):
            self.stdout.write("Email delivery is disabled; queued notifications were left unchanged.")
            return
        invalid = next((result for result in results if result["status"] == "configuration_error"), None)
        if invalid:
            raise CommandError(f"Email delivery is enabled but {invalid['detail']}; queued notifications were left unchanged.")
        self.stdout.write(self.style.SUCCESS(str(results)))
