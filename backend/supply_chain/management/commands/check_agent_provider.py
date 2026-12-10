"""Inspect local provider configuration and optionally issue a credential check."""

from django.core.management.base import BaseCommand, CommandError

from supply_chain.agents.providers import ProviderFailure, get_provider, provider_readiness


class Command(BaseCommand):
    help = "Check ARES AI-provider configuration; pass --probe to contact the provider."

    def add_arguments(self, parser):
        parser.add_argument(
            "--probe", action="store_true",
            help="Send an authenticated GET to the provider model-list endpoint to validate reachability and credentials.",
        )

    def handle(self, *args, **options):
        readiness = provider_readiness()
        self.stdout.write(f"Provider configuration: {readiness['status']} ({readiness['code']}).")
        if readiness["status"] != "configured":
            if readiness.get("missing_configuration"):
                self.stdout.write(f"Missing configuration: {', '.join(readiness['missing_configuration'])}.")
            return
        if not options["probe"]:
            self.stdout.write("No network request was made. Add --probe to validate provider reachability and credentials.")
            return
        provider = get_provider()
        if provider is None or not hasattr(provider, "check_connection"):
            raise CommandError("The configured provider does not support the ARES connection check.")
        try:
            result = provider.check_connection()
        except ProviderFailure as exc:
            raise CommandError(f"Provider check failed ({exc.code}): {exc.message}") from None
        model_state = result["configured_model_listed"]
        self.stdout.write("Provider is reachable and accepted the configured credentials.")
        if model_state is True:
            self.stdout.write("The configured model appears in the provider model list.")
        elif model_state is False:
            self.stdout.write("The configured model was not listed; provider permissions or model naming may need review.")
        else:
            self.stdout.write("The provider did not return a model list; model availability remains unverified.")
