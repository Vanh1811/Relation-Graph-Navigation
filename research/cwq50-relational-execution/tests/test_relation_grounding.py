from __future__ import annotations

import base64
import hashlib
import json
import unittest

from evaluation import cwq50_harness as harness
from evaluation.plan_generation import GoldFreePlanInput, generate_grounded_plan
from evaluation.relation_grounding import (
    DiscoveryQueryEvidence,
    GroundingStatus,
    RelationDiscoveryArtifact,
    RelationGroundingError,
    SelectedRelationEvidence,
    create_relation_discovery_artifact,
    replay_candidates,
)
from relational.bindings import CompletenessState, ValueKind, BindingValue
from relational.executor import RelationalExecutor
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import Direction, RelationAtom, RelationalPlan, Variable


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_input(question_id="q-mock", question_text="Which mock entity?", topics=("m.mock_topic",)):
    return GoldFreePlanInput(
        question_id=question_id,
        question_text=question_text,
        topic_entity_ids=tuple(topics),
    )


def make_query(question_input, *, query_id, direction, candidates, completeness=CompletenessState.COMPLETE):
    raw = json.dumps({
        "results": {"bindings": [
            {"relation": {"type": "uri", "value": f"http://rdf.freebase.com/ns/{candidate}"}}
            for candidate in candidates
        ]}
    }, sort_keys=True).encode()
    captured = 1 if completeness == CompletenessState.COMPLETE else 1
    reported = captured if completeness == CompletenessState.COMPLETE else captured + 1
    return DiscoveryQueryEvidence.capture(
        query_id=query_id,
        topic_entity_id=question_input.topic_entity_ids[0],
        path_context_sha256=sha("empty-relation-chain"),
        direction=direction,
        query_text=f"SELECT ?relation WHERE {{ <{question_input.topic_entity_ids[0]}> ?relation ?value }} #{direction.value}",
        response_bytes=raw,
        status="ok" if completeness == CompletenessState.COMPLETE else "unknown",
        completeness=completeness,
        captured_row_count=captured,
        reported_row_count=reported,
        physical_attempts=1,
        candidate_relation_ids=candidates,
        kg_snapshot_id="mock-freebase-snapshot-v1",
        kg_snapshot_sha256=sha("mock-snapshot-content"),
    )


def make_artifact(question_input=None, *, origin="mock_fixture", incomplete=False, selected_id="mock.rel.path"):
    question_input = question_input or make_input()
    head = make_query(
        question_input,
        query_id="mock-query-head",
        direction=Direction.FORWARD,
        candidates=("mock.rel.path", "mock.rel.other"),
    )
    tail_state = CompletenessState.PARTIAL if incomplete else CompletenessState.COMPLETE
    tail = make_query(
        question_input,
        query_id="mock-query-tail",
        direction=Direction.REVERSE,
        candidates=("mock.rel.reverse",),
        completeness=tail_state,
    )
    selected = SelectedRelationEvidence(
        relation_id=selected_id,
        direction=Direction.FORWARD,
        discovery_query_id="mock-query-head",
        selection_rank=1,
    )
    return create_relation_discovery_artifact(
        question_input=question_input,
        kg_snapshot_id="mock-freebase-snapshot-v1",
        kg_snapshot_sha256=sha("mock-snapshot-content"),
        origin=origin,
        capture_run_id="mock-run-001",
        capture_code_sha256=sha("mock-capture-code-v1"),
        queries=(head, tail),
        selected=(selected,),
        selector_id="mock-selector-v1",
        selection_config_sha256=sha("mock-selector-config-v1"),
        selection_response_sha256=sha("mock-selection-response"),
    )


def plan_builder(question_input, _artifact):
    answer = Variable("answer", ValueKind.URI)
    return RelationalPlan(
        root=RelationAtom(
            left=BindingValue.uri(question_input.topic_entity_ids[0]),
            relation_id="mock.rel.path",
            right=answer,
            direction=Direction.FORWARD,
        ),
        answer=answer,
    )


