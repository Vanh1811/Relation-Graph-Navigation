"""Offline integration tests for relational executor trace projection."""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import unittest

from diagnostics.trace_contract import TRACE_SCHEMA_VERSION, TraceContractError, TraceRecorder
from relational.bindings import BindingValue, CompletenessState, QueryResponse, ValueKind
from relational.executor import RelationalExecutor
from relational.plan import And, RelationAtom, RelationalPlan, Variable
from relational.trace_adapter import append_execution_events, trace_state


class FakeAdapter:
    def __init__(self, responses):
        self.responses = responses

    def query(self, atom, *, query_id):
        return self.responses[atom.relation_id]


def uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


def person_plan() -> RelationalPlan:
    person = Variable("person", ValueKind.URI)
    profession = Variable("profession", ValueKind.URI)
    country = Variable("country", ValueKind.URI)
    return RelationalPlan(
        root=And(
            RelationAtom(person, "rel.profession", profession),
            RelationAtom(person, "rel.nationality", country),
        ),
        answer=person,
    )


def make_trace(plan: RelationalPlan, run_id: str) -> TraceRecorder:
    return TraceRecorder(
        dataset="synthetic-fixture",
        question_id=f"fixture-{run_id}",
        cohort_hash="synthetic-fixtures-v1",
        method="relational_executor",
        run_id=run_id,
        config_hash=plan.sha256,
        clock=lambda: datetime(2026, 12, 5, tzinfo=timezone.utc),
    )


def close_trace(trace: TraceRecorder, *, sparql_attempts: int = 0) -> None:
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=sparql_attempts,
        retries=0,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0.0,
        cost_usd=0.0,
        cost_source="synthetic_no_external_requests",
    )
    trace.finish(terminal_status="completed")


