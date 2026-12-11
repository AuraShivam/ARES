import json
from io import BytesIO
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from supply_chain.agents.providers import (
    OpenAIResponsesProvider, ProviderConfiguration, ProviderFailure,
)
from supply_chain.agents.runtime import process_next_agent_execution, recover_stale_agent_executions
from supply_chain.models import AgentExecution, AgentExecutionStep


class QueueResponsesProvider:
    def create_response(self, input_items, tool_definitions, output_schema, timeout_seconds, *, instructions):
        if tool_definitions:
            tool_outputs = [item for item in input_items if item.get("type") == "function_call_output"]
            if not tool_outputs:
                return {"status": "completed", "output": [{
                    "type": "function_call", "name": "get_data_readiness",
                    "call_id": "readiness-call", "arguments": "{}",
                }]}
            evidence = json.loads(tool_outputs[-1]["output"])["evidence_references"]
        else:
            context = json.loads(input_items[0]["content"][0]["text"])
            evidence = [
                reference
                for report in context["specialist_reports"]
                if report.get("status") in {"succeeded", "revision_requested"}
                for reference in (report.get("result") or {}).get("input_references", [])
            ]
        reference = evidence[0]
        review = "You are the ARES evidence evaluator" in instructions
        result = {
            "findings": [{
                "code": "evidence_review_passed" if review else "queue_fixture",
                "title": "Evidence reviewed" if review else "Evidence inspected",
                "summary": "The coordinator claims are supported by cited evidence." if review else "The queued workflow inspected ARES evidence.",
                "severity": "info", "evidence_references": [reference],
            }],
            "evidence_references": evidence,
            "recommendations": [], "assumptions": [],
            "confidence": 0.7, "uncertainty": "Queue test fixture only.",
        }
        return {"status": "completed", "output": [{
            "type": "message", "content": [{"type": "output_text", "text": json.dumps(result)}],
        }], "usage": {"input_tokens": 3, "output_tokens": 5}}


class AlwaysUnavailableProvider:
    def create_response(self, *args, **kwargs):
        raise ProviderFailure("provider_temporarily_unavailable", "Provider unavailable for queue retry test.", retryable=True)


