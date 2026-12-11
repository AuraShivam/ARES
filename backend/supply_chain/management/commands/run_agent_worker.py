"""Run the durable PostgreSQL-backed ARES agent execution worker."""

import logging
import os
import signal
import socket
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from supply_chain.agents.runtime import process_next_agent_execution, recover_stale_agent_executions
from supply_chain.models import AgentWorkerHeartbeat
from supply_chain.tenant_context import active_organization_ids, organization_scope


logger = logging.getLogger("ares.agent_worker")


class Command(BaseCommand):
    help = "Poll and process durable ARES agent workflows from PostgreSQL."

    def add_arguments(self, parser):
        parser.add_argument("--interval-seconds", type=float, default=2.0)
        parser.add_argument("--once", action="store_true", help="Recover stale work and process at most one queued execution.")

    def handle(self, *args, **options):
        interval = max(0.25, min(options["interval_seconds"], 60.0))
        worker_id = f"{socket.gethostname()}:{os.getpid()}"
        AgentWorkerHeartbeat.objects.update_or_create(
            worker_id=worker_id,
            defaults={"started_at": timezone.now(), "heartbeat_at": timezone.now(), "active": True},
        )
        self.stdout.write(f"ARES agent worker started; polling every {interval:g} seconds.")
        stop_requested = False

        def request_stop(signum, frame):
            nonlocal stop_requested
            stop_requested = True

        previous_sigterm = signal.signal(signal.SIGTERM, request_stop)
        organization_cursor = 0
        try:
            while not stop_requested:
                try:
                    organizations = active_organization_ids()
                    recovered = 0
                    for organization_id in organizations:
                        with organization_scope(organization_id):
                            recovered += recover_stale_agent_executions()
                    execution = None
                    ordered_organizations = (organizations[organization_cursor:] + organizations[:organization_cursor]) if organizations else []
                    for organization_id in ordered_organizations:
                        with organization_scope(organization_id):
                            execution = process_next_agent_execution()
                        if execution is not None:
                            organization_cursor = (organizations.index(organization_id) + 1) % len(organizations)
                            break
                    AgentWorkerHeartbeat.objects.filter(worker_id=worker_id).update(heartbeat_at=timezone.now())
                    if recovered:
                        self.stdout.write(f"Recovered {recovered} stale execution(s).")
                    if execution is not None:
                        self.stdout.write(f"Processed agent execution {execution.pk}: {execution.status}.")
                    elif options["once"]:
                        self.stdout.write("No due agent execution was available.")
                        return
                except Exception as exc:
                    logger.error("Agent worker iteration failed", extra={"worker_id": worker_id, "error_type": type(exc).__name__})
                    self.stderr.write(f"Agent worker iteration failed ({type(exc).__name__}).")
                if options["once"]:
                    return
                time.sleep(interval)
        except KeyboardInterrupt:
            self.stdout.write("Agent worker stopping after the current bounded execution.")
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)
            AgentWorkerHeartbeat.objects.filter(worker_id=worker_id).update(
                active=False, heartbeat_at=timezone.now(),
            )
