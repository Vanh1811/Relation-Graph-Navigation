from __future__ import annotations

import json
import unittest

from evaluation.gated_sparql_transport import (
    GatedSparqlTransport,
    GatedTransportError,
    SharedSparqlBudget,
    SparqlHttpResponse,
    SparqlTransportPolicy,
)
from relational.bindings import BindingValue, CompletenessState, ValueKind
from relational.plan import Direction, RelationAtom, Variable
from relational.sparql_adapter import RelationalSparqlAdapter, SparqlDispatchDenied


ENDPOINT = "https://kg.example.invalid/sparql"


class FakeSingleAttemptClient:
    offline_test_only = True
    automatic_retries = 0
    follows_redirects = False

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request_once(self, endpoint, query, *, timeout_seconds, allow_redirects, automatic_retries, max_response_bytes):
        self.calls.append({
            "endpoint": endpoint,
            "query": query,
            "timeout_seconds": timeout_seconds,
            "allow_redirects": allow_redirects,
            "automatic_retries": automatic_retries,
            "max_response_bytes": max_response_bytes,
        })
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeBackend:
    @staticmethod
    def format_entity_node(value):
        return "ns:" + value.removeprefix("ns:")

    @staticmethod
    def format_relation_node(value):
        return "ns:" + value.removeprefix("ns:")

    @staticmethod
    def normalize_uri(value):
        return value.removeprefix("http://rdf.freebase.com/ns/")


def make_policy(**overrides):
    values = {
        "endpoint": ENDPOINT,
        "endpoint_allowlist": (ENDPOINT,),
        "max_total_attempts": 10,
        "max_attempts_per_question_method": 5,
        "max_retries_per_query": 1,
        "request_timeout_seconds": 2.0,
        "max_total_wall_seconds": 10.0,
        "max_total_spend_usd": 1.0,
        "max_cost_per_attempt_usd": 0.1,
        "live_dispatch_enabled": True,
        "approval_reference": "offline-fake-test-only",
    }
    values.update(overrides)
    return SparqlTransportPolicy(**values)


def http_response(status=200, *, rows=None, final_url=ENDPOINT, redirects=0, content_type="application/sparql-results+json"):
    body = json.dumps({
        "head": {"vars": ["answer"]},
        "results": {"bindings": rows if rows is not None else [{
            "answer": {"type": "uri", "value": "http://rdf.freebase.com/ns/m.answer"}
        }]},
    }).encode()
    return SparqlHttpResponse(
        status_code=status,
        final_url=final_url,
        redirect_count=redirects,
        headers={"Content-Type": content_type},
        body=body,
    )