class RelationGroundingTests(unittest.TestCase):
    def test_capture_artifact_replays_directional_candidates_and_round_trips(self):
        question_input = make_input()
        artifact = make_artifact(question_input)
        decoded = json.loads(json.dumps(artifact.to_dict(), sort_keys=True))
        replayed = RelationDiscoveryArtifact.from_dict(decoded)
        self.assertEqual(replayed.artifact_sha256, artifact.artifact_sha256)
        self.assertEqual(replay_candidates(replayed, "mock-query-head"), ("mock.rel.path", "mock.rel.other"))
        self.assertEqual(replay_candidates(replayed, "mock-query-tail"), ("mock.rel.reverse",))
        self.assertTrue(replayed.complete)
        self.assertEqual(replayed.kg_snapshot_id, "mock-freebase-snapshot-v1")

    def test_runtime_http_artifact_requires_and_round_trips_ssh_tunnel_binding_hash(self):
        fixture = make_artifact()
        common = {
            "question_input": make_input(),
            "kg_snapshot_id": "mock-freebase-snapshot-v1",
            "kg_snapshot_sha256": sha("mock-snapshot-content"),
            "origin": "captured_runtime",
            "capture_run_id": "tunnel-fixture-run",
            "capture_code_sha256": sha("mock-capture-code-v1"),
            "endpoint_url": "http://x1002c1s4b0n0:8890/sparql",
            "source_provenance_ref": "fixture:ssh-tunnel-capture",
            "queries": fixture.queries,
            "selected": fixture.selection.selected,
            "selector_id": "mock-selector-v1",
            "selection_config_sha256": sha("mock-selector-config-v1"),
            "selection_response_sha256": sha("mock-selection-response"),
            "transport_security_mode": "ssh_local_tunnel",
        }
        with self.assertRaisesRegex(RelationGroundingError, "tunnel evidence"):
            create_relation_discovery_artifact(**common)
        artifact = create_relation_discovery_artifact(
            **common,
            tunnel_binding_sha256=sha("fixture-tunnel-binding"),
        )
        restored = RelationDiscoveryArtifact.from_dict(artifact.to_dict())
        self.assertEqual(restored.transport_security_mode, "ssh_local_tunnel")
        self.assertEqual(restored.tunnel_binding_sha256, sha("fixture-tunnel-binding"))
        self.assertEqual(restored.artifact_sha256, artifact.artifact_sha256)

    def test_gold_free_builder_bridge_marks_fixture_plan_mock_grounded(self):
        question_input = make_input()
        record = {
            "schema": harness.PLAN_INPUT_SCHEMA,
            "question_id": question_input.question_id,
            "question_text": question_input.question_text,
            "topic_entity_ids": list(question_input.topic_entity_ids),
        }
        result = generate_grounded_plan(
            input_record=record,
            discovery_artifact=make_artifact(question_input).to_dict(),
            builder=plan_builder,
        )
        self.assertEqual(result.status, GroundingStatus.MOCK_GROUNDED)
        self.assertIsNotNone(result.plan)
        self.assertEqual(result.plan_sha256, result.plan.sha256)
        self.assertEqual(result.atom_evidence[0]["relation_id"], "mock.rel.path")
        self.assertEqual(result.atom_evidence[0]["direction"], Direction.FORWARD.value)
        self.assertEqual(result.to_dict()["grounding_status"], "MOCK_GROUNDED")

    def test_one_mock_grounded_plan_runs_unchanged_in_both_relational_arms(self):
        question_input = make_input()
        record = {
            "schema": harness.PLAN_INPUT_SCHEMA,
            "question_id": question_input.question_id,
            "question_text": question_input.question_text,
            "topic_entity_ids": list(question_input.topic_entity_ids),
        }
        grounded = generate_grounded_plan(
            input_record=record,
            discovery_artifact=make_artifact(question_input).to_dict(),
            builder=plan_builder,
        )
        self.assertEqual(grounded.status, GroundingStatus.MOCK_GROUNDED)
        graph = InMemoryGraphAdapter((
            Triple(BindingValue.uri("m.mock_topic"), "mock.rel.path", BindingValue.uri("m.mock_answer")),
        ))

        control = RelationalExecutor(graph, execution_id="grounded-control").execute(grounded.plan)
        treatment = RelationalExecutor(
            graph,
            execution_id="grounded-treatment",
            conjunction_pushdown=True,
        ).execute(grounded.plan)
        self.assertEqual(control.plan_sha256, treatment.plan_sha256)
        self.assertEqual(control.plan_sha256, grounded.plan_sha256)
        self.assertEqual(control.emitted_ids, ("m.mock_answer",))
        self.assertEqual(treatment.emitted_ids, control.emitted_ids)
        self.assertEqual(control.state, CompletenessState.COMPLETE)
        self.assertEqual(treatment.state, CompletenessState.COMPLETE)

    def test_missing_evidence_returns_ungrounded_without_calling_builder(self):
        called = []
        result = generate_grounded_plan(
            input_record={
                "schema": harness.PLAN_INPUT_SCHEMA,
                "question_id": "q-mock",
                "question_text": "Which mock entity?",
                "topic_entity_ids": ["m.mock_topic"],
            },
            discovery_artifact=None,
            builder=lambda *args: called.append(args),
        )
        self.assertEqual(result.status, GroundingStatus.UNGROUNDED)
        self.assertEqual(result.reason_code, "DISCOVERY_ARTIFACT_MISSING")
        self.assertIsNone(result.plan)
        self.assertEqual(called, [])

    def test_incomplete_directional_query_is_ungrounded_before_plan_build(self):
        called = []
        result = generate_grounded_plan(
            input_record={
                "schema": harness.PLAN_INPUT_SCHEMA,
                "question_id": "q-mock",
                "question_text": "Which mock entity?",
                "topic_entity_ids": ["m.mock_topic"],
            },
            discovery_artifact=make_artifact(incomplete=True).to_dict(),
            builder=lambda *args: called.append(args),
        )
        self.assertEqual(result.status, GroundingStatus.UNGROUNDED)
        self.assertEqual(result.reason_code, "DISCOVERY_INCOMPLETE")
        self.assertEqual(called, [])

    def test_selection_must_reference_a_candidate_in_the_correct_direction(self):
        result = generate_grounded_plan(
            input_record={
                "schema": harness.PLAN_INPUT_SCHEMA,
                "question_id": "q-mock",
                "question_text": "Which mock entity?",
                "topic_entity_ids": ["m.mock_topic"],
            },
            discovery_artifact=make_artifact(selected_id="mock.rel.never-discovered").to_dict(),
            builder=plan_builder,
        )
        self.assertEqual(result.status, GroundingStatus.UNGROUNDED)
        self.assertEqual(result.reason_code, "SELECTED_RELATION_UNVERIFIED")

    def test_plan_cannot_use_unselected_or_wrong_direction_predicate(self):
        question_input = make_input()

        def unselected_builder(inp, _artifact):
            answer = Variable("answer", ValueKind.URI)
            return RelationalPlan(
                root=RelationAtom(BindingValue.uri(inp.topic_entity_ids[0]), "mock.rel.other", answer),
                answer=answer,
            )

        def wrong_direction_builder(inp, _artifact):
            answer = Variable("answer", ValueKind.URI)
            return RelationalPlan(
                root=RelationAtom(
                    BindingValue.uri(inp.topic_entity_ids[0]),
                    "mock.rel.path",
                    answer,
                    Direction.REVERSE,
                ),
                answer=answer,
            )

        for builder in (unselected_builder, wrong_direction_builder):
            result = generate_grounded_plan(
                input_record={
                    "schema": harness.PLAN_INPUT_SCHEMA,
                    "question_id": question_input.question_id,
                    "question_text": question_input.question_text,
                    "topic_entity_ids": list(question_input.topic_entity_ids),
                },
                discovery_artifact=make_artifact(question_input).to_dict(),
                builder=builder,
            )
            self.assertEqual(result.status, GroundingStatus.UNGROUNDED)
            self.assertEqual(result.reason_code, "PLAN_USES_UNSELECTED_RELATION")

    def test_artifact_is_bound_to_exact_gold_free_question_and_topics(self):
        other_input = make_input(question_text="A changed question")
        result = generate_grounded_plan(
            input_record={
                "schema": harness.PLAN_INPUT_SCHEMA,
                "question_id": other_input.question_id,
                "question_text": other_input.question_text,
                "topic_entity_ids": list(other_input.topic_entity_ids),
            },
            discovery_artifact=make_artifact(make_input()).to_dict(),
            builder=plan_builder,
        )
        self.assertEqual(result.status, GroundingStatus.UNGROUNDED)
        self.assertEqual(result.reason_code, "DISCOVERY_INPUT_MISMATCH")

    def test_tampered_candidate_list_fails_artifact_hash_validation(self):
        record = make_artifact().to_dict()
        record["queries"][0]["candidate_relation_ids"].append("mock.rel.injected")
        with self.assertRaisesRegex(RelationGroundingError, "exactly match relation/predicate fields"):
            RelationDiscoveryArtifact.from_dict(record)

    def test_candidate_names_in_unrelated_response_fields_do_not_count_as_predicates(self):
        question_input = make_input()
        response = json.dumps({"label": "mock.rel.path"}, sort_keys=True).encode()
        with self.assertRaisesRegex(RelationGroundingError, "exactly match relation/predicate fields"):
            DiscoveryQueryEvidence.capture(
                query_id="bad-candidate-field",
                topic_entity_id=question_input.topic_entity_ids[0],
                path_context_sha256=sha("empty-relation-chain"),
                direction=Direction.FORWARD,
                query_text="SELECT ?relation WHERE { ?s ?relation ?o }",
                response_bytes=response,
                status="ok",
                completeness=CompletenessState.COMPLETE,
                captured_row_count=0,
                reported_row_count=0,
                physical_attempts=1,
                candidate_relation_ids=("mock.rel.path",),
                kg_snapshot_id="mock-freebase-snapshot-v1",
                kg_snapshot_sha256=sha("mock-snapshot-content"),
            )

    def test_query_and_response_bytes_are_embedded_and_hash_checked(self):
        record = make_artifact().to_dict()

        changed_query = json.loads(json.dumps(record))
        changed_query["queries"][0]["query_text"] += " # modified"
        with self.assertRaisesRegex(RelationGroundingError, "query text does not match"):
            RelationDiscoveryArtifact.from_dict(changed_query)

        changed_response = json.loads(json.dumps(record))
        captured = base64.b64decode(changed_response["queries"][0]["response_body_base64"])
        changed_response["queries"][0]["response_body_base64"] = base64.b64encode(captured + b"x").decode("ascii")
        with self.assertRaisesRegex(RelationGroundingError, "response body does not match"):
            RelationDiscoveryArtifact.from_dict(changed_response)

        changed_envelope = json.loads(json.dumps(record))
        changed_envelope["capture_run_id"] = "different-run"
        with self.assertRaisesRegex(RelationGroundingError, "artifact hash mismatch"):
            RelationDiscoveryArtifact.from_dict(changed_envelope)

    def test_builder_exception_is_distinct_from_missing_grounding(self):
        result = generate_grounded_plan(
            input_record={
                "schema": harness.PLAN_INPUT_SCHEMA,
                "question_id": "q-mock",
                "question_text": "Which mock entity?",
                "topic_entity_ids": ["m.mock_topic"],
            },
            discovery_artifact=make_artifact().to_dict(),
            builder=lambda *_: (_ for _ in ()).throw(RuntimeError("fixture")),
        )
        self.assertEqual(result.status, GroundingStatus.BUILD_FAILED)
        self.assertEqual(result.reason_code, "PLAN_BUILDER_RUNTIMEERROR")
        self.assertIsNone(result.plan)

    def test_missing_query_id_cannot_be_replayed(self):
        with self.assertRaisesRegex(RelationGroundingError, "not present"):
            replay_candidates(make_artifact(), "absent")


if __name__ == "__main__":
    unittest.main()
