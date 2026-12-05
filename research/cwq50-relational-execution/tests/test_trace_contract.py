"""Synthetic trace-contract checks; no model, KG, or network calls."""

from __future__ import annotations

import io
import json
import unittest
from copy import deepcopy
from datetime import datetime, timezone

from diagnostics.trace_contract import TraceContractError, TraceRecorder, observed_call
from relational.plan import And, RelationAtom, RelationalPlan, Variable
from relational.planner import optimize_conjunction


COHORT_HASH = "a" * 64


def recorder(method: str = "tgar_v1_1_3", *, max_events: int = 100_000) -> TraceRecorder:
    return TraceRecorder(
        dataset="CWQ",
        question_id="synthetic-q-1",
        cohort_hash=COHORT_HASH,
        method=method,
        run_id="synthetic-run",
        config_hash="b" * 64,
        max_events=max_events,
        clock=lambda: datetime(2026, 12, 3, tzinfo=timezone.utc),
    )


def row(row_id: str, **bindings: object) -> dict[str, object]:
    return {"row_id": row_id, "bindings": bindings, "source_query_ids": ["q-synthetic"]}


class TinyGraph:
    """Small in-memory RDF-like graph used only by these offline fixtures."""

    def __init__(self, triples: list[tuple[str, str, str]]):
        self.triples = triples
        self.calls: list[tuple[str, str, str]] = []

    def match(self, relation_id: str, subject_variable: str, object_variable: str) -> list[dict[str, str]]:
        self.calls.append((relation_id, subject_variable, object_variable))
        return [
            {subject_variable: subject, object_variable: object_}
            for subject, relation, object_ in self.triples
            if relation == relation_id
        ]

    def traverse(self, anchor: str, relation_id: str, direction: str) -> list[dict[str, str]]:
        self.calls.append((relation_id, anchor, direction))
        if direction == "head_to_tail":
            return [{"?answer": object_} for subject, relation, object_ in self.triples if subject == anchor and relation == relation_id]
        return [{"?answer": subject} for subject, relation, object_ in self.triples if object_ == anchor and relation == relation_id]


