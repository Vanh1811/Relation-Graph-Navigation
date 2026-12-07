from __future__ import annotations

import json
import socket
import tempfile
import time
import unittest
from pathlib import Path

from evaluation.gated_sparql_transport import (
    GatedSparqlTransport,
    GatedTransportError,
    FileResponseCaptureStore,
    JsonlAttemptLedger,
    LiveDispatchApproval,
    MemoryAttemptLedger,
    ProductionSparqlHttpClient,
    SharedSparqlBudget,
    SparqlHttpResponse,
    SparqlTransportPolicy,
    _resolve_host_with_timeout,
    transport_capture_manifest_verifier,
)
from evaluation.ssh_tunnel import OpenSshTunnelSession, SshTunnelBinding
from evaluation.nscc_pbs import PbsAllocationBudget
from relational.bindings import BindingValue, CompletenessState, ValueKind
from relational.plan import Direction, RelationAtom, Variable
from relational.sparql_adapter import RelationalSparqlAdapter, SparqlDispatchDenied


ENDPOINT = "https://kg.example.invalid/sparql"
TUNNEL_ENDPOINT = "http://x1002c1s4b0n0:8890/sparql"


def make_tunnel_binding(**overrides):
    values = {
        "login_host": "aspire2antu.nscc.sg",
        "login_user": "anh010",
        "remote_host": "x1002c1s4b0n0",
        "remote_port": 8890,
        "local_port": 18890,
        "known_hosts_path": "/private/tmp/q03-known-hosts",
        "known_hosts_sha256": "b" * 64,
        "authentication_source_ref": "fixture:ssh-agent",
        "pbs_job_id": "26423883.pbs101",
    }
    values.update(overrides)
    return SshTunnelBinding(**values)


class FakeSingleAttemptClient:
    offline_test_only = True
    automatic_retries = 0
    follows_redirects = False

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.on_request = None

    def request_once(self, endpoint, query, *, timeout_seconds, allow_redirects, automatic_retries, max_response_bytes):
        if self.on_request is not None:
            self.on_request()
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


class _TunnelFixtureSession(OpenSshTunnelSession):
    @property
    def active(self):
        return True

    def start(self, *, timeout_seconds=None):
        raise AssertionError("fixture session should already be active")

    def ensure_active(self, *, timeout_seconds=2.0):
        return None


class _FixtureHttpResponse:
    status = 200

    def __init__(self):
        self.body = json.dumps({"head": {"vars": []}, "results": {"bindings": []}}).encode()
        self.offset = 0

    def read(self, count):
        chunk = self.body[self.offset:self.offset + count]
        self.offset += len(chunk)
        return chunk

    def getheaders(self):
        return [
            ("Content-Type", "application/sparql-results+json"),
            ("Content-Length", str(len(self.body))),
        ]

    def isclosed(self):
        return self.offset >= len(self.body)


class _FixtureHttpConnection:
    def __init__(self, host, port, timeout):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = None
        self.request_args = None

    def connect(self):
        return None

    def request(self, method, target, *, body, headers):
        self.request_args = (method, target, body, headers)

    def getresponse(self):
        return _FixtureHttpResponse()

    def close(self):
        return None


def make_policy(**overrides):
    values = {
        "endpoint": ENDPOINT,
        "endpoint_allowlist": (ENDPOINT,),
        "max_total_attempts": 10,
        "max_attempts_per_question_method": 5,
        "max_retries_per_query": 0,
        "request_timeout_seconds": 2.0,
        "max_total_wall_seconds": 10.0,
        "max_total_spend_usd": 1.0,
        "max_cost_per_attempt_usd": 0.1,
        "max_response_bytes": 1_000_000,
        "max_response_rows": 100,
        "allowed_hostname": "kg.example.invalid",
        "kg_snapshot_id": "fixture-snapshot",
        "kg_snapshot_sha256": "a" * 64,
        "snapshot_provenance_ref": "fixture-snapshot-proof",
        "source_provenance_ref": "fixture-capture-source",
        "credential_source_ref": "fixture-env:SPARQL_TOKEN",
        "quota_evidence_ref": "fixture-quota-proof",
        "endpoint_completeness_evidence_ref": "fixture-endpoint-completeness-proof",
        "attempt_ledger_path": "/private/tmp/q03-transport-test/attempts.jsonl",
        "response_capture_directory": "/private/tmp/q03-transport-test/responses",
        "live_dispatch_enabled": True,
        "approval_reference": "offline-fake-test-only",
        "scheduler_job_id": "26423883.pbs101",
        "scheduler_compute_host": "kg.example.invalid",
        "dataset_manifest_sha256": "c" * 64,
        "named_graph_iri": "http://freebase.com",
    }
    values.update(overrides)
    if "allowed_hostname" in overrides and "scheduler_compute_host" not in overrides:
        values["scheduler_compute_host"] = values["allowed_hostname"]
    values["attempt_caps_by_method"] = (
        ("discovery", min(4, values["max_attempts_per_question_method"], values["max_total_attempts"])),
        ("control", min(4, values["max_attempts_per_question_method"], values["max_total_attempts"])),
        ("treatment", min(2, values["max_attempts_per_question_method"], values["max_total_attempts"])),
    )
    return SparqlTransportPolicy(**values)