class GatedSparqlTransportTests(unittest.TestCase):
    def make_transport(self, client, *, policy=None, budget=None, question_id="q1", method="control"):
        policy = policy or make_policy()
        budget = budget or SharedSparqlBudget(policy)
        return GatedSparqlTransport(
            client,
            policy=policy,
            budget=budget,
            question_id=question_id,
            method=method,
            run_id="test-run",
        ), budget

    def test_exact_allowlist_https_and_finite_spend_are_required(self):
        with self.assertRaisesRegex(ValueError, "allowlist member"):
            make_policy(endpoint="https://other.example.invalid/sparql")
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            make_policy(endpoint="http://kg.example.invalid/sparql", endpoint_allowlist=("http://kg.example.invalid/sparql",))
        with self.assertRaisesRegex(ValueError, "UNKNOWN is not executable"):
            make_policy(max_total_spend_usd=float("inf"))

    def test_disabled_live_gate_denies_before_fake_transport(self):
        policy = make_policy(live_dispatch_enabled=False, approval_reference=None)
        client = FakeSingleAttemptClient(http_response())
        transport, _ = self.make_transport(client, policy=policy)
        with self.assertRaisesRegex(SparqlDispatchDenied, "LIVE_DISPATCH_DISABLED"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(client.calls, [])
        self.assertFalse(transport.attempts[0]["dispatched"])

    def test_production_client_is_not_included_or_accepted(self):
        class NonTestClient(FakeSingleAttemptClient):
            offline_test_only = False

        with self.assertRaisesRegex(GatedTransportError, "offline fakes only"):
            self.make_transport(NonTestClient(http_response()))

    def test_success_uses_one_attempt_and_adapter_accepts_result(self):
        client = FakeSingleAttemptClient(http_response())
        transport, budget = self.make_transport(client)
        adapter = RelationalSparqlAdapter(FakeBackend(), query_executor=transport)
        atom = RelationAtom(
            left=Variable("answer", ValueKind.URI),
            relation_id="fixture.relation",
            right=BindingValue.uri("m.topic"),
            direction=Direction.FORWARD,
        )
        response = adapter.query(atom, query_id="fake-http")
        self.assertEqual(response.state, CompletenessState.COMPLETE)
        self.assertEqual(response.rows[0]["answer"].value, "m.answer")
        self.assertEqual(len(client.calls), 1)
        self.assertFalse(client.calls[0]["allow_redirects"])
        self.assertEqual(client.calls[0]["automatic_retries"], 0)
        self.assertEqual(client.calls[0]["timeout_seconds"], 2.0)
        self.assertEqual(budget.reserved_attempts, 1)
        self.assertEqual(transport.attempts[0]["outcome"], "completed")
        self.assertEqual(transport.attempts[0]["input_tokens"], 0)
        self.assertEqual(transport.attempts[0]["output_tokens"], 0)
        self.assertEqual(response.dispatch_evidence["physical_attempts"], transport.attempts)

    def test_retryable_http_failure_is_counted_then_retried_once(self):
        service_failure = SparqlHttpResponse(503, ENDPOINT, 0, {"Content-Type": "text/plain"}, b"busy")
        client = FakeSingleAttemptClient(service_failure, http_response())
        transport, budget = self.make_transport(client)
        result = transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(budget.reserved_attempts, 2)
        self.assertEqual([item["retry"] for item in transport.attempts], [False, True])
        self.assertEqual([item["outcome"] for item in transport.attempts], ["retryable_http_failure", "completed"])

    def test_timeout_is_counted_and_retried_with_bounded_timeout(self):
        client = FakeSingleAttemptClient(TimeoutError("fake"), http_response())
        transport, budget = self.make_transport(client)
        transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(budget.reserved_attempts, 2)
        self.assertEqual(transport.attempts[0]["outcome"], "timeout")

    def test_redirect_is_rejected_without_following_or_retry(self):
        redirected = http_response(302, final_url="https://other.example.invalid/sparql", redirects=1)
        client = FakeSingleAttemptClient(redirected, http_response())
        transport, budget = self.make_transport(client)
        with self.assertRaisesRegex(GatedTransportError, "REDIRECT_REJECTED"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(budget.reserved_attempts, 1)
        self.assertEqual(transport.attempts[0]["redirect_count"], 1)
        self.assertEqual(transport.attempts[0]["outcome"], "redirect_rejected")

    def test_total_attempt_cap_denies_retry_before_dispatch(self):
        policy = make_policy(max_total_attempts=1)
        busy = SparqlHttpResponse(503, ENDPOINT, 0, {"Content-Type": "text/plain"}, b"busy")
        client = FakeSingleAttemptClient(busy, http_response())
        transport, budget = self.make_transport(client, policy=policy)
        with self.assertRaisesRegex(SparqlDispatchDenied, "TOTAL_PHYSICAL_ATTEMPT_CAP"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(transport.attempts), 2)
        self.assertFalse(transport.attempts[-1]["dispatched"])
        self.assertEqual(budget.reserved_attempts, 1)

    def test_spend_is_reserved_before_dispatch_and_fail_closed(self):
        policy = make_policy(max_total_spend_usd=0.1)
        client = FakeSingleAttemptClient(http_response(), http_response())
        transport, budget = self.make_transport(client, policy=policy)
        transport("SELECT * WHERE { ?s ?p ?o }")
        with self.assertRaisesRegex(SparqlDispatchDenied, "TOTAL_SPEND_CAP"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(budget.reserved_spend_usd, 0.1)
        self.assertFalse(transport.attempts[-1]["dispatched"])

    def test_malformed_json_wrong_content_type_and_oversized_body_fail_closed(self):
        malformed = SparqlHttpResponse(200, ENDPOINT, 0, {"Content-Type": "application/sparql-results+json"}, b"not-json")
        wrong_type = SparqlHttpResponse(200, ENDPOINT, 0, {"Content-Type": "text/html"}, b"{}")
        oversized_policy = make_policy(max_response_bytes=1)
        client_a = FakeSingleAttemptClient(malformed)
        transport_a, _ = self.make_transport(client_a)
        with self.assertRaisesRegex(GatedTransportError, "MALFORMED_JSON"):
            transport_a("SELECT * WHERE { ?s ?p ?o }")

        client_b = FakeSingleAttemptClient(wrong_type)
        transport_b, _ = self.make_transport(client_b)
        with self.assertRaisesRegex(GatedTransportError, "UNEXPECTED_CONTENT_TYPE"):
            transport_b("SELECT * WHERE { ?s ?p ?o }")

        client_c = FakeSingleAttemptClient(http_response())
        transport_c, _ = self.make_transport(client_c, policy=oversized_policy)
        with self.assertRaisesRegex(GatedTransportError, "RESPONSE_SIZE_CAP"):
            transport_c("SELECT * WHERE { ?s ?p ?o }")

    def test_query_size_and_per_case_caps_deny_before_dispatch(self):
        policy = make_policy(max_query_bytes=4, max_attempts_per_question_method=1)
        client = FakeSingleAttemptClient(http_response(), http_response())
        transport, budget = self.make_transport(client, policy=policy)
        with self.assertRaisesRegex(SparqlDispatchDenied, "QUERY_SIZE_CAP"):
            transport("query too long")
        self.assertEqual(client.calls, [])

        policy = make_policy(max_attempts_per_question_method=1, max_retries_per_query=0)
        budget = SharedSparqlBudget(policy)
        first = GatedSparqlTransport(client, policy=policy, budget=budget, question_id="q1", method="control", run_id="run")
        second = GatedSparqlTransport(client, policy=policy, budget=budget, question_id="q1", method="control", run_id="run")
        first("SELECT * WHERE { ?s ?p ?o }")
        with self.assertRaisesRegex(SparqlDispatchDenied, "QUESTION_METHOD_ATTEMPT_CAP"):
            second("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(len(client.calls), 1)

    def test_client_that_cannot_attest_no_retries_or_redirects_is_rejected(self):
        class RetryingClient(FakeSingleAttemptClient):
            automatic_retries = 1

        with self.assertRaisesRegex(GatedTransportError, "hidden automatic retries"):
            self.make_transport(RetryingClient(http_response()))

        class RedirectingClient(FakeSingleAttemptClient):
            follows_redirects = True

        with self.assertRaisesRegex(GatedTransportError, "automatic redirects"):
            self.make_transport(RedirectingClient(http_response()))


if __name__ == "__main__":
    unittest.main()
