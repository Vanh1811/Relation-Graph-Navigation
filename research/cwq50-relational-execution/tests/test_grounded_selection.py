from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from evaluation import cwq50_harness as harness
from evaluation.cwq50_id_scorer import score_answer_ids
from evaluation.cwq50_single_question_pilot import (
    LivePilotConfig,
    Q03_INPUT_SHA256,
    Q03_QUESTION_ID,
    SingleQuestionPilotError,
    live_pilot_blockers,
    require_live_pilot_ready,
    run_offline_mock_paired,
)
from evaluation.gated_sparql_transport import transport_capture_manifest_verifier
from evaluation.nscc_pbs import runtime_binding_sha256
from evaluation.grounded_selection import (
    ReviewedSelectionDecision,
    SelectionDecisionError,
    create_reviewed_selection_decision,
    select_and_build_grounded_plan,
)
from evaluation.plan_generation import GoldFreePlanInput
from evaluation.relation_grounding import (
    DiscoveryQueryEvidence,
    GroundingStatus,
    SelectedRelationEvidence,
    create_relation_discovery_artifact,
)
from relational.bindings import BindingValue, CompletenessState, ValueKind
from relational.plan import And, Direction, Or, RelationAtom, RelationalPlan, Variable


ROOT = Path(__file__).resolve().parents[1]
Q03 = Q03_QUESTION_ID
TOPIC_PLAYER = "m.07c1_2"
TOPIC_MASCOT = "m.052tn3j"
REL_PLAYER_TEAM = "mock.rel.player_team"
REL_MASCOT_TEAM = "mock.rel.mascot_team"


def sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def load_q03() -> GoldFreePlanInput:
    path = ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["question_id"] == Q03:
            return GoldFreePlanInput.from_record(record)
    raise AssertionError("Q03 is absent from the pinned gold-free projection")


def make_query(question: GoldFreePlanInput, query_id: str, topic: str, direction: Direction, relation: str):
    response = json.dumps({
        "results": {"bindings": [
            {"relation": {"type": "uri", "value": f"http://rdf.freebase.com/ns/{relation}"}}
        ]}
    }, sort_keys=True).encode("utf-8")
    return DiscoveryQueryEvidence.capture(
        query_id=query_id,
        topic_entity_id=topic,
        path_context_sha256=sha("empty-path-context"),
        direction=direction,
        query_text=f"SELECT ?relation WHERE {{ <{topic}> ?relation ?value }} # {direction.value}",
        response_bytes=response,
        status="ok",
        completeness=CompletenessState.COMPLETE,
        captured_row_count=1,
        reported_row_count=1,
        physical_attempts=1,
        candidate_relation_ids=(relation,),
        kg_snapshot_id="synthetic-snapshot-v1",
        kg_snapshot_sha256=sha("synthetic-snapshot-content"),
    )


def make_plan() -> RelationalPlan:
    team = Variable("team", ValueKind.URI)
    return RelationalPlan(
        root=And(
            RelationAtom(BindingValue.uri(TOPIC_PLAYER), REL_PLAYER_TEAM, team),
            RelationAtom(BindingValue.uri(TOPIC_MASCOT), REL_MASCOT_TEAM, team),
        ),
        answer=team,
    )


