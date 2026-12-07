from __future__ import annotations

import json
import hashlib
import tempfile
import unittest
from argparse import Namespace
from dataclasses import replace
from pathlib import Path

from evaluation.cwq50_q03_orchestrator import (
    Q03OrchestrationError,
    Q03RunJournal,
    StageAuthorization,
    _discovery_response_complete,
    _validate_q03_discovery_policy,
    build_relation_discovery_queries,
    evaluate_q03_discovery_dry_run,
    evaluate_q03_discovery_preflight,
    load_q03_gold_free_input,
    run_q03_discovery_stage,
    run_q03_discovery_cli,
    verify_dispatch_stage_binding,
)
from evaluation.gated_sparql_transport import LiveDispatchApproval, SparqlTransportPolicy
from evaluation.ssh_tunnel import SshTunnelBinding


ROOT = Path(__file__).resolve().parents[1]


class Q03OrchestratorTests(unittest.TestCase):
    def initialize(self, run_dir: Path):
        config = json.loads((ROOT / "reports" / "CWQ50_Q03_PILOT_CONFIG.template.json").read_text())
        config["dispatch_authorization"]["policy_sha256"] = "a" * 64
        config_path = run_dir.parent / "pilot-config.json"
        config_path.write_text(json.dumps(config))
        return Q03RunJournal.initialize(
            run_directory=run_dir,
            run_id="offline-q03-check",
            config_path=config_path,
            inputs_path=ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl",
        )

    @staticmethod
    def safe_discovery_policy(**overrides):
        binding = SshTunnelBinding(
            login_host="aspire2antu.nscc.sg",
            login_user="anh010",
            remote_host="x1002c1s4b0n0",
            remote_port=8890,
            local_port=18890,
            known_hosts_path="/private/tmp/q03-known-hosts",
            known_hosts_sha256="a" * 64,
            authentication_source_ref="interactive-password",
            pbs_job_id="26423883.pbs101",
        )
        values = {
            "endpoint": binding.logical_endpoint,
            "endpoint_allowlist": (binding.logical_endpoint,),
            "max_total_attempts": 4,
            "max_attempts_per_question_method": 4,
            "max_retries_per_query": 0,
            "request_timeout_seconds": 30,
            "max_total_wall_seconds": 300,
            "max_total_spend_usd": 1.0,
            "max_cost_per_attempt_usd": 0.25,
            "attempt_caps_by_method": (("discovery", 4), ("control", 1), ("treatment", 1)),
            "max_query_bytes": 262_144,
            "max_response_bytes": 1_000_000,
            "max_response_rows": 100,
            "allowed_hostname": binding.remote_host,
            "kg_snapshot_id": "fixture-local-fingerprint",
            "kg_snapshot_sha256": "b" * 64,
            "snapshot_provenance_ref": "fixture-source-proof",
            "source_provenance_ref": "fixture-db-manifest",
            "credential_source_ref": "interactive-password",
            "quota_evidence_ref": "fixture-approved-cost-envelope",
            "endpoint_completeness_evidence_ref": "fixture-completeness-limitations",
            "attempt_ledger_path": "/private/tmp/q03/attempts.jsonl",
            "response_capture_directory": "/private/tmp/q03/responses",
            "live_dispatch_enabled": True,
            "approval_reference": "fixture-separate-approval",
            "transport_security_mode": "ssh_local_tunnel",
            "ssh_tunnel_binding": binding,
            "scheduler_job_id": "26423883.pbs101",
            "scheduler_compute_host": "x1002c1s4b0n0",
            "dataset_manifest_sha256": "c" * 64,
            "named_graph_iri": "http://freebase.com",
        }
        values.update(overrides)
        return SparqlTransportPolicy(**values)

    def test_preflight_checks_saved_pbs_budget_evidence_hash_offline(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            evidence = root / "pbs-resource-evidence.txt"
            evidence.write_bytes(b"synthetic sanitized PBS resource evidence\n")
            config = json.loads((ROOT / "reports" / "CWQ50_Q03_PILOT_CONFIG.template.json").read_text())
            config["freebase"]["quota_evidence_ref"] = str(evidence)
            budget = config["discovery_only_limits_not_authorized"]["pbs_allocation_budget"]
            budget["evidence_ref"] = str(evidence)
            budget["evidence_sha256"] = hashlib.sha256(evidence.read_bytes()).hexdigest()
            config_path = root / "pilot-config.json"
            config_path.write_text(json.dumps(config))
            result = evaluate_q03_discovery_preflight(
                config_path,
                ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl",
                dataset_manifest_path=None,
            )
            self.assertIn("VIRTUOSO_DATASET_MANIFEST_FILE_REQUIRED", result["blockers"])
            self.assertNotIn("PBS_BUDGET_EVIDENCE_FILE_MISSING", result["blockers"])
            self.assertNotIn("PBS_BUDGET_EVIDENCE_FILE_HASH_MISMATCH", result["blockers"])

            budget["evidence_sha256"] = "f" * 64
            config_path.write_text(json.dumps(config))
            mismatched = evaluate_q03_discovery_preflight(
                config_path,
                ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl",
                dataset_manifest_path=None,
            )
            self.assertIn("PBS_BUDGET_EVIDENCE_FILE_HASH_MISMATCH", mismatched["blockers"])

    def test_discovery_orchestration_rechecks_every_requested_hard_limit(self):
        _validate_q03_discovery_policy(self.safe_discovery_policy())
        for field, value in (
            ("max_total_attempts", 5),
            ("max_attempts_per_question_method", 5),
            ("max_retries_per_query", 1),
            ("request_timeout_seconds", 30.1),
            ("max_total_wall_seconds", 300.1),
            ("max_query_bytes", 262_145),
            ("max_response_bytes", 1_000_001),
            ("max_response_rows", 101),
        ):
            with self.subTest(field=field):
                policy = self.safe_discovery_policy(**{field: value})
                with self.assertRaisesRegex(Q03OrchestrationError, "DISCOVERY_POLICY_EXCEEDS_APPROVED_SAFETY_CEILINGS"):
                    _validate_q03_discovery_policy(policy)

    def test_discovery_stops_at_row_cap_or_transport_truncation(self):
        self.assertTrue(_discovery_response_complete(99, False))
        self.assertFalse(_discovery_response_complete(100, False))
        self.assertFalse(_discovery_response_complete(42, True))
        self.assertFalse(_discovery_response_complete(0, None))

    def test_loads_exact_gold_free_q03_and_builds_four_cor_root_queries(self):
        visible, projection_hash, input_hash = load_q03_gold_free_input(
            ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl"
        )
        self.assertEqual(visible.question_id, "WebQTrn-1659_920387fd69ba8ecf8b37f30c53a296c5")
        self.assertEqual(len(visible.topic_entity_ids), 2)
        self.assertEqual(len(projection_hash), 64)
        self.assertEqual(len(input_hash), 64)
        queries = build_relation_discovery_queries(visible)
        self.assertEqual(len(queries), 4)
        self.assertIn("ns:m.07c1_2 ?relation ?x", queries[0]["query"])
        self.assertIn("?x ?relation ns:m.07c1_2", queries[1]["query"])
        self.assertIn("ns:m.052tn3j ?relation ?x", queries[2]["query"])
        self.assertTrue(all("GRAPH <http://freebase.com>" in item["query"] for item in queries))
        self.assertIn("LIMIT 100", queries[0]["query"])

    def test_scheduler_confirmation_pins_endpoint_tunnel_and_named_graph(self):
        config = json.loads((ROOT / "reports" / "CWQ50_Q03_PILOT_CONFIG.template.json").read_text())
        observed = config["scheduler_observation"]
        self.assertEqual(observed["job_id"], "26423883.pbs101")
        self.assertEqual(observed["state"], "R")
        self.assertEqual(observed["compute_host"], "x1002c1s4b0n0")
        self.assertEqual(config["freebase"]["endpoint"], "http://x1002c1s4b0n0:8890/sparql")
        self.assertEqual(config["freebase"]["named_graph_iri"], "http://freebase.com")
        self.assertEqual(config["freebase"]["ssh_tunnel_binding"]["remote_host"], observed["compute_host"])

        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            config_path = Path(temp) / "pilot-config.json"
            config["dispatch_authorization"]["policy_sha256"] = "a" * 64
            config["freebase"]["ssh_tunnel_binding"]["remote_host"] = "different-node.example"
            config_path.write_text(json.dumps(config))
            with self.assertRaisesRegex(Q03OrchestrationError, "SCHEDULER_ENDPOINT_GRAPH_BINDING_MISMATCH"):
                Q03RunJournal.initialize(
                    run_directory=run_dir,
                    run_id="route-mismatch",
                    config_path=config_path,
                    inputs_path=ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl",
                )
            self.assertFalse(run_dir.exists())

    def test_mock_http_client_cannot_be_recorded_as_runtime_discovery(self):
        class FakeClient:
            offline_test_only = True
            calls = []

            def request_once(self, *_args, **_kwargs):
                self.calls.append("request")
                raise AssertionError("the live stage must reject fake clients before dispatch")

        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            journal, _ = self.initialize(run_dir)
            visible, _projection_hash, _input_hash = load_q03_gold_free_input(
                ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl"
            )
            client = FakeClient()
            with self.assertRaisesRegex(Q03OrchestrationError, "REAL_DISCOVERY_REQUIRES_BUILTIN_VERIFIED_PRODUCTION_TRANSPORT"):
                run_q03_discovery_stage(
                    journal=journal,
                    question_input=visible,
                    policy=None,
                    client=client,
                    dispatch_approval=None,
                    trusted_dispatch_verifier=None,
                    stage_authorization=None,
                    trusted_stage_authorization_verifier=None,
                    trusted_discovery_capture_verifier=None,
                    ledger=None,
                    capture_store=None,
                )
            self.assertEqual(client.calls, [])
            self.assertEqual(journal.status()["stage"], "initialized")

    def test_initialize_and_status_are_offline_and_report_missing_gates(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            journal, result = self.initialize(run_dir)
            self.assertEqual(result["status"], "PREPARED_OFFLINE")
            self.assertFalse(result["dispatch_attempted"])
            self.assertFalse(result["network_used"])
            self.assertTrue(result["blockers"])
            state = journal.status()
            self.assertEqual(state["stage"], "initialized")
            self.assertEqual(state["next_stage"], "discovery_captured")
            self.assertFalse(state["network_used"])

    def test_discovery_dry_run_renders_only_frozen_graph_scoped_queries(self):
        result = evaluate_q03_discovery_dry_run(
            ROOT / "reports" / "CWQ50_Q03_PILOT_CONFIG.template.json",
            ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl",
        )
        self.assertEqual(result["status"], "DRY_RUN_BLOCKED")
        self.assertEqual(result["query_count"], 4)
        self.assertTrue(result["run_id"].startswith("q03d-26423883-pbs101-"))
        self.assertTrue(all("GRAPH <http://freebase.com>" in item["query"] for item in result["queries"]))
        self.assertTrue(all(len(item["query_sha256"]) == 64 for item in result["queries"]))
        self.assertIn("VIRTUOSO_DATASET_MANIFEST_FILE_REQUIRED", result["blockers"])
        self.assertTrue(result["runtime_checks"]["pbs_job_state_and_compute_host_rechecked_over_authenticated_ssh_before_each_sparql_attempt"])
        self.assertFalse(result["contains_gold_or_labels"])
        self.assertFalse(result["dispatch_attempted"])
        self.assertFalse(result["network_used"])

    def test_discovery_cli_fails_closed_on_template_without_network_or_run_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "must-not-be-created"
            args = Namespace(
                config=ROOT / "reports" / "CWQ50_Q03_PILOT_CONFIG.template.json",
                inputs=ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl",
                dataset_manifest=None,
                run_dir=run_dir,
                run_id="unapproved-q03-discovery",
            )
            result = run_q03_discovery_cli(args)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertFalse(result["dispatch_attempted"])
            self.assertFalse(result["network_used"])
            self.assertIn("LIVE_DISCOVERY_DISABLED_IN_CONFIG", result["blockers"])
            self.assertFalse(run_dir.exists())

    def test_existing_run_directory_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            self.initialize(run_dir)
            with self.assertRaisesRegex(Q03OrchestrationError, "refusing to overwrite"):
                self.initialize(run_dir)

    def test_discovery_checkpoint_requires_separate_verified_stage_authorization(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            journal, _ = self.initialize(run_dir)
            latest = journal.latest
            auth = StageAuthorization(
                stage="discovery",
                run_id=latest["run_id"],
                question_id=latest["question_id"],
                config_sha256=latest["config_sha256"],
                policy_sha256=latest["policy_sha256"],
                endpoint=latest["endpoint"],
                previous_checkpoint_sha256=latest["checkpoint_sha256"],
                max_physical_attempts=4,
                authorization_reference="fixture-approval",
                evidence_sha256="b" * 64,
            )
            artifact = {"origin": "mock_fixture", "stage": "discovery"}
            with self.assertRaisesRegex(Q03OrchestrationError, "TRUSTED_STAGE_EVIDENCE_VERIFIER_MISSING"):
                journal.advance(
                    stage="discovery_captured",
                    artifact_name="discovery.json",
                    artifact=artifact,
                    trusted_evidence_verifier=None,
                    authorization=auth,
                    trusted_authorization_verifier=lambda _auth: True,
                )
            self.assertEqual(journal.status()["stage"], "initialized")
            with self.assertRaisesRegex(Q03OrchestrationError, "TRUSTED_STAGE_AUTHORIZATION_VERIFIER_MISSING"):
                journal.advance(
                    stage="discovery_captured",
                    artifact_name="discovery.json",
                    artifact=artifact,
                    trusted_evidence_verifier=lambda *_args: True,
                    authorization=auth,
                    trusted_authorization_verifier=None,
                )
            self.assertEqual(journal.status()["stage"], "initialized")

    def test_mock_fixture_cannot_advance_without_explicit_external_trust_callback(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            journal, _ = self.initialize(run_dir)
            latest = journal.latest
            auth = StageAuthorization(
                stage="discovery",
                run_id=latest["run_id"],
                question_id=latest["question_id"],
                config_sha256=latest["config_sha256"],
                policy_sha256=latest["policy_sha256"],
                endpoint=latest["endpoint"],
                previous_checkpoint_sha256=latest["checkpoint_sha256"],
                max_physical_attempts=4,
                authorization_reference="fixture-approval",
                evidence_sha256="b" * 64,
            )
            with self.assertRaisesRegex(Q03OrchestrationError, "STAGE_EVIDENCE_UNVERIFIED"):
                journal.advance(
                    stage="discovery_captured",
                    artifact_name="mock-discovery.json",
                    artifact={"origin": "mock_fixture"},
                    trusted_evidence_verifier=lambda *_args: False,
                    authorization=auth,
                    trusted_authorization_verifier=lambda _auth: True,
                )
            self.assertEqual(journal.status()["stage"], "initialized")

    def test_verified_stage_checkpoint_is_hash_chained_and_artifact_pinned(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            journal, _ = self.initialize(run_dir)
            latest = journal.latest
            auth = StageAuthorization(
                stage="discovery",
                run_id=latest["run_id"],
                question_id=latest["question_id"],
                config_sha256=latest["config_sha256"],
                policy_sha256=latest["policy_sha256"],
                endpoint=latest["endpoint"],
                previous_checkpoint_sha256=latest["checkpoint_sha256"],
                max_physical_attempts=4,
                authorization_reference="fixture-approval",
                evidence_sha256="b" * 64,
            )
            journal.advance(
                stage="discovery_captured",
                artifact_name="mock-discovery.json",
                artifact={"origin": "mock_fixture"},
                trusted_evidence_verifier=lambda _stage, item, _digest: item.get("origin") == "mock_fixture",
                authorization=auth,
                trusted_authorization_verifier=lambda _auth: True,
            )
            self.assertEqual(journal.status()["stage"], "discovery_captured")
            artifact_path = run_dir / "artifacts" / "mock-discovery.json"
            artifact_path.write_text('{"origin":"changed"}')
            with self.assertRaisesRegex(Q03OrchestrationError, "artifact hash mismatch"):
                journal.status()

    def test_stage_authorization_cannot_be_reused_after_checkpoint_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            journal, _ = self.initialize(run_dir)
            latest = journal.latest
            auth = StageAuthorization(
                stage="discovery",
                run_id=latest["run_id"],
                question_id=latest["question_id"],
                config_sha256=latest["config_sha256"],
                policy_sha256=latest["policy_sha256"],
                endpoint=latest["endpoint"],
                previous_checkpoint_sha256="c" * 64,
                max_physical_attempts=4,
                authorization_reference="fixture-approval",
                evidence_sha256="b" * 64,
            )
            with self.assertRaisesRegex(Q03OrchestrationError, "SCOPE_MISMATCH"):
                journal.advance(
                    stage="discovery_captured",
                    artifact_name="discovery.json",
                    artifact={"origin": "mock_fixture"},
                    trusted_evidence_verifier=lambda *_args: True,
                    authorization=auth,
                    trusted_authorization_verifier=lambda _auth: True,
                )

    def test_dispatch_approval_must_bind_exact_verified_stage_authorization(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            journal, _ = self.initialize(run_dir)
            latest = journal.latest
            authorization = StageAuthorization(
                stage="discovery",
                run_id=latest["run_id"],
                question_id=latest["question_id"],
                config_sha256=latest["config_sha256"],
                policy_sha256=latest["policy_sha256"],
                endpoint=latest["endpoint"],
                previous_checkpoint_sha256=latest["checkpoint_sha256"],
                max_physical_attempts=4,
                authorization_reference="fixture-stage-grant",
                evidence_sha256="b" * 64,
            )
            approval = LiveDispatchApproval(
                question_id=latest["question_id"],
                run_id=latest["run_id"],
                endpoint=latest["endpoint"],
                approval_reference="fixture-owner-grant",
                max_physical_attempts=4,
                policy_sha256=latest["policy_sha256"],
                attempt_ledger_path=str(Path(temp) / "attempts.jsonl"),
                response_capture_directory=str(Path(temp) / "responses"),
                phase_name=authorization.stage,
                phase_scope_sha256=authorization.scope_sha256,
                phase_attempt_cap=authorization.max_physical_attempts,
                phase_approval_reference=authorization.authorization_reference,
                phase_approval_sha256=authorization.authorization_sha256,
            )
            verify_dispatch_stage_binding(approval, authorization)
            with self.assertRaisesRegex(Q03OrchestrationError, "STAGE_DISPATCH_APPROVAL_BINDING_MISMATCH"):
                verify_dispatch_stage_binding(
                    replace(approval, phase_approval_reference="other-stage-grant"),
                    authorization,
                )


if __name__ == "__main__":
    unittest.main()