@override_settings(
    ARES_AGENT_PROVIDER="openai_responses",
    ARES_AGENT_MODEL="test-model",
    ARES_AGENT_API_KEY="private-test-key",
    ARES_AGENT_API_BASE_URL="https://provider.example.test/v1",
    ARES_AGENT_EXTERNAL_PROCESSING_ENABLED=True,
    ARES_AGENT_TIMEOUT_SECONDS=30,
    ARES_AGENT_MAX_TOOL_CALLS=4,
    ARES_AGENT_MAX_OUTPUT_TOKENS=1200,
    ARES_AGENT_MAX_COORDINATOR_SPECIALISTS=5,
    ARES_AGENT_MAX_COORDINATOR_TOOL_CALLS=12,
    ARES_AGENT_MAX_PARALLEL_SPECIALISTS=3,
    ARES_AGENT_MAX_EXECUTION_RETRIES=2,
)
class AgentQueueTests(TransactionTestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(username="queue-user", password="not-used")
        self.client.force_authenticate(user=self.user)

    def test_queue_is_durable_user_scoped_and_clears_private_payload_after_completion(self):
        question = "Review the current operational data gaps."
        response = self.client.post(
            "/api/ai/executions/queue/",
            {"agent_id": "risk_intelligence", "question": question},
            format="json", HTTP_IDEMPOTENCY_KEY="queue-run-0001",
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data["execution"]["status"], "queued")
        execution = AgentExecution.objects.get(pk=response.data["execution"]["id"])
        self.assertEqual(execution.request_payload["question"], question)
        self.assertNotIn("request_payload", response.data["execution"])
        self.assertNotIn(question, json.dumps(response.data))

        with patch("supply_chain.agents.runtime.get_provider", return_value=QueueResponsesProvider()):
            completed = process_next_agent_execution()

        execution.refresh_from_db()
        self.assertEqual(completed.pk, execution.pk)
        self.assertEqual(execution.status, "succeeded")
        self.assertEqual(execution.request_payload, {})
        self.assertTrue(execution.queue_wait_ms is not None)

    def test_queue_idempotency_replays_identical_requests_and_rejects_changed_input(self):
        body = {"agent_id": "risk_intelligence", "question": "Review risk evidence."}
        first = self.client.post("/api/ai/executions/queue/", body, format="json", HTTP_IDEMPOTENCY_KEY="queue-replay-0001")
        replay = self.client.post("/api/ai/executions/queue/", body, format="json", HTTP_IDEMPOTENCY_KEY="queue-replay-0001")
        conflict = self.client.post(
            "/api/ai/executions/queue/", {**body, "question": "Review different evidence."},
            format="json", HTTP_IDEMPOTENCY_KEY="queue-replay-0001",
        )
        self.assertEqual(first.status_code, 202)
        self.assertEqual(replay.status_code, 202)
        self.assertTrue(replay.data["idempotent_replay"])
        self.assertEqual(first.data["execution"]["id"], replay.data["execution"]["id"])
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(AgentExecution.objects.filter(requested_by=self.user).count(), 1)

    def test_queued_cancellation_clears_private_payload_and_worker_skips_it(self):
        response = self.client.post(
            "/api/ai/executions/queue/",
            {"agent_id": "risk_intelligence", "question": "This should not run."},
            format="json", HTTP_IDEMPOTENCY_KEY="queue-cancel-0001",
        )
        execution_id = response.data["execution"]["id"]
        cancelled = self.client.post(f"/api/ai/executions/{execution_id}/cancel/", {}, format="json")
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.data["status"], "cancelled")
        self.assertEqual(AgentExecution.objects.get(pk=execution_id).request_payload, {})
        self.assertIsNone(process_next_agent_execution())

    def test_transient_provider_failure_is_persisted_for_a_bounded_retry(self):
        response = self.client.post(
            "/api/ai/executions/queue/",
            {"agent_id": "risk_intelligence", "question": "Retry an unavailable provider."},
            format="json", HTTP_IDEMPOTENCY_KEY="queue-retry-0001",
        )
        execution_id = response.data["execution"]["id"]
        with patch("supply_chain.agents.runtime.get_provider", return_value=AlwaysUnavailableProvider()):
            requeued = process_next_agent_execution()
        requeued.refresh_from_db()
        self.assertEqual(requeued.status, "queued")
        self.assertEqual(requeued.retry_count, 1)
        self.assertEqual(requeued.error_code, "provider_temporarily_unavailable")
        self.assertTrue(requeued.request_payload)
        self.assertIsNotNone(requeued.next_retry_at)

        AgentExecution.objects.filter(pk=execution_id).update(next_retry_at=timezone.now() - timedelta(seconds=1))
        with patch("supply_chain.agents.runtime.get_provider", return_value=QueueResponsesProvider()):
            completed = process_next_agent_execution()
        completed.refresh_from_db()
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(completed.retry_count, 1)
        self.assertEqual(completed.request_payload, {})

    def test_coordinator_waits_for_supplier_and_inventory_before_procurement(self):
        response = self.client.post(
            "/api/ai/executions/queue/",
            {
                "agent_id": "coordinator",
                "question": "Assess suppliers, inventory, and procurement options.",
                "specialists": ["risk_intelligence", "procurement_intelligence"],
            },
            format="json", HTTP_IDEMPOTENCY_KEY="queue-coordinator-0001",
        )
        self.assertEqual(response.status_code, 202)
        execution = AgentExecution.objects.get(pk=response.data["execution"]["id"])
        self.assertEqual(execution.request_payload["specialist_ids"], [
            "risk_intelligence", "supplier_intelligence", "inventory_intelligence", "procurement_intelligence",
        ])
        with patch("supply_chain.agents.runtime.get_provider", side_effect=lambda: QueueResponsesProvider()):
            completed = process_next_agent_execution()
        self.assertEqual(completed.status, "succeeded")
        steps = list(AgentExecutionStep.objects.filter(execution=execution).order_by("sequence"))
        sequence_by_agent = {step.agent_id: step.sequence for step in steps}
        self.assertGreater(sequence_by_agent["procurement_intelligence"], sequence_by_agent["supplier_intelligence"])
        self.assertGreater(sequence_by_agent["procurement_intelligence"], sequence_by_agent["inventory_intelligence"])
        self.assertGreater(sequence_by_agent["coordinator"], sequence_by_agent["procurement_intelligence"])
        evaluator = next(step for step in steps if step.agent_id == "evaluator")
        self.assertGreater(evaluator.sequence, sequence_by_agent["coordinator"])
        self.assertEqual(evaluator.kind, "evaluation")

    def test_running_cancellation_sets_a_cooperative_cancel_request(self):
        response = self.client.post(
            "/api/ai/executions/queue/",
            {"agent_id": "risk_intelligence", "question": "Cancel while processing."},
            format="json", HTTP_IDEMPOTENCY_KEY="queue-running-cancel-1",
        )
        execution = AgentExecution.objects.get(pk=response.data["execution"]["id"])
        execution.status = "running"
        execution.started_at = timezone.now()
        execution.heartbeat_at = timezone.now()
        execution.save(update_fields=["status", "started_at", "heartbeat_at"])
        cancelled = self.client.post(f"/api/ai/executions/{execution.pk}/cancel/", {}, format="json")
        self.assertEqual(cancelled.status_code, 202)
        self.assertEqual(cancelled.data["status"], "running")
        self.assertIsNotNone(cancelled.data["cancel_requested_at"])

    def test_stale_worker_is_requeued_with_interrupted_step_recorded(self):
        response = self.client.post(
            "/api/ai/executions/queue/",
            {"agent_id": "risk_intelligence", "question": "Recover a stopped worker."},
            format="json", HTTP_IDEMPOTENCY_KEY="queue-stale-worker-1",
        )
        execution = AgentExecution.objects.get(pk=response.data["execution"]["id"])
        old = timezone.now() - timedelta(seconds=300)
        execution.status = "running"
        execution.started_at = old
        execution.heartbeat_at = old
        execution.save(update_fields=["status", "started_at", "heartbeat_at"])
        self.assertEqual(recover_stale_agent_executions(), 1)
        execution.refresh_from_db()
        self.assertEqual(execution.status, "queued")
        self.assertEqual(execution.retry_count, 1)
        self.assertEqual(execution.error_code, "worker_interrupted")

    def test_explicit_provider_probe_validates_credentials_without_sending_an_analysis(self):
        configuration = ProviderConfiguration(
            provider="openai_responses", model="test-model", api_key="never-return-this",
            base_url="https://provider.example.test/v1", timeout_seconds=10,
            max_tool_calls=4, max_output_tokens=1200,
            max_coordinator_specialists=5, max_coordinator_tool_calls=12,
        )
        provider = OpenAIResponsesProvider(configuration)
        response = BytesIO(b'{"data":[{"id":"test-model"}]}')
        with patch.object(provider._opener, "open", return_value=response) as open_request:
            result = provider.check_connection()
        request = open_request.call_args.args[0]
        self.assertEqual(request.method, "GET")
        self.assertTrue(request.full_url.endswith("/models"))
        self.assertEqual(result, {
            "reachable": True, "credentials_accepted": True, "configured_model_listed": True,
        })
        self.assertNotIn(configuration.api_key, json.dumps(result))