def make_pbs_budget(*, evidence_ref="fixture-quota-proof"):
    return PbsAllocationBudget(
        project="personal-anh010",
        job_id="26423883.pbs101",
        allocated_cpus=16,
        allocated_memory_bytes=256 * 1024**3,
        requested_walltime_seconds=120 * 3600,
        su_rate_per_cpu_hour=1.0,
        grant_su=100000.0,
        used_su=7947.764,
        balance_su=90132.236,
        in_doubt_su=1920.0,
        observed_at="2026-12-07T20:07:40+08:00",
        evidence_ref=evidence_ref,
        evidence_sha256="d" * 64,
    )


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
    def make_transport(self, client, *, policy=None, budget=None, question_id="q1", method="control", ledger=None):
        policy = policy or make_policy()
        budget = budget or SharedSparqlBudget(policy)
        return GatedSparqlTransport(
            client,
            policy=policy,
            budget=budget,
            question_id=question_id,
            method=method,
            run_id="test-run",
            ledger=ledger,
        ), budget

    def test_exact_allowlist_https_and_finite_spend_are_required(self):
        with self.assertRaisesRegex(ValueError, "allowlist member"):
            make_policy(endpoint="https://other.example.invalid/sparql")
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            make_policy(endpoint="http://kg.example.invalid/sparql", endpoint_allowlist=("http://kg.example.invalid/sparql",))
        with self.assertRaisesRegex(ValueError, "valid port"):
            make_policy(
                endpoint="https://kg.example.invalid:notaport/sparql",
                endpoint_allowlist=("https://kg.example.invalid:notaport/sparql",),
            )

    def test_pbs_budget_records_one_job_reservation_without_per_attempt_usd_price(self):
        policy = make_policy(
            max_total_spend_usd=None,
            max_cost_per_attempt_usd=None,
            budget_accounting_mode="pbs_job_allocation_su",
            pbs_allocation_budget=make_pbs_budget(),
        )
        ledger = MemoryAttemptLedger()
        client = FakeSingleAttemptClient(http_response())
        transport, budget = self.make_transport(client, policy=policy, ledger=ledger)
        result = transport("SELECT * WHERE { ?s ?p ?o } LIMIT 1")
        reservation = ledger.events[0]
        record = transport.attempts[0]
        self.assertTrue(result["rows"])
        self.assertIsNone(reservation["reserved_cost_usd"])
        self.assertIsNone(reservation["max_total_spend_usd"])
        self.assertEqual(reservation["budget_accounting_mode"], "pbs_job_allocation_su")
        self.assertEqual(reservation["pbs_job_allocation_cap_su"], 1920.0)
        self.assertIsNone(record["cost_usd"])
        self.assertEqual(record["pbs_job_allocation_cap_su"], 1920.0)
        self.assertEqual(budget.reserved_spend_usd, 0.0)

    def test_pbs_budget_refuses_usd_zero_cost_fallback(self):
        with self.assertRaisesRegex(ValueError, "leave USD per-attempt cost unknown"):
            make_policy(
                max_total_spend_usd=0.0,
                max_cost_per_attempt_usd=0.0,
                budget_accounting_mode="pbs_job_allocation_su",
                pbs_allocation_budget=make_pbs_budget(),
            )

    def test_production_pbs_transport_requires_saved_matching_allocation_evidence(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            budget = make_pbs_budget(evidence_ref=str(Path(temp_dir) / "missing-resource-evidence.txt"))
            binding = make_tunnel_binding()
            policy = make_policy(
                endpoint=TUNNEL_ENDPOINT,
                endpoint_allowlist=(TUNNEL_ENDPOINT,),
                transport_security_mode="ssh_local_tunnel",
                ssh_tunnel_binding=binding,
                allowed_hostname=binding.remote_host,
                scheduler_compute_host=binding.remote_host,
                scheduler_job_id=binding.pbs_job_id,
                quota_evidence_ref=budget.evidence_ref,
                max_total_spend_usd=None,
                max_cost_per_attempt_usd=None,
                budget_accounting_mode="pbs_job_allocation_su",
                pbs_allocation_budget=budget,
            )
            client = ProductionSparqlHttpClient(
                endpoint=TUNNEL_ENDPOINT,
                allowed_hostname=binding.remote_host,
                credential_source_ref=binding.authentication_source_ref,
                auth_header_provider=None,
                transport_security_mode="ssh_local_tunnel",
                ssh_tunnel_binding=binding,
                ssh_tunnel_session=OpenSshTunnelSession(binding),
                pbs_allocation_budget=budget,
                pbs_minimum_remaining_seconds=300,
            )
            with self.assertRaisesRegex(GatedTransportError, "PBS_BUDGET_EVIDENCE_FILE_MISSING"):
                GatedSparqlTransport(
                    client,
                    policy=policy,
                    budget=SharedSparqlBudget(policy),
                    question_id="q03",
                    method="discovery",
                    run_id="pbs-budget-run",
                    phase_name="discovery",
                    phase_scope_sha256="f" * 64,
                    phase_attempt_cap=4,
                )

    def test_pbs_durable_resume_binds_the_same_allocation_evidence(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            policy = make_policy(
                max_total_spend_usd=None,
                max_cost_per_attempt_usd=None,
                budget_accounting_mode="pbs_job_allocation_su",
                pbs_allocation_budget=make_pbs_budget(),
                attempt_ledger_path=str(root / "attempts.jsonl"),
                response_capture_directory=str(root / "responses"),
            )
            ledger = JsonlAttemptLedger(root / "attempts.jsonl")
            captures = FileResponseCaptureStore(root / "responses")
            first_client = FakeSingleAttemptClient(http_response())
            first = GatedSparqlTransport(
                first_client,
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q03",
                method="discovery",
                run_id="pbs-budget-run",
                ledger=ledger,
                capture_store=captures,
            )
            query = "SELECT * WHERE { ?s ?p ?o } LIMIT 1"
            first(query)
            resumed = GatedSparqlTransport(
                FakeSingleAttemptClient(),
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q03",
                method="discovery",
                run_id="pbs-budget-run",
                ledger=ledger,
                capture_store=captures,
            )
            resumed(query)
            self.assertEqual(resumed.budget.reserved_attempts, 1)
            self.assertEqual(resumed.attempts[0]["budget_accounting_mode"], "pbs_job_allocation_su")

    def test_pbs_durable_ledger_rejects_changed_quota_evidence(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            ledger = JsonlAttemptLedger(Path(temp_dir) / "attempts.jsonl")
            policy = make_policy(
                max_total_spend_usd=None,
                max_cost_per_attempt_usd=None,
                budget_accounting_mode="pbs_job_allocation_su",
                pbs_allocation_budget=make_pbs_budget(),
            )
            budget = policy.pbs_allocation_budget
            base = {
                "question_id": "q03",
                "method": "discovery",
                "run_id": "pbs-budget-run",
                "policy_sha256": policy.policy_sha256,
                "max_total_physical_attempts": 4,
                "max_attempts_per_question_method": 4,
                "max_retries_per_query": 0,
                "max_total_spend_usd": None,
                "max_total_wall_seconds": 300,
                "reserved_cost_usd": None,
                "budget_accounting_mode": "pbs_job_allocation_su",
                "pbs_job_allocation_cap_su": budget.allocation_cap_su,
                "pbs_quota_evidence_ref": budget.evidence_ref,
                "pbs_quota_evidence_sha256": budget.evidence_sha256,
                "reserved_at_utc": "2026-12-07T12:00:00+00:00",
            }
            ledger.reserve_before_dispatch({
                **base,
                "request_id": "pbs-budget-run:discovery:0001:01",
                "logical_query_no": 1,
                "attempt_no": 1,
            })
            with self.assertRaisesRegex(SparqlDispatchDenied, "PBS_ALLOCATION_LEDGER_BUDGET_MISMATCH"):
                ledger.reserve_before_dispatch({
                    **base,
                    "request_id": "pbs-budget-run:discovery:0002:01",
                    "logical_query_no": 2,
                    "attempt_no": 1,
                    "pbs_quota_evidence_sha256": "e" * 64,
                    "reserved_at_utc": "2026-12-07T12:00:01+00:00",
                })

    def test_internal_http_requires_exact_managed_ssh_tunnel_binding(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            make_policy(
                endpoint=TUNNEL_ENDPOINT,
                endpoint_allowlist=(TUNNEL_ENDPOINT,),
                allowed_hostname="x1002c1s4b0n0",
            )
        binding = make_tunnel_binding()
        policy = make_policy(
            endpoint=TUNNEL_ENDPOINT,
            endpoint_allowlist=(TUNNEL_ENDPOINT,),
            allowed_hostname="x1002c1s4b0n0",
            credential_source_ref="fixture:ssh-agent",
            transport_security_mode="ssh_local_tunnel",
            ssh_tunnel_binding=binding,
        )
        self.assertEqual(policy.endpoint_allowlist, (binding.logical_endpoint,))
        with self.assertRaisesRegex(ValueError, "one exact remote endpoint"):
            make_policy(
                endpoint=TUNNEL_ENDPOINT,
                endpoint_allowlist=(TUNNEL_ENDPOINT, "http://other.internal:8890/sparql"),
                allowed_hostname="x1002c1s4b0n0",
                credential_source_ref="fixture:ssh-agent",
                transport_security_mode="ssh_local_tunnel",
                ssh_tunnel_binding=binding,
            )

    def test_tunnel_http_client_requires_matching_managed_session_and_no_http_secret(self):
        binding = make_tunnel_binding()
        session = OpenSshTunnelSession(binding)
        client = ProductionSparqlHttpClient(
            endpoint=TUNNEL_ENDPOINT,
            allowed_hostname="x1002c1s4b0n0",
            credential_source_ref="fixture:ssh-agent",
            transport_security_mode="ssh_local_tunnel",
            ssh_tunnel_binding=binding,
            ssh_tunnel_session=session,
        )
        self.assertTrue(client.trusted_channel_transport)
        self.assertFalse(client.trusted_tls_transport)
        with self.assertRaisesRegex(ValueError, "managed SSH tunnel"):
            ProductionSparqlHttpClient(
                endpoint="http://other.internal:8890/sparql",
                allowed_hostname="other.internal",
                credential_source_ref="fixture:ssh-agent",
                transport_security_mode="ssh_local_tunnel",
                ssh_tunnel_binding=binding,
                ssh_tunnel_session=session,
            )

    def test_mock_tunnel_client_connects_only_to_loopback_and_cannot_claim_real_security(self):
        binding = make_tunnel_binding()
        session = _TunnelFixtureSession(binding)
        connections = []

        def connection_factory(host, port, timeout):
            connection = _FixtureHttpConnection(host, port, timeout)
            connections.append(connection)
            return connection

        connection_factory.offline_test_only = True
        client = ProductionSparqlHttpClient(
            endpoint=TUNNEL_ENDPOINT,
            allowed_hostname="x1002c1s4b0n0",
            credential_source_ref="fixture:ssh-agent",
            transport_security_mode="ssh_local_tunnel",
            ssh_tunnel_binding=binding,
            ssh_tunnel_session=session,
            connection_factory=connection_factory,
        )
        response = client.request_once(
            TUNNEL_ENDPOINT,
            "SELECT * WHERE { ?s ?p ?o } LIMIT 1",
            timeout_seconds=1.0,
            allow_redirects=False,
            automatic_retries=0,
            max_response_bytes=4096,
        )
        self.assertEqual((connections[0].host, connections[0].port), ("127.0.0.1", 18890))
        self.assertEqual(connections[0].request_args[0:2], ("POST", "/sparql"))
        self.assertNotIn("Authorization", connections[0].request_args[3])
        self.assertFalse(response.tls_verified)
        self.assertFalse(response.secure_channel_verified)
        self.assertEqual(response.transport_security_mode, "unverified")
        with self.assertRaisesRegex(ValueError, "finite non-negative spend limit"):
            make_policy(max_total_spend_usd=float("inf"))

    def test_dns_resolution_is_bounded_before_any_connection_is_opened(self):
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))
        resolved = _resolve_host_with_timeout(
            "fixture.invalid",
            443,
            1,
            resolver=lambda *_args, **_kwargs: [address],
        )
        self.assertEqual(resolved, (address,))

        def stalled_resolver(*_args, **_kwargs):
            time.sleep(0.05)
            return [address]

        with self.assertRaisesRegex(TimeoutError, "resolution exceeded"):
            _resolve_host_with_timeout("fixture.invalid", 443, 0.001, resolver=stalled_resolver)

    def test_production_policy_requires_snapshot_auth_quota_and_owner_reference(self):
        for override, message in (
            ({"allowed_hostname": None}, "allowed_hostname"),
            ({"kg_snapshot_id": None}, "kg_snapshot_id"),
            ({"credential_source_ref": None}, "credential_source_ref"),
            ({"quota_evidence_ref": None}, "quota_evidence_ref"),
            ({"approval_reference": None}, "approval_reference"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                make_policy(**override)

    def test_production_policy_rejects_limits_above_fixed_q03_ceilings(self):
        for override in (
            {"max_total_attempts": 11},
            {"max_retries_per_query": 1},
            {"request_timeout_seconds": 31},
            {"max_total_wall_seconds": 301},
            {"max_response_rows": 101},
            {"max_response_bytes": 1_000_001},
        ):
            with self.subTest(override=override):
                policy = make_policy(**override)
                client = ProductionSparqlHttpClient(
                    endpoint=ENDPOINT,
                    allowed_hostname="kg.example.invalid",
                    credential_source_ref="fixture-env:SPARQL_TOKEN",
                    auth_header_provider=lambda: ("Authorization", "Bearer unused-fixture"),
                )
                with self.assertRaisesRegex(GatedTransportError, "fixed Q03 pilot safety ceilings"):
                    GatedSparqlTransport(
                        client,
                        policy=policy,
                        budget=SharedSparqlBudget(policy),
                        question_id="q1",
                        method="discovery",
                        run_id="test-run",
                        phase_name="discovery",
                        phase_scope_sha256="c" * 64,
                        phase_attempt_cap=4,
                    )

    def test_disabled_live_gate_denies_before_fake_transport(self):
        policy = make_policy(live_dispatch_enabled=False, approval_reference=None)
        client = FakeSingleAttemptClient(http_response())
        transport, _ = self.make_transport(client, policy=policy)
        with self.assertRaisesRegex(SparqlDispatchDenied, "LIVE_DISPATCH_DISABLED"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(client.calls, [])
        self.assertFalse(transport.attempts[0]["dispatched"])

    def test_unknown_non_test_client_is_rejected(self):
        class NonTestClient(FakeSingleAttemptClient):
            offline_test_only = False

        with self.assertRaisesRegex(GatedTransportError, "ProductionSparqlHttpClient"):
            self.make_transport(NonTestClient(http_response()))

    def test_production_transport_construction_requires_scoped_owner_permit(self):
        client = ProductionSparqlHttpClient(
            endpoint=ENDPOINT,
            allowed_hostname="kg.example.invalid",
            credential_source_ref="fixture-env:SPARQL_TOKEN",
            auth_header_provider=lambda: ("Authorization", "Bearer unused-fixture"),
        )
        policy = make_policy()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with self.assertRaisesRegex(GatedTransportError, "explicit scoped owner authorization"):
                GatedSparqlTransport(
                    client,
                    policy=policy,
                    budget=SharedSparqlBudget(policy),
                    question_id="q1",
                    method="discovery",
                    run_id="test-run",
                    phase_name="discovery",
                    phase_scope_sha256="c" * 64,
                    phase_attempt_cap=4,
                    ledger=JsonlAttemptLedger(root / "ledger.jsonl"),
                    capture_store=FileResponseCaptureStore(root / "responses"),
                )
        self.assertFalse((Path(temp_dir) / "ledger.jsonl").exists())

    def test_production_client_cannot_dispatch_outside_gated_transport(self):
        client = ProductionSparqlHttpClient(
            endpoint=ENDPOINT,
            allowed_hostname="kg.example.invalid",
            credential_source_ref="fixture-env:SPARQL_TOKEN",
            auth_header_provider=lambda: ("Authorization", "Bearer unused-fixture"),
        )
        with self.assertRaisesRegex(SparqlDispatchDenied, "PRODUCTION_CLIENT_REQUIRES_GATED_TRANSPORT"):
            client.request_once(
                ENDPOINT,
                "SELECT * WHERE { ?s ?p ?o }",
                timeout_seconds=1,
                allow_redirects=False,
                automatic_retries=0,
                max_response_bytes=100,
            )

    def test_owner_permit_binds_q03_transport_to_run_policy_and_evidence_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ledger_path = root / "attempts.jsonl"
            response_dir = root / "responses"
            policy = make_policy(
                attempt_ledger_path=str(ledger_path),
                response_capture_directory=str(response_dir),
                max_retries_per_query=0,
                approval_reference="test-owner-approval",
            )
            client = ProductionSparqlHttpClient(
                endpoint=ENDPOINT,
                allowed_hostname="kg.example.invalid",
                credential_source_ref="fixture-env:SPARQL_TOKEN",
                auth_header_provider=lambda: ("Authorization", "Bearer unused-fixture"),
            )
            approval = LiveDispatchApproval(
                question_id="q1",
                run_id="test-run",
                endpoint=ENDPOINT,
                approval_reference="test-owner-approval",
                max_physical_attempts=4,
                policy_sha256=policy.policy_sha256,
                attempt_ledger_path=str(ledger_path),
                response_capture_directory=str(response_dir),
                phase_name="discovery",
                phase_scope_sha256="c" * 64,
                phase_attempt_cap=4,
                phase_approval_reference="fixture-stage-approval",
                phase_approval_sha256="d" * 64,
            )
            transport = GatedSparqlTransport(
                client,
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q1",
                method="discovery",
                run_id="test-run",
                phase_name="discovery",
                phase_scope_sha256="c" * 64,
                phase_attempt_cap=4,
                ledger=JsonlAttemptLedger(ledger_path),
                capture_store=FileResponseCaptureStore(response_dir),
                dispatch_approval=approval,
                trusted_approval_verifier=lambda _approval, _policy: True,
            )
            self.assertEqual(policy.max_total_attempts, 10)
            self.assertEqual(approval.max_physical_attempts, 4)
            self.assertEqual(transport.dispatch_approval, approval)
            with self.assertRaisesRegex(SparqlDispatchDenied, "PRODUCTION_CLIENT_REQUIRES_GATED_TRANSPORT"):
                client.request_once(
                    ENDPOINT,
                    "SELECT * WHERE { ?s ?p ?o }",
                    timeout_seconds=1,
                    allow_redirects=False,
                    automatic_retries=0,
                    max_response_bytes=100,
                    gate_binding=("q1", "other-run", policy.policy_sha256, approval.approval_reference),
                )
            self.assertFalse(ledger_path.exists())

    def test_production_transport_requires_independent_approval_verification(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            policy = make_policy(
                attempt_ledger_path=str(root / "attempts.jsonl"),
                response_capture_directory=str(root / "responses"),
                max_retries_per_query=0,
            )
            client = ProductionSparqlHttpClient(
                endpoint=ENDPOINT,
                allowed_hostname="kg.example.invalid",
                credential_source_ref="fixture-env:SPARQL_TOKEN",
                auth_header_provider=lambda: ("Authorization", "Bearer unused-fixture"),
            )
            approval = LiveDispatchApproval(
                question_id="q1",
                run_id="test-run",
                endpoint=ENDPOINT,
                approval_reference=policy.approval_reference,
                max_physical_attempts=4,
                policy_sha256=policy.policy_sha256,
                attempt_ledger_path=str(root / "attempts.jsonl"),
                response_capture_directory=str(root / "responses"),
                phase_name="discovery",
                phase_scope_sha256="c" * 64,
                phase_attempt_cap=4,
                phase_approval_reference="fixture-stage-approval",
                phase_approval_sha256="d" * 64,
            )
            kwargs = {
                "client": client,
                "policy": policy,
                "budget": SharedSparqlBudget(policy),
                "question_id": "q1",
                "method": "discovery",
                "run_id": "test-run",
                "phase_name": "discovery",
                "phase_scope_sha256": "c" * 64,
                "phase_attempt_cap": 4,
                "ledger": JsonlAttemptLedger(root / "attempts.jsonl"),
                "capture_store": FileResponseCaptureStore(root / "responses"),
                "dispatch_approval": approval,
            }
            with self.assertRaisesRegex(GatedTransportError, "independent trusted authorization verifier"):
                GatedSparqlTransport(**kwargs)
            with self.assertRaisesRegex(GatedTransportError, "authorization evidence is unverified"):
                GatedSparqlTransport(
                    **kwargs,
                    trusted_approval_verifier=lambda _approval, _policy: False,
                )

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
        self.assertTrue(transport.attempts[0]["response_capture_ref"].startswith("memory:"))
        self.assertEqual(response.dispatch_evidence["physical_attempts"], transport.attempts)

    def test_write_ahead_reservation_is_visible_before_client_dispatch(self):
        ledger = MemoryAttemptLedger()
        client = FakeSingleAttemptClient(http_response())
        client.on_request = lambda: self.assertEqual(ledger.events[0]["event"], "pre_dispatch_reservation")
        transport, _ = self.make_transport(client, ledger=ledger)
        transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual([event["event"] for event in ledger.events], ["pre_dispatch_reservation", "attempt_result"])

    def test_write_ahead_failure_prevents_client_dispatch(self):
        class BrokenLedger(MemoryAttemptLedger):
            def reserve_before_dispatch(self, record):
                raise OSError("disk unavailable")

        client = FakeSingleAttemptClient(http_response())
        transport, _ = self.make_transport(client, ledger=BrokenLedger())
        with self.assertRaisesRegex(SparqlDispatchDenied, "WRITE_AHEAD_LEDGER_FAILED"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(client.calls, [])

    def test_response_row_limit_fails_closed_and_preserves_capture(self):
        two_rows = [
            {"answer": {"type": "uri", "value": "http://rdf.freebase.com/ns/m.a"}},
            {"answer": {"type": "uri", "value": "http://rdf.freebase.com/ns/m.b"}},
        ]
        policy = make_policy(max_response_rows=1)
        client = FakeSingleAttemptClient(http_response(rows=two_rows))
        transport, _ = self.make_transport(client, policy=policy)
        with self.assertRaisesRegex(GatedTransportError, "RESPONSE_ROW_CAP"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(transport.attempts[0]["response_rows"], 2)
        self.assertTrue(transport.attempts[0]["response_capture_ref"].startswith("memory:"))

    def test_production_http_client_uses_injected_fake_response_without_network(self):
        class FakeHttpResponse:
            status = 200

            def __init__(self):
                self.read_limits = []

            def read(self, limit):
                self.read_limits.append(limit)
                if len(self.read_limits) > 1:
                    return b""
                return http_response().body

            def getheaders(self):
                return [("Content-Type", "application/sparql-results+json")]

        class FakeConnection:
            def __init__(self, response):
                self.response = response
                self.calls = []

            def request(self, method, target, *, body, headers):
                self.calls.append((method, target, body, headers))

            def getresponse(self):
                return self.response

            def close(self):
                pass

        response_obj = FakeHttpResponse()
        connection = FakeConnection(response_obj)
        factories = []

        def fake_factory(hostname, port, timeout):
            factories.append((hostname, port, timeout))
            return connection
        fake_factory.offline_test_only = True
        client = ProductionSparqlHttpClient(
            endpoint=ENDPOINT,
            allowed_hostname="kg.example.invalid",
            credential_source_ref="test-source-ref",
            auth_header_provider=lambda: ("Authorization", "Bearer fake-only"),
            connection_factory=fake_factory,
        )
        result = client.request_once(
            ENDPOINT,
            "SELECT * WHERE { ?s ?p ?o }",
            timeout_seconds=1.5,
            allow_redirects=False,
            automatic_retries=0,
            max_response_bytes=4096,
        )
        self.assertEqual(factories, [("kg.example.invalid", 443, 1.5)])
        self.assertEqual(len(connection.calls), 1)
        method, target, body, headers = connection.calls[0]
        self.assertEqual((method, target), ("POST", "/sparql"))
        self.assertEqual(body, b"SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(headers["Authorization"], "Bearer fake-only")
        self.assertIn(4096, response_obj.read_limits)
        self.assertFalse(result.tls_verified)
        self.assertEqual(result.transport_name, "injected_test_connection")

    def test_production_http_client_never_reads_beyond_response_byte_cap(self):
        class FakeHttpResponse:
            status = 200

            def __init__(self):
                self.read_limits = []

            def read(self, limit):
                self.read_limits.append(limit)
                return b"x" * min(limit, 100)

            def getheaders(self):
                return [("Content-Length", "100")]

            def isclosed(self):
                return False

        class FakeConnection:
            def __init__(self, response):
                self.response = response

            def request(self, *_args, **_kwargs):
                pass

            def getresponse(self):
                return self.response

            def close(self):
                pass

        response_obj = FakeHttpResponse()
        def fake_factory(*_args):
            return FakeConnection(response_obj)
        fake_factory.offline_test_only = True
        client = ProductionSparqlHttpClient(
            endpoint=ENDPOINT,
            allowed_hostname="kg.example.invalid",
            credential_source_ref="test-source-ref",
            auth_header_provider=lambda: ("Authorization", "Bearer fake-only"),
            connection_factory=fake_factory,
        )
        response = client.request_once(
            ENDPOINT,
            "SELECT * WHERE { ?s ?p ?o }",
            timeout_seconds=1,
            allow_redirects=False,
            automatic_retries=0,
            max_response_bytes=10,
        )
        self.assertEqual(response_obj.read_limits, [10])
        self.assertEqual(len(response.body), 10)
        self.assertTrue(response.body_truncated)

    def test_production_transport_requires_auth_before_http_request(self):
        class NeverConnect:
            def __init__(self):
                self.calls = 0

            def request(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError("must not request")

            def close(self):
                pass

        connection = NeverConnect()
        def fake_factory(*_args):
            return connection
        fake_factory.offline_test_only = True
        client = ProductionSparqlHttpClient(
            endpoint=ENDPOINT,
            allowed_hostname="kg.example.invalid",
            credential_source_ref="test-source-ref",
            auth_header_provider=lambda: None,
            connection_factory=fake_factory,
        )
        with self.assertRaisesRegex(SparqlDispatchDenied, "AUTHENTICATION_SOURCE_UNAVAILABLE"):
            client.request_once(
                ENDPOINT,
                "SELECT * WHERE { ?s ?p ?o }",
                timeout_seconds=1,
                allow_redirects=False,
                automatic_retries=0,
                max_response_bytes=100,
            )
        self.assertEqual(connection.calls, 0)

        invalid_header_client = ProductionSparqlHttpClient(
            endpoint=ENDPOINT,
            allowed_hostname="kg.example.invalid",
            credential_source_ref="test-source-ref",
            auth_header_provider=lambda: ("Authorization", "Bearer fake\r\nInjected: value"),
            connection_factory=fake_factory,
        )
        with self.assertRaisesRegex(SparqlDispatchDenied, "AUTHENTICATION_SOURCE_UNAVAILABLE"):
            invalid_header_client.request_once(
                ENDPOINT,
                "SELECT * WHERE { ?s ?p ?o }",
                timeout_seconds=1,
                allow_redirects=False,
                automatic_retries=0,
                max_response_bytes=100,
            )
        self.assertEqual(connection.calls, 0)

    def test_durable_ledger_and_response_capture_are_written_in_private_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ledger = JsonlAttemptLedger(root / "attempts.jsonl")
            capture = FileResponseCaptureStore(root / "responses")
            ledger.reserve_before_dispatch({
                "request_id": "q1:sparql:0001:01",
                "question_id": "q1",
                "method": "control",
                "run_id": "run",
                "logical_query_no": 1,
                "attempt_no": 1,
                "policy_sha256": "a" * 64,
                "request_sha256": "a" * 64,
                "max_total_physical_attempts": 2,
                "max_attempts_per_question_method": 1,
                "max_retries_per_query": 0,
                "max_total_spend_usd": 0.1,
                "max_total_wall_seconds": 10,
                "reserved_cost_usd": 0.1,
                "reserved_at_utc": "2026-12-07T00:00:00+00:00",
            })
            ref = capture.capture("q1:sparql:0001:01", b"fixture response")
            ledger.complete_attempt({"request_id": "q1:sparql:0001:01", "response_capture_ref": ref})
            self.assertEqual(len((root / "attempts.jsonl").read_text().splitlines()), 2)
            self.assertEqual(Path(ref).read_bytes(), b"fixture response")
            self.assertEqual((Path(ref).stat().st_mode & 0o777), 0o600)

    def test_durable_ledger_enforces_caps_across_transport_instances(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            ledger = JsonlAttemptLedger(Path(temp_dir) / "attempts.jsonl")
            reservation = {
                "request_id": "run:control:question:sparql:0001:01",
                "question_id": "q03",
                "method": "control",
                "run_id": "run",
                "logical_query_no": 1,
                "attempt_no": 1,
                "policy_sha256": "a" * 64,
                "max_total_physical_attempts": 2,
                "max_attempts_per_question_method": 1,
                "max_retries_per_query": 0,
                "max_total_spend_usd": 0.2,
                "max_total_wall_seconds": 10,
                "reserved_cost_usd": 0.1,
                "reserved_at_utc": "2026-12-07T00:00:00+00:00",
            }
            ledger.reserve_before_dispatch(reservation)
            second = {**reservation, "request_id": "run:control:question:sparql:0002:01", "logical_query_no": 2}
            with self.assertRaisesRegex(SparqlDispatchDenied, "QUESTION_METHOD_ATTEMPT_CAP"):
                ledger.reserve_before_dispatch(second)
            self.assertEqual(len((Path(temp_dir) / "attempts.jsonl").read_text().splitlines()), 1)

    def test_process_resume_replays_verified_capture_without_second_request(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ledger = JsonlAttemptLedger(root / "attempts.jsonl")
            captures = FileResponseCaptureStore(root / "responses")
            policy = make_policy(
                attempt_ledger_path=str(ledger.path),
                response_capture_directory=str(captures.directory),
            )
            query = "SELECT * WHERE { ?s ?p ?o } LIMIT 1"
            first_client = FakeSingleAttemptClient(http_response())
            first = GatedSparqlTransport(
                first_client,
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q1",
                method="control",
                run_id="test-run",
                ledger=ledger,
                capture_store=captures,
            )
            expected = first(query)
            self.assertEqual(len(first_client.calls), 1)

            resumed_client = FakeSingleAttemptClient()
            resumed_budget = SharedSparqlBudget(policy)
            resumed = GatedSparqlTransport(
                resumed_client,
                policy=policy,
                budget=resumed_budget,
                question_id="q1",
                method="control",
                run_id="test-run",
                ledger=ledger,
                capture_store=captures,
            )
            self.assertEqual(resumed(query), expected)
            self.assertEqual(resumed_client.calls, [])
            self.assertEqual(resumed_budget.reserved_attempts, 1)
            self.assertEqual(resumed.attempts[0]["outcome"], "completed")

    def test_process_resume_fails_closed_on_unknown_prior_dispatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ledger = JsonlAttemptLedger(root / "attempts.jsonl")
            captures = FileResponseCaptureStore(root / "responses")
            policy = make_policy(
                attempt_ledger_path=str(ledger.path),
                response_capture_directory=str(captures.directory),
            )
            query = "SELECT * WHERE { ?s ?p ?o } LIMIT 1"
            interrupted = GatedSparqlTransport(
                FakeSingleAttemptClient(KeyboardInterrupt()),
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q1",
                method="control",
                run_id="test-run",
                ledger=ledger,
                capture_store=captures,
            )
            with self.assertRaises(KeyboardInterrupt):
                interrupted(query)

            resumed_client = FakeSingleAttemptClient(http_response())
            resumed = GatedSparqlTransport(
                resumed_client,
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q1",
                method="control",
                run_id="test-run",
                ledger=ledger,
                capture_store=captures,
            )
            with self.assertRaisesRegex(GatedTransportError, "RESUME_PRIOR_ATTEMPT_AMBIGUOUS"):
                resumed(query)
            self.assertEqual(resumed_client.calls, [])
            self.assertEqual(resumed.budget.reserved_attempts, 1)

    def test_durable_stage_cap_cannot_be_reset_by_a_new_stage_scope(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            ledger = JsonlAttemptLedger(root / "attempts.jsonl")
            captures = FileResponseCaptureStore(root / "responses")
            policy = make_policy(
                attempt_ledger_path=str(ledger.path),
                response_capture_directory=str(captures.directory),
            )
            first_client = FakeSingleAttemptClient(http_response(), http_response())
            first = GatedSparqlTransport(
                first_client,
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q1",
                method="control",
                run_id="test-run",
                ledger=ledger,
                capture_store=captures,
                phase_name="execution",
                phase_scope_sha256="c" * 64,
                phase_attempt_cap=1,
            )
            first("SELECT * WHERE { ?s ?p ?o } LIMIT 1")
            with self.assertRaisesRegex(SparqlDispatchDenied, "STAGE_PHYSICAL_ATTEMPT_CAP"):
                first("SELECT * WHERE { ?s ?p ?o } LIMIT 2")
            self.assertEqual(len(first_client.calls), 1)

            changed_scope_client = FakeSingleAttemptClient(http_response())
            changed_scope = GatedSparqlTransport(
                changed_scope_client,
                policy=policy,
                budget=SharedSparqlBudget(policy),
                question_id="q1",
                method="control",
                run_id="test-run",
                ledger=ledger,
                capture_store=captures,
                phase_name="execution",
                phase_scope_sha256="d" * 64,
                phase_attempt_cap=2,
            )
            changed_scope.logical_queries = 2
            with self.assertRaisesRegex(SparqlDispatchDenied, "ATTEMPT_LEDGER_STAGE_SCOPE_MISMATCH"):
                changed_scope("SELECT * WHERE { ?s ?p ?o } LIMIT 3")
            self.assertEqual(changed_scope_client.calls, [])

    def test_mock_capture_manifest_never_verifies_as_real(self):
        verifier = transport_capture_manifest_verifier(
            {"schema": "cwq50.sparql-transport-capture.v1", "capture_origin": "mock_fixture"},
            lambda _manifest, _digest: True,
        )
        self.assertFalse(verifier(object()))

    def test_retryable_http_failure_is_counted_then_retried_once(self):
        service_failure = SparqlHttpResponse(503, ENDPOINT, 0, {"Content-Type": "text/plain"}, b"busy")
        client = FakeSingleAttemptClient(service_failure, http_response())
        transport, budget = self.make_transport(client, policy=make_policy(max_retries_per_query=1))
        result = transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(budget.reserved_attempts, 2)
        self.assertEqual([item["retry"] for item in transport.attempts], [False, True])
        self.assertEqual([item["outcome"] for item in transport.attempts], ["retryable_http_failure", "completed"])

    def test_oversized_retryable_http_response_stops_without_retry(self):
        policy = make_policy(max_retries_per_query=1, max_response_bytes=3)
        oversized_failure = SparqlHttpResponse(503, ENDPOINT, 0, {"Content-Type": "text/plain"}, b"oversized")
        client = FakeSingleAttemptClient(oversized_failure, http_response())
        transport, budget = self.make_transport(client, policy=policy)
        with self.assertRaisesRegex(GatedTransportError, "RESPONSE_SIZE_CAP"):
            transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(budget.reserved_attempts, 1)
        self.assertEqual(transport.attempts[0]["failure_code"], "RESPONSE_SIZE_CAP")

    def test_timeout_is_counted_and_retried_with_bounded_timeout(self):
        client = FakeSingleAttemptClient(TimeoutError("fake"), http_response())
        transport, budget = self.make_transport(client, policy=make_policy(max_retries_per_query=1))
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
        policy = make_policy(max_total_attempts=1, max_retries_per_query=1)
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