def make_grounding(question: GoldFreePlanInput, *, origin: str = "mock_fixture"):
    head_player = make_query(question, "q-player-forward", TOPIC_PLAYER, Direction.FORWARD, REL_PLAYER_TEAM)
    tail_player = make_query(question, "q-player-reverse", TOPIC_PLAYER, Direction.REVERSE, REL_PLAYER_TEAM)
    head_mascot = make_query(question, "q-mascot-forward", TOPIC_MASCOT, Direction.FORWARD, REL_MASCOT_TEAM)
    tail_mascot = make_query(question, "q-mascot-reverse", TOPIC_MASCOT, Direction.REVERSE, REL_MASCOT_TEAM)
    selected = (
        SelectedRelationEvidence(REL_PLAYER_TEAM, Direction.FORWARD, "q-player-forward", 1),
        SelectedRelationEvidence(REL_MASCOT_TEAM, Direction.FORWARD, "q-mascot-forward", 2),
    )
    artifact = create_relation_discovery_artifact(
        question_input=question,
        kg_snapshot_id="synthetic-snapshot-v1",
        kg_snapshot_sha256=sha("synthetic-snapshot-content"),
        origin=origin,
        capture_run_id="synthetic-q03-discovery",
        capture_code_sha256=sha("synthetic-capture-code"),
        endpoint_url="https://fixture.invalid/sparql" if origin == "captured_runtime" else None,
        source_provenance_ref="synthetic-source-record" if origin == "captured_runtime" else None,
        queries=(head_player, tail_player, head_mascot, tail_mascot),
        selected=selected,
        selector_id="synthetic-reviewed-selection",
        selection_config_sha256=sha("synthetic-selection-config"),
        selection_response_sha256=sha("synthetic-selection-response"),
    )
    return artifact, selected