def natural_join_fixture(
    left: list[dict[str, object]],
    right: list[dict[str, object]],
    shared_key: str,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Known-answer join oracle for fixture construction, not production code."""
    outputs = []
    eliminations = []
    for left_row in left:
        for right_row in right:
            left_bindings = left_row["bindings"]
            right_bindings = right_row["bindings"]
            left_value = left_bindings.get(shared_key)
            right_value = right_bindings.get(shared_key)
            if left_value == right_value:
                outputs.append({
                    "row_id": f"join:{left_row['row_id']}:{right_row['row_id']}",
                    "bindings": {**left_bindings, **right_bindings},
                    "source_row_ids": [left_row["row_id"], right_row["row_id"]],
                })
            else:
                eliminations.append({
                    "input_row_ids": [left_row["row_id"], right_row["row_id"]],
                    "reason": "JOIN_KEY_MISMATCH",
                    "join_key": shared_key,
                })
    return outputs, eliminations


class TraceContractTests(unittest.TestCase):
    @staticmethod
    def candidate_selection_payload() -> dict[str, object]:
        x, y, z, k, w = (Variable(name) for name in ("x", "y", "z", "k", "w"))
        alpha = RelationAtom(x, "rel.alpha", y)
        beta = RelationAtom(x, "rel.beta", z)
        gamma = RelationAtom(k, "rel.gamma", w)
        delta = RelationAtom(k, "rel.delta", Variable("delta_value"))
        plan = RelationalPlan(And(And(alpha, beta), And(gamma, delta)), x)
        decision = optimize_conjunction(
            plan,
            {"rel.alpha": 4, "rel.beta": 4, "rel.gamma": 4, "rel.delta": 4},
            distinct_counts_by_relation_variable={
                "rel.alpha": {"x": 2, "y": 2},
                "rel.beta": {"x": 2, "z": 2},
                "rel.gamma": {"k": 2, "w": 2},
                "rel.delta": {"k": 2, "delta_value": 2},
            },
        )
        return {
            "source_component": "relational_planner",
            "candidate_selection_by_step": [
                step.to_dict() for step in decision.candidate_selection_by_step
            ],
            "relation_order": list(decision.planned_relation_ids),
            "atom_order": list(decision.planned_atom_keys),
        }

    def test_planner_candidate_ranking_trace_is_bound_to_selected_atom_order(self):
        payload = self.candidate_selection_payload()
        self.assertEqual(
            [step["selection_rule"] for step in payload["candidate_selection_by_step"]],
            [
                "seed_most_connected_then_smallest_atom_row_estimate",
                "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate",
                "disconnected_most_connected_remaining_then_smallest_atom_row_estimate",
                "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate",
            ],
        )
        trace = recorder()
        trace.emit("plan_decision", **payload)
        trace.finish(terminal_status="complete")

        self.assertEqual(trace.validate(), [])

    def test_planner_candidate_trace_supports_duplicate_atom_occurrences(self):
        x, y = Variable("x"), Variable("y")
        repeated = RelationAtom(x, "rel.repeated", y)
        plan = RelationalPlan(And(repeated, repeated), x)
        decision = optimize_conjunction(
            plan,
            {"rel.repeated": 3},
            distinct_counts_by_relation_variable={"rel.repeated": {"x": 3, "y": 3}},
        )
        trace = recorder()
        trace.emit(
            "plan_decision",
            source_component="relational_planner",
            candidate_selection_by_step=[
                step.to_dict() for step in decision.candidate_selection_by_step
            ],
            relation_order=list(decision.planned_relation_ids),
            atom_order=list(decision.planned_atom_keys),
        )
        trace.finish(terminal_status="complete")

        self.assertEqual(decision.planned_atom_keys[0], decision.planned_atom_keys[1])
        self.assertEqual(trace.validate(), [])

    def test_planner_candidate_ranking_trace_rejects_missing_or_inconsistent_candidates(self):
        mutations = (
            lambda payload: payload["candidate_selection_by_step"][0]["candidates"].pop(),
            lambda payload: payload["candidate_selection_by_step"][2]["candidates"].pop(),
            lambda payload: payload["candidate_selection_by_step"][1]["candidates"][0]["selection_key"].__setitem__(1, 99),
            lambda payload: payload["candidate_selection_by_step"][1]["candidates"][0]["atom_variables"].clear(),
            lambda payload: payload["atom_order"].reverse(),
            lambda payload: payload["candidate_selection_by_step"][1].__setitem__("step_index", True),
        )
        for mutate in mutations:
            payload = deepcopy(self.candidate_selection_payload())
            mutate(payload)
            with self.subTest(payload=payload):
                trace = recorder()
                trace.emit("plan_decision", **payload)
                trace.finish(terminal_status="complete")
                self.assertIn("event_2_candidate_selection_evidence_invalid", trace.validate())

    @staticmethod
    def frequency_estimate() -> dict[str, object]:
        return {
            "atom_key": "a" * 64,
            "shared_variables": ["?person"],
            "mode": "typed_value_frequency",
            "estimated_rows": 10,
            "left_row_count": 4,
            "candidate_row_count": 4,
            "left_frequency_value_count": 2,
            "candidate_frequency_value_count": 2,
            "matching_frequency_value_count": 2,
            "left_frequency_sha256": "b" * 64,
            "candidate_frequency_sha256": "c" * 64,
        }

    def test_planner_frequency_trace_evidence_validates_without_raw_values(self):
        trace = recorder()
        trace.emit(
            "plan_decision",
            source_component="relational_planner",
            frequency_estimates_by_atom_step=[self.frequency_estimate()],
        )
        trace.finish(terminal_status="complete")

        self.assertEqual(trace.validate(), [])

    def test_planner_frequency_trace_rejects_malformed_or_unbounded_evidence(self):
        base = self.frequency_estimate()
        invalid_estimates = []
        raw_values = dict(base)
        raw_values["raw_frequency_values"] = {"m.synthetic_person": 4}
        invalid_estimates.append(raw_values)
        bad_digest = dict(base)
        bad_digest["left_frequency_sha256"] = "not-a-digest"
        invalid_estimates.append(bad_digest)
        over_cap = dict(base)
        over_cap["left_frequency_value_count"] = 65
        invalid_estimates.append(over_cap)
        impossible_overlap = dict(base)
        impossible_overlap["matching_frequency_value_count"] = 3
        invalid_estimates.append(impossible_overlap)
        stale_empty_histogram = dict(base)
        stale_empty_histogram["mode"] = "zero_input_rows"
        stale_empty_histogram["estimated_rows"] = 0
        stale_empty_histogram["left_row_count"] = 0
        invalid_estimates.append(stale_empty_histogram)

        for estimate in invalid_estimates:
            with self.subTest(estimate=estimate):
                trace = recorder()
                trace.emit(
                    "plan_decision",
                    source_component="relational_planner",
                    frequency_estimates_by_atom_step=[estimate],
                )
                trace.finish(terminal_status="complete")
                self.assertIn("event_2_plan_frequency_evidence_invalid", trace.validate())

    def test_one_to_many_query_records_rows_and_candidate_lineage(self):
        trace = recorder()
        graph = TinyGraph([
            ("m.root", "rel.has_child", "m.a"),
            ("m.root", "rel.has_child", "m.b"),
            ("m.root", "rel.has_child", "m.c"),
        ])
        rows = graph.traverse("m.root", "rel.has_child", "head_to_tail")
        event = trace.record_query(
            query_id="q-1",
            relation_ids=[{"relation_id": "rel.has_child", "direction": "head_to_tail"}],
            rows=rows,
            branch_id="branch-a",
            candidate_variable="?answer",
        )
        self.assertEqual(event["returned_row_count"], 3)
        self.assertEqual(event["completeness"]["state"], "complete")
        self.assertEqual([item["entity_id"] for item in event["candidate_provenance"]], ["m.a", "m.b", "m.c"])
        self.assertEqual(event["candidate_provenance"][0]["producing_query_ids"], ["q-1"])
        self.assertEqual(event["candidate_provenance"][0]["branch_id"], "branch-a")
        self.assertEqual(len(event["returned_row_ids"]), 3)

    def test_shared_variable_and_join_trace_keeps_rows_and_eliminations(self):
        trace = recorder()
        graph = TinyGraph([
            ("m.p1", "rel.profession", "m.actor"),
            ("m.p2", "rel.profession", "m.actor"),
            ("m.p1", "rel.nationality", "m.us"),
            ("m.p3", "rel.nationality", "m.us"),
        ])
        left_raw = graph.match("rel.profession", "?person", "?profession")
        right_raw = graph.match("rel.nationality", "?person", "?country")
        left_event = trace.record_query(
            query_id="q-profession",
            relation_ids=[{"relation_id": "rel.profession", "direction": "head_to_tail"}],
            rows=left_raw,
            branch_id="branch-a",
            candidate_variable="?person",
        )
        right_event = trace.record_query(
            query_id="q-nationality",
            relation_ids=[{"relation_id": "rel.nationality", "direction": "head_to_tail"}],
            rows=right_raw,
            branch_id="branch-b",
            candidate_variable="?person",
        )
        inputs = {
            "branch-a": left_event["returned_rows"],
            "branch-b": right_event["returned_rows"],
        }
        output, eliminated = natural_join_fixture(inputs["branch-a"], inputs["branch-b"], "?person")
        event = trace.record_branch_merge(
            merge_id="merge-and-1",
            operator="AND",
            inputs=inputs,
            outputs=output,
            join_keys=["?person"],
            eliminations=eliminated,
            completeness={"state": "complete", "truncated": False, "input_counts_known": True},
        )
        self.assertEqual(event["input_row_counts"], {"branch-a": 2, "branch-b": 2})
        self.assertEqual(event["output_row_count"], 1)
        self.assertEqual(event["join_keys"], ["?person"])
        self.assertEqual(len(event["eliminations"]), 3)
        self.assertEqual(event["output_rows"][0]["bindings"]["?person"], "m.p1")
        self.assertEqual(event["output_rows"][0]["bindings"]["?profession"], "m.actor")

    def test_and_and_or_operators_and_complete_input_output_sets_are_recorded(self):
        trace = recorder()
        common = {
            "inputs": {"left": [row("l1", **{"?answer": "m.a"})], "right": [row("r1", **{"?answer": "m.a"})]},
            "join_keys": ["?answer"],
            "eliminations": [],
            "completeness": {"state": "complete", "truncated": False},
        }
        and_event = trace.record_branch_merge(
            merge_id="and-1", operator="AND", outputs=[row("and-a", **{"?answer": "m.a"})], **common,
        )
        or_event = trace.record_branch_merge(
            merge_id="or-1",
            operator="OR",
            inputs={"left": [row("l1", **{"?answer": "m.a"})], "right": [row("r1", **{"?answer": "m.b"})]},
            outputs=[row("or-a", **{"?answer": "m.a"}), row("or-b", **{"?answer": "m.b"})],
            join_keys=[],
            eliminations=[],
            completeness={"state": "complete", "truncated": False},
        )
        self.assertEqual(and_event["operator"], "AND")
        self.assertEqual(or_event["operator"], "OR")
        self.assertEqual(len(or_event["output_rows"]), 2)

    def test_duplicate_entity_ids_retain_distinct_source_rows(self):
        trace = recorder()
        event = trace.record_query(
            query_id="q-duplicates",
            relation_ids=[],
            rows=[
                {"?answer": {"id": "m.duplicate", "label": "Same"}, "?source": "m.s1"},
                {"?answer": {"id": "m.duplicate", "label": "Same"}, "?source": "m.s2"},
            ],
            candidate_variable="?answer",
        )
        self.assertEqual(event["returned_row_count"], 2)
        self.assertEqual(len(event["candidate_provenance"]), 1)
        self.assertEqual(len(event["candidate_provenance"][0]["binding_row_ids"]), 2)

    def test_direction_reversal_is_explicit(self):
        trace = recorder()
        graph = TinyGraph([("m.target", "rel.same", "m.root")])
        forward_rows = graph.traverse("m.root", "rel.same", "head_to_tail")
        reverse_rows = graph.traverse("m.root", "rel.same", "tail_to_head")
        first = trace.record_query(
            query_id="q-forward",
            relation_ids=[{"relation_id": "rel.same", "direction": "head_to_tail"}],
            rows=forward_rows,
        )
        second = trace.record_query(
            query_id="q-reverse",
            relation_ids=[{"relation_id": "rel.same", "direction": "tail_to_head"}],
            rows=reverse_rows,
        )
        self.assertEqual(first["relation_ids"][0]["direction"], "head_to_tail")
        self.assertEqual(second["relation_ids"][0]["direction"], "tail_to_head")
        self.assertEqual(first["returned_rows"], [])
        self.assertEqual(second["returned_rows"][0]["bindings"]["?answer"], "m.target")

    def test_missing_type_metadata_is_preserved_as_missing(self):
        trace = recorder()
        event = trace.record_query(
            query_id="q-no-type",
            relation_ids=[],
            rows=[{"?answer": {"id": "m.unknown-type", "label": "No type"}}],
            candidate_variable="?answer",
        )
        self.assertIsNone(event["candidate_provenance"][0]["entity_type"])

    def test_truncation_retains_count_digest_and_explicit_state(self):
        trace = recorder()
        rows = [{"?answer": f"m.{index}"} for index in range(5)]
        event = trace.record_query(query_id="q-capped", relation_ids=[], rows=rows, row_limit=2)
        self.assertEqual(event["returned_row_count"], 5)
        self.assertEqual(event["captured_row_count"], 2)
        self.assertEqual(event["completeness"]["state"], "truncated")
        self.assertTrue(event["completeness"]["row_set_sha256"])

    def test_emitted_event_is_a_snapshot_detached_from_inputs_and_return_value(self):
        trace = recorder()
        source_rows = [{"?answer": "m.original"}]
        event = trace.record_query(query_id="q-snapshot", relation_ids=[], rows=source_rows)
        source_rows[0]["?answer"] = "m.changed-after-emit"
        event["returned_rows"][0]["bindings"]["?answer"] = "m.changed-in-return-value"
        stored = next(item for item in trace.events if item["event_type"] == "query_completed")
        self.assertEqual(stored["returned_rows"][0]["bindings"]["?answer"], "m.original")
        stored["query_id"] = "mutated-copy"
        self.assertEqual(
            next(item for item in trace.events if item["event_type"] == "query_completed")["query_id"],
            "q-snapshot",
        )
        with self.assertRaises(TypeError):
            trace.identity["question_id"] = "mutated-identity"

    def test_terminal_selection_emission_and_serialization_failure_are_separate(self):
        trace = recorder()
        event = trace.record_terminal(
            input_candidate_ids=["m.a", "m.b"],
            selected_ids=["m.a"],
            emitted_ids=[],
            transformations=[{"operation": "serialize_entity_id", "status": "failed"}],
            serialization_error="unsupported value",
        )
        self.assertEqual(event["input_candidate_ids"], ["m.a", "m.b"])
        self.assertEqual(event["selected_ids"], ["m.a"])
        self.assertEqual(event["emitted_ids"], [])
        self.assertEqual(event["serialization_error"], "unsupported value")

    def test_attempt_accounting_and_case_identity_are_pinned_on_every_event(self):
        trace = recorder()
        attempt = trace.record_request_attempt(
            service="llm",
            request_id="llm-1",
            attempt_no=1,
            outcome="completed",
            input_tokens=120,
            output_tokens=22,
            latency_ms=75.0,
            cost_usd=0.0001,
            cost_source="fixture price table",
        )
        totals = trace.record_accounting(
            llm_requests=1,
            sparql_attempts=2,
            retries=0,
            input_tokens=120,
            output_tokens=22,
            latency_ms=120.0,
            cost_usd=0.0001,
            cost_source="fixture price table",
        )
        trace.finish(terminal_status="complete")
        self.assertEqual(attempt["service"], "llm")
        self.assertEqual(totals["sparql_attempts"], 2)
        self.assertTrue(all(event["cohort_hash"] == COHORT_HASH for event in trace.events))
        self.assertEqual(trace.validate(), [])
        stream = io.StringIO()
        trace.write_jsonl(stream)
        self.assertEqual(len(stream.getvalue().splitlines()), len(trace.events))
        json.loads(stream.getvalue().splitlines()[0])

    def test_trace_rejects_gold_fields_and_inconsistent_completeness(self):
        trace = recorder()
        with self.assertRaises(TraceContractError):
            trace.record_query(query_id="q-gold", relation_ids=[], rows=[{"gold_answer": "m.secret"}])
        with self.assertRaises(TraceContractError):
            trace.record_query(
                query_id="q-malformed-edge",
                relation_ids=[{"relation_id": "rel", "unexpected": "field"}],
                rows=[],
            )
        with self.assertRaises(TraceContractError):
            trace.record_branch_merge(
                merge_id="bad-merge",
                operator="AND",
                inputs={"a": []},
                outputs=[],
                join_keys=[],
                eliminations=[],
                completeness={"state": "complete", "truncated": True},
            )

    def test_observation_does_not_change_fake_executor_output_or_call_count(self):
        class FakeGraph:
            def __init__(self):
                self.calls = []

            def query(self, direction):
                self.calls.append(direction)
                return [{"?answer": "m.answer"}]

        plain_graph = FakeGraph()
        traced_graph = FakeGraph()
        plain = observed_call(plain_graph.query, "head_to_tail")
        trace = recorder()

        def observe(rows, error):
            if error is None:
                trace.record_query(
                    query_id="q-observed",
                    relation_ids=[{"relation_id": "rel", "direction": "head_to_tail"}],
                    rows=rows,
                    candidate_variable="?answer",
                )

        observed = observed_call(traced_graph.query, "head_to_tail", observer=observe)
        self.assertEqual(plain, observed)
        self.assertEqual(plain_graph.calls, traced_graph.calls)
        self.assertIsNot(plain, observed)

        observer_bomb = lambda result, error: (_ for _ in ()).throw(RuntimeError("trace sink failure"))
        self.assertEqual(observed_call(lambda: "answer", observer=observer_bomb), "answer")

    def test_event_cap_reserves_case_end_and_marks_drops(self):
        trace = recorder(max_events=2)
        with self.assertRaises(TraceContractError):
            trace.emit("extra")
        trace.finish(terminal_status="partial")
        self.assertEqual(trace.events[-1]["event_type"], "case_end")
        self.assertEqual(trace.events[-1]["dropped_event_count"], 1)
        self.assertIn("trace_events_dropped", trace.validate())


if __name__ == "__main__":
    unittest.main()
