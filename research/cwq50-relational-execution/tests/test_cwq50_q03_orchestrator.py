from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from evaluation.cwq50_q03_orchestrator import (
    Q03OrchestrationError,
    Q03RunJournal,
    StageAuthorization,
    build_relation_discovery_queries,
    load_q03_gold_free_input,
    run_q03_discovery_stage,
    verify_dispatch_stage_binding,
)
from evaluation.gated_sparql_transport import LiveDispatchApproval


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