class RelationalTraceAdapterTests(unittest.TestCase):
    def test_and_projection_preserves_rows_merges_identity_and_jsonl_envelope(self):
        plan = person_plan()
        result = RelationalExecutor(FakeAdapter({
            "rel.profession": QueryResponse(rows=(
                {"person": uri("m.p1"), "profession": uri("m.actor")},
                {"person": uri("m.p2"), "profession": uri("m.actor")},
            )),
            "rel.nationality": QueryResponse(rows=(
                {"person": uri("m.p1"), "country": uri("m.us")},
                {"person": uri("m.p3"), "country": uri("m.us")},
            )),
        }), execution_id="trace-fixture").execute(plan)
        trace = make_trace(plan, "trace-fixture")

        append_execution_events(result, trace)
        close_trace(trace)

        self.assertEqual(trace.validate(), [])
        events = trace.events
        self.assertTrue(all(event["trace_schema_version"] == TRACE_SCHEMA_VERSION for event in events))
        self.assertEqual([event["sequence_no"] for event in events], list(range(1, len(events) + 1)))
        query_events = [event for event in events if event["event_type"] == "query_completed"]
        source_queries = [event for event in result.events if event["event_type"] == "query_completed"]
        self.assertEqual(len(query_events), 2)
        for traced, source in zip(query_events, source_queries):
            self.assertEqual(traced["query_id"], source["query_id"])
            self.assertEqual(traced["returned_row_ids"], source["returned_row_ids"])
            self.assertEqual(
                [row["row_id"] for row in traced["returned_rows"]],
                source["returned_row_ids"],
            )
            self.assertEqual(traced["completeness"]["state"], "complete")
        merge = next(event for event in events if event["event_type"] == "branch_merge")
        self.assertEqual(merge["join_keys"], ["person"])
        self.assertEqual(merge["output_row_count"], 1)
        self.assertEqual(merge["eliminations"], [])
        self.assertEqual(merge["elimination_evidence"]["candidate_pair_count"], 4)
        self.assertEqual(merge["elimination_evidence"]["eliminated_pair_count"], 3)
        self.assertEqual(
            merge["elimination_evidence"]["schema"],
            "relational-join-evidence.v1",
        )
        terminal = next(event for event in events if event["event_type"] == "terminal_selection")
        self.assertEqual(terminal["emitted_ids"], ["m.p1"])

        stream = io.StringIO()
        trace.write_jsonl(stream)
        decoded = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(decoded, list(events))

    def test_trace_contract_rejects_inconsistent_aggregate_join_counts(self):
        plan = person_plan()
        result = RelationalExecutor(FakeAdapter({
            "rel.profession": QueryResponse(rows=(
                {"person": uri("m.p1"), "profession": uri("m.actor")},
                {"person": uri("m.p2"), "profession": uri("m.actor")},
            )),
            "rel.nationality": QueryResponse(rows=(
                {"person": uri("m.p1"), "country": uri("m.us")},
                {"person": uri("m.p3"), "country": uri("m.us")},
            )),
        })).execute(plan)
        merge = next(event for event in result.events if event["event_type"] == "branch_merge")
        evidence = dict(merge["elimination_evidence"])
        evidence["eliminated_pair_count"] += 1

        with self.assertRaisesRegex(TraceContractError, "candidate count"):
            make_trace(plan, "bad-join-evidence").record_branch_merge(
                merge_id=merge["merge_id"],
                operator="AND",
                inputs=merge["input_rows"],
                outputs=merge["output_rows"],
                join_keys=merge["join_keys"],
                eliminations=[],
                completeness={"state": "complete", "truncated": False},
                elimination_evidence=evidence,
            )

        missing_partition = dict(merge["elimination_evidence"])
        missing_partition["partitions"] = missing_partition["partitions"][:-1]
        with self.assertRaisesRegex(TraceContractError, "partitions do not cover"):
            make_trace(plan, "missing-join-partition").record_branch_merge(
                merge_id=merge["merge_id"],
                operator="AND",
                inputs=merge["input_rows"],
                outputs=merge["output_rows"],
                join_keys=merge["join_keys"],
                eliminations=[],
                completeness={"state": "complete", "truncated": False},
                elimination_evidence=missing_partition,
            )

    def test_cartesian_join_is_explicit_and_trace_validates_without_shared_keys(self):
        left = Variable("left", ValueKind.URI)
        left_value = Variable("left_value", ValueKind.URI)
        right = Variable("right", ValueKind.URI)
        right_value = Variable("right_value", ValueKind.URI)
        plan = RelationalPlan(
            And(
                RelationAtom(left, "rel.left", left_value),
                RelationAtom(right, "rel.right", right_value),
            ),
            left_value,
        )
        result = RelationalExecutor(FakeAdapter({
            "rel.left": QueryResponse(rows=(
                {"left": uri("m.l1"), "left_value": uri("m.lv1")},
                {"left": uri("m.l2"), "left_value": uri("m.lv2")},
            )),
            "rel.right": QueryResponse(rows=(
                {"right": uri("m.r1"), "right_value": uri("m.rv1")},
                {"right": uri("m.r2"), "right_value": uri("m.rv2")},
                {"right": uri("m.r3"), "right_value": uri("m.rv3")},
            )),
        })).execute(plan)
        trace = make_trace(plan, "cartesian-join")

        append_execution_events(result, trace)
        close_trace(trace)

        self.assertEqual(trace.validate(), [])
        merge = next(event for event in trace.events if event["event_type"] == "branch_merge")
        evidence = merge["elimination_evidence"]
        self.assertEqual(merge["join_keys"], [])
        self.assertEqual(evidence["mode"], "cartesian_product")
        self.assertEqual(evidence["candidate_pair_count"], 6)
        self.assertEqual(evidence["matched_pair_count"], 6)
        self.assertEqual(evidence["eliminated_pair_count"], 0)
        self.assertEqual(len(evidence["matched_pairs"]), 6)

    def test_incomplete_query_state_is_preserved_and_never_emits_answers(self):
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            RelationAtom(Variable("root", ValueKind.URI), "rel.edge", answer),
            answer,
        )
        cases = (
            (CompletenessState.TRUNCATED, 2, 1, "truncated", "completed"),
            (CompletenessState.PARTIAL, None, None, "partial", "completed"),
            (CompletenessState.TIMEOUT, None, None, "partial", "failed"),
            (CompletenessState.FAILED, None, None, "partial", "failed"),
            (CompletenessState.MISSING, None, None, "unknown", "unknown"),
            (CompletenessState.UNKNOWN, None, None, "unknown", "unknown"),
        )
        for index, (source_state, total, limit, expected_state, expected_outcome) in enumerate(cases):
            with self.subTest(source_state=source_state.value):
                response = QueryResponse(
                    rows=({"root": uri("m.root"), "answer": uri("m.observed")},)
                    if source_state not in {CompletenessState.MISSING, CompletenessState.UNKNOWN}
                    else (),
                    state=source_state,
                    reported_row_count=total,
                    row_limit=limit,
                    failure_code="TIMEOUT" if source_state == CompletenessState.TIMEOUT else None,
                )
                result = RelationalExecutor(FakeAdapter({"rel.edge": response}), execution_id=f"state-{index}").execute(plan)
                trace = make_trace(plan, f"state-{index}")

                append_execution_events(result, trace)
                close_trace(trace)

                query = next(event for event in trace.events if event["event_type"] == "query_completed")
                terminal = next(event for event in trace.events if event["event_type"] == "terminal_selection")
                self.assertEqual(query["completeness"]["source_state"], source_state.value)
                self.assertEqual(query["completeness"]["state"], expected_state)
                self.assertEqual(query["request_outcome"], expected_outcome)
                self.assertEqual(terminal["completeness"]["state"], expected_state)
                self.assertEqual(terminal["emitted_ids"], [])
                self.assertEqual(trace.validate(), [])

    def test_completeness_mapping_covers_executor_vocabulary(self):
        expected = {
            CompletenessState.COMPLETE: "complete",
            CompletenessState.TRUNCATED: "truncated",
            CompletenessState.PARTIAL: "partial",
            CompletenessState.TIMEOUT: "partial",
            CompletenessState.FAILED: "partial",
            CompletenessState.MISSING: "unknown",
            CompletenessState.UNKNOWN: "unknown",
        }
        self.assertEqual({state: trace_state(state) for state in expected}, expected)


if __name__ == "__main__":
    unittest.main()