def make_transport_manifest(artifact):
    endpoint = artifact.endpoint_url
    host = "fixture.invalid"
    policy_sha256 = sha("fixture-live-policy")
    attempts = []
    for index, query in enumerate(artifact.queries, start=1):
        attempts.append({
            "request_id": f"fixture:discovery:query{index}:01",
            "attempt_no": 1,
            "logical_query_no": index,
            "question_id": artifact.question_id,
            "method": "discovery",
            "run_id": artifact.capture_run_id,
            "outcome": "completed",
            "request_sha256": query.query_sha256,
            "endpoint_url": endpoint,
            "allowed_hostname": host,
            "dispatched": True,
            "response_sha256": query.response_sha256,
            "response_capture_ref": f"fixture-response-{index}",
            "response_rows": query.captured_row_count,
            "http_status": 200,
            "redirect_count": 0,
            "final_url": endpoint,
            "final_url_matches_allowlist": True,
            "tls_verified": True,
            "secure_channel_verified": True,
            "transport_security_mode": "https_tls",
            "tunnel_binding_sha256": None,
            "local_connection_endpoint": None,
            "tls_peer_certificate_sha256": sha("fixture-peer-certificate"),
            "transport_name": "python_https_verified_tls",
            "policy_sha256": policy_sha256,
        })
    payload = {
        "schema": "cwq50.sparql-transport-capture.v1",
        "capture_origin": "captured_runtime",
        "question_id": artifact.question_id,
        "question_input_sha256": artifact.question_input_sha256,
        "run_id": artifact.capture_run_id,
        "method": "discovery",
        "endpoint_url": endpoint,
        "allowed_hostname": host,
        "transport_security_mode": "https_tls",
        "ssh_tunnel_binding": None,
        "ssh_tunnel_binding_sha256": None,
        "local_connection_endpoint": None,
        "kg_snapshot_id": artifact.kg_snapshot_id,
        "kg_snapshot_sha256": artifact.kg_snapshot_sha256,
        "snapshot_provenance_ref": "fixture-snapshot-proof",
        "source_provenance_ref": artifact.source_provenance_ref,
        "credential_source_ref": "fixture-env:SPARQL_KEY",
        "quota_evidence_ref": "fixture-quota-proof",
        "endpoint_completeness_evidence_ref": "fixture-completeness-proof",
        "scheduler_job_id": "fixture-job.pbs101",
        "scheduler_compute_host": host,
        "dataset_manifest_sha256": sha("fixture-dataset-manifest"),
        "named_graph_iri": "http://freebase.com",
        "runtime_binding_sha256": runtime_binding_sha256(
            job_id="fixture-job.pbs101",
            compute_host=host,
            endpoint=endpoint,
            graph_iri="http://freebase.com",
            dataset_manifest_sha256=sha("fixture-dataset-manifest"),
            tunnel_binding_sha256=None,
        ),
        "policy_sha256": policy_sha256,
        "attempt_ledger_ref": "/private/tmp/q03-fixture/attempts.jsonl",
        "attempt_ledger_sha256": sha("fixture-ledger-content"),
        "response_capture_directory": "/private/tmp/q03-fixture/responses",
        "approval_reference": "fixture-owner-approval",
        "attempts": attempts,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {**payload, "manifest_sha256": digest}


def make_decision(question: GoldFreePlanInput, selected, plan=None):
    return create_reviewed_selection_decision(
        question_input=question,
        question_structure="conjunction",
        question_evidence="play for that had Rocky the Mountain Lion as a mascot",
        rationale="Synthetic fixture decision only; predicate semantics are supplied for interface testing.",
        decision_id="synthetic-q03-decision-1",
        reviewer_id="synthetic-fixture-reviewer",
        review_record_sha256=sha("synthetic-review-record"),
        plan=plan or make_plan(),
        selected_relations=selected,
    )


class Q03MockSparqlService:
    offline_mock_only = True

    def __init__(self):
        self.queries: list[str] = []

    @staticmethod
    def uri(entity_id: str) -> dict[str, str]:
        return {"type": "uri", "value": f"http://rdf.freebase.com/ns/{entity_id}"}

    def execute(self, query: str, *, timeout_seconds: float):
        self.queries.append(query)
        if timeout_seconds <= 0:
            raise AssertionError("mock request timeout must be positive")
        has_player = "mock.rel.player_team" in query
        has_mascot = "mock.rel.mascot_team" in query
        if has_player and has_mascot:
            rows = [{"team": self.uri("m.team_a")}]
        elif has_player:
            rows = [{"team": self.uri("m.team_a")}, {"team": self.uri("m.team_b")}]
        elif has_mascot:
            rows = [{"team": self.uri("m.team_a")}]
        else:
            raise AssertionError("unexpected SPARQL query in the mock fixture")
        return {"status": "ok", "timed_out": False, "rows": rows}


class GroundedSelectionTests(unittest.TestCase):
    def setUp(self):
        self.question = load_q03()
        self.artifact, self.selected = make_grounding(self.question)
        self.decision = make_decision(self.question, self.selected)

    def test_review_decision_replays_and_mock_q03_plan_is_grounded(self):
        decoded = ReviewedSelectionDecision.from_dict(json.loads(json.dumps(self.decision.to_dict())))
        self.assertEqual(decoded.decision_sha256, self.decision.decision_sha256)
        outcome = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=self.artifact.to_dict(),
            decision=decoded,
            capture_verifier=lambda _artifact: True,
            decision_verifier=lambda _decision, _artifact: True,
        )
        self.assertEqual(outcome.status, GroundingStatus.MOCK_GROUNDED)
        self.assertEqual(outcome.plan_sha256, self.decision.plan.sha256)
        self.assertEqual(outcome.plan.variables["team"].expected_kind, ValueKind.URI)
        self.assertEqual(len(outcome.atom_evidence), 2)
        self.assertTrue(all(item["selection_decision_sha256"] == decoded.decision_sha256 for item in outcome.atom_evidence))

    def test_review_contract_rejects_non_conjunction_question_structures(self):
        with self.assertRaisesRegex(SelectionDecisionError, "only conjunction is enabled"):
            create_reviewed_selection_decision(
                question_input=self.question,
                question_structure="aggregation",
                question_evidence="play for",
                rationale="unsupported fixture",
                decision_id="synthetic-unsupported",
                reviewer_id="synthetic-fixture-reviewer",
                review_record_sha256=sha("synthetic-unsupported-review"),
                plan=make_plan(),
                selected_relations=self.selected,
            )

    def test_semantic_selector_abstains_without_decision_or_question_evidence(self):
        no_decision = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=self.artifact,
            decision=None,
        )
        self.assertEqual(no_decision.reason_code, "SELECTION_DECISION_MISSING")
        bad_evidence = make_decision(self.question, self.selected)
        bad_evidence = create_reviewed_selection_decision(
            question_input=self.question,
            question_structure="conjunction",
            question_evidence="gold-derived phrase absent from the question",
            rationale=bad_evidence.rationale,
            decision_id=bad_evidence.decision_id,
            reviewer_id=bad_evidence.reviewer_id,
            review_record_sha256=bad_evidence.review_record_sha256,
            plan=bad_evidence.plan,
            selected_relations=bad_evidence.selected_relations,
        )
        outcome = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=self.artifact,
            decision=bad_evidence,
        )
        self.assertEqual(outcome.reason_code, "QUESTION_EVIDENCE_NOT_FOUND")

    def test_unsupported_or_and_unselected_predicate_are_rejected(self):
        team = Variable("team", ValueKind.URI)
        unsupported = RelationalPlan(
            Or((
                RelationAtom(BindingValue.uri(TOPIC_PLAYER), REL_PLAYER_TEAM, team),
                RelationAtom(BindingValue.uri(TOPIC_MASCOT), REL_MASCOT_TEAM, team),
            )),
            team,
        )
        unsupported_decision = make_decision(self.question, self.selected, unsupported)
        rejected = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=self.artifact,
            decision=unsupported_decision,
        )
        self.assertEqual(rejected.reason_code, "UNSUPPORTED_OR_INVALID_TYPED_PLAN")

        unselected_plan = RelationalPlan(
            And(
                RelationAtom(BindingValue.uri(TOPIC_PLAYER), "mock.rel.not_discovered", team),
                RelationAtom(BindingValue.uri(TOPIC_MASCOT), REL_MASCOT_TEAM, team),
            ),
            team,
        )
        unselected_decision = make_decision(self.question, self.selected, unselected_plan)
        rejected = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=self.artifact,
            decision=unselected_decision,
        )
        self.assertEqual(rejected.reason_code, "PLAN_USES_UNSELECTED_RELATION")

    def test_self_declared_runtime_origin_is_not_real_grounded(self):
        artifact, selected = make_grounding(self.question, origin="captured_runtime")
        decision = make_decision(self.question, selected)
        outcome = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=artifact,
            decision=decision,
        )
        self.assertEqual(outcome.status, GroundingStatus.UNGROUNDED)
        self.assertEqual(outcome.reason_code, "CAPTURE_PROVENANCE_UNVERIFIED")
        self.assertEqual(artifact.endpoint_url, "https://fixture.invalid/sparql")
        self.assertEqual(artifact.source_provenance_ref, "synthetic-source-record")

    def test_q03_mock_pipeline_pairs_one_plan_checks_trace_ledger_then_scores_downstream(self):
        outcome = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=self.artifact,
            decision=self.decision,
        )
        service = Q03MockSparqlService()
        with tempfile.TemporaryDirectory() as tmp:
            result = run_offline_mock_paired(
                question_id=Q03,
                outcome=outcome,
                service=service,
                output_dir=tmp,
            )
            self.assertEqual(result["evidence_class"], "SYNTHETIC_MOCK_ONLY")
            self.assertEqual(result["control"]["plan_sha256"], result["treatment"]["plan_sha256"])
            self.assertEqual(result["control"]["accounting"]["sparql_attempts"], 2)
            self.assertEqual(result["treatment"]["accounting"]["sparql_attempts"], 1)
            self.assertEqual(len(service.queries), 3)

            # Gold enters only after plan generation, paired execution and audit.
            answer_rows = result["treatment"]["typed_result_rows"]
            predicted_ids = [row["bindings"]["team"]["value"] for row in answer_rows]
            synthetic_score = score_answer_ids(["m.team_a"], predicted_ids)
            self.assertTrue(synthetic_score["exact_match"])

    def test_missing_live_endpoint_snapshot_budgets_and_transport_fail_closed(self):
        blockers = live_pilot_blockers(
            question_id=Q03,
            outcome=None,
            discovery_artifact=None,
            config=LivePilotConfig(),
        )
        self.assertIn("ENDPOINT_UNKNOWN", blockers)
        self.assertIn("KG_SNAPSHOT_ID_OR_HASH_UNKNOWN", blockers)
        self.assertIn("VERIFIED_DISCOVERY_ARTIFACT_MISSING", blockers)
        self.assertIn("LIVE_DISPATCH_DISABLED", blockers)
        self.assertIn("EXPLICIT_OWNER_AUTHORIZATION_MISSING", blockers)
        self.assertIn("AUTHENTICATION_SOURCE_UNKNOWN", blockers)
        self.assertIn("ENDPOINT_QUOTA_EVIDENCE_MISSING", blockers)
        unknown_config = LivePilotConfig(
            endpoint="https://kg.example/sparql",
            allowed_host="kg.example",
            snapshot_id="UNKNOWN",
            snapshot_sha256="UNKNOWN",
            source_provenance_ref="UNKNOWN",
            max_spend_usd=0,
            zero_cost_quota_evidence="UNKNOWN",
        )
        unknown_blockers = live_pilot_blockers(
            question_id=Q03,
            outcome=None,
            discovery_artifact=None,
            config=unknown_config,
        )
        self.assertIn("SOURCE_PROVENANCE_REFERENCE_MISSING", unknown_blockers)
        self.assertIn("ZERO_COST_QUOTA_EVIDENCE_MISSING", unknown_blockers)
        self.assertIn("KG_SNAPSHOT_ID_OR_HASH_UNKNOWN", unknown_blockers)
        runtime_artifact, _ = make_grounding(self.question, origin="captured_runtime")
        mismatch_config = LivePilotConfig(
            endpoint="https://other.example/sparql",
            allowed_host="other.example",
            snapshot_id=runtime_artifact.kg_snapshot_id,
            snapshot_sha256=runtime_artifact.kg_snapshot_sha256,
            source_provenance_ref=runtime_artifact.source_provenance_ref,
            max_discovery_attempts=3,
            max_control_attempts=4,
            max_treatment_attempts=2,
            max_total_attempts=9,
            max_retries_per_query=0,
            max_response_rows=100,
            max_response_bytes=1,
            request_timeout_seconds=30,
            total_timeout_seconds=300,
            max_spend_usd=0,
            zero_cost_quota_evidence="synthetic-quota-evidence",
        )
        mismatch_blockers = live_pilot_blockers(
            question_id=Q03,
            outcome=None,
            discovery_artifact=runtime_artifact.to_dict(),
            config=mismatch_config,
        )
        self.assertIn("DISCOVERY_ENDPOINT_MISMATCH", mismatch_blockers)
        self.assertIn("DISCOVERY_ATTEMPT_CAP_EXCEEDED", mismatch_blockers)
        self.assertIn("DISCOVERY_RESPONSE_BYTE_CAP_EXCEEDED", mismatch_blockers)
        self.assertIn("REAL_GROUNDED_SELECTION_REQUIRED", mismatch_blockers)
        self.assertIn("EXACT_SINGLE_ENDPOINT_ALLOWLIST_REQUIRED", mismatch_blockers)
        with self.assertRaisesRegex(SingleQuestionPilotError, "live pilot blocked"):
            require_live_pilot_ready(
                question_id=Q03,
                outcome=None,
                discovery_artifact=None,
                config=LivePilotConfig(),
            )
        with self.assertRaises(SingleQuestionPilotError):
            run_offline_mock_paired(
                question_id=Q03,
                outcome=select_and_build_grounded_plan(
                    question_input=self.question,
                    discovery_artifact=self.artifact,
                    decision=None,
                ),
                service=Q03MockSparqlService(),
                output_dir="/private/tmp/should-not-run",
            )

    def test_q03_preflight_requires_trusted_transport_and_selection_attestations(self):
        artifact, selected = make_grounding(self.question, origin="captured_runtime")
        decision = make_decision(self.question, selected)
        outcome = select_and_build_grounded_plan(
            question_input=self.question,
            discovery_artifact=artifact,
            decision=decision,
            capture_verifier=lambda _artifact: True,
            decision_verifier=lambda _decision, _artifact: True,
        )
        self.assertEqual(outcome.status, GroundingStatus.REAL_GROUNDED)
        manifest = make_transport_manifest(artifact)
        capture_verifier = transport_capture_manifest_verifier(manifest, lambda _manifest, _digest: True)
        self.assertTrue(capture_verifier(artifact))
        config = LivePilotConfig(
            gold_free_projection_sha256="cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba",
            gold_free_question_input_sha256=Q03_INPUT_SHA256,
            endpoint=artifact.endpoint_url,
            allowed_host="fixture.invalid",
            endpoint_allowlist=(artifact.endpoint_url,),
            snapshot_id=artifact.kg_snapshot_id,
            snapshot_sha256=artifact.kg_snapshot_sha256,
            snapshot_provenance_ref="fixture-snapshot-proof",
            source_provenance_ref=artifact.source_provenance_ref,
            credential_source_ref="fixture-env:SPARQL_KEY",
            quota_evidence_ref="fixture-quota-proof",
            endpoint_completeness_evidence_ref="fixture-completeness-proof",
            attempt_ledger_path="/private/tmp/q03-fixture/attempts.jsonl",
            response_capture_directory="/private/tmp/q03-fixture/responses",
            max_discovery_attempts=4,
            max_control_attempts=4,
            max_treatment_attempts=2,
            max_total_attempts=10,
            max_retries_per_query=0,
            max_response_rows=100,
            max_response_bytes=1_000_000,
            request_timeout_seconds=30,
            total_timeout_seconds=300,
            max_spend_usd=0,
            max_cost_per_attempt_usd=0,
            zero_cost_quota_evidence="fixture-zero-cost-quota-proof",
            selection_review_sha256=decision.decision_sha256,
            capture_manifest_sha256=manifest["manifest_sha256"],
            transport_policy_sha256=manifest["policy_sha256"],
            live_dispatch_enabled=True,
            authorization_reference="fixture-owner-approval",
        )
        blockers = live_pilot_blockers(
            question_id=Q03,
            outcome=outcome,
            discovery_artifact=artifact,
            config=config,
            trusted_outcome_verifier=lambda _outcome, _artifact: True,
            transport_capture_manifest=manifest,
            trusted_manifest_verifier=lambda _manifest, _digest: True,
            trusted_authorization_verifier=lambda _payload, _config: True,
        )
        self.assertEqual(blockers, ())
        untrusted_blockers = live_pilot_blockers(
            question_id=Q03,
            outcome=outcome,
            discovery_artifact=artifact,
            config=config,
            trusted_outcome_verifier=lambda _outcome, _artifact: True,
            transport_capture_manifest=manifest,
            trusted_manifest_verifier=None,
            trusted_authorization_verifier=lambda _payload, _config: True,
        )
        self.assertIn("TRANSPORT_CAPTURE_PROVENANCE_UNVERIFIED", untrusted_blockers)
        untrusted_authorization = live_pilot_blockers(
            question_id=Q03,
            outcome=outcome,
            discovery_artifact=artifact,
            config=config,
            trusted_outcome_verifier=lambda _outcome, _artifact: True,
            transport_capture_manifest=manifest,
            trusted_manifest_verifier=lambda _manifest, _digest: True,
            trusted_authorization_verifier=None,
        )
        self.assertIn("OWNER_AUTHORIZATION_VERIFIER_MISSING", untrusted_authorization)


if __name__ == "__main__":
    unittest.main()
