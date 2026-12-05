"""Offline checks for typed binding propagation into atom queries."""

from __future__ import annotations

import unittest

from relational.bindings import BindingValue, CompletenessState, QueryResponse, ValueKind
from relational.executor import RelationalExecutor
from relational.plan import And, RelationAtom, RelationalPlan, Variable


def uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


class BoundAwareAdapter:
    max_values_rows = 256

    def __init__(self, *, truncate_bound_response: bool = False, max_values_rows: int = 256):
        self.max_values_rows = max_values_rows
        self.truncate_bound_response = truncate_bound_response
        self.calls: list[tuple[str, str]] = []
        self.bound_inputs: list[tuple[dict[str, BindingValue], ...]] = []
        self.responses = {
            "rel.candidate": (
                {"answer": uri("m.a"), "segment": uri("m.seg-1")},
                {"answer": uri("m.a"), "segment": uri("m.seg-2")},
                {"answer": uri("m.b"), "segment": uri("m.seg-3")},
            ),
            "rel.approved": (
                {"answer": uri("m.a")},
                {"answer": uri("m.decoy")},
            ),
        }

    def query(self, atom: RelationAtom, *, query_id: str) -> QueryResponse:
        self.calls.append((atom.relation_id, "unbound"))
        rows = self.responses[atom.relation_id]
        return QueryResponse(rows=rows, reported_row_count=len(rows))

    def query_bound(
        self,
        atom: RelationAtom,
        *,
        binding_rows,
        binding_variables,
        query_id: str,
    ) -> QueryResponse:
        values = tuple(dict(row) for row in binding_rows)
        self.calls.append((atom.relation_id, "bound"))
        self.bound_inputs.append(values)
        allowed = {
            tuple((name, value.identity_key) for name, value in sorted(row.items()))
            for row in values
        }
        rows = tuple(
            row for row in self.responses[atom.relation_id]
            if tuple((name, row[name].identity_key) for name in binding_variables)
            in allowed
        )
        if self.truncate_bound_response:
            return QueryResponse(
                rows=rows[:1],
                state=CompletenessState.TRUNCATED,
                reported_row_count=len(rows),
                row_limit=1,
            )
        return QueryResponse(rows=rows, reported_row_count=len(rows))


def candidate_filter_plan() -> RelationalPlan:
    answer = Variable("answer", ValueKind.URI)
    segment = Variable("segment", ValueKind.URI)
    return RelationalPlan(
        And(
            RelationAtom(answer, "rel.candidate", segment),
            RelationAtom(answer, "rel.approved", uri("m.yes")),
        ),
        answer,
    )


class BindingPushdownTests(unittest.TestCase):
    def test_executor_pushes_unique_typed_bindings_and_preserves_join_lineage(self):
        pushed_adapter = BoundAwareAdapter()
        pushed = RelationalExecutor(
            pushed_adapter,
            execution_id="pushdown-parity",
        ).execute(candidate_filter_plan())
        reference_adapter = BoundAwareAdapter()
        reference = RelationalExecutor(
            reference_adapter,
            execution_id="pushdown-parity",
            binding_pushdown=False,
        ).execute(candidate_filter_plan())

        self.assertEqual(pushed.state, CompletenessState.COMPLETE)
        self.assertEqual(pushed.emitted_ids, ("m.a",))
        self.assertEqual(pushed.emitted_ids, reference.emitted_ids)
        self.assertEqual(len(pushed.rows), 2)
        self.assertEqual(len(pushed.rows[0].source_query_ids), 2)
        self.assertEqual(pushed.rows[0].source_query_ids, reference.rows[0].source_query_ids)
        self.assertEqual(pushed_adapter.calls, [("rel.candidate", "unbound"), ("rel.approved", "bound")])
        self.assertEqual(reference_adapter.calls, [("rel.candidate", "unbound"), ("rel.approved", "unbound")])
        self.assertEqual(
            pushed_adapter.bound_inputs,
            [({"answer": uri("m.a")}, {"answer": uri("m.b")})],
        )
        query_events = [event for event in pushed.events if event["event_type"] == "query_completed"]
        evidence = query_events[1]["binding_pushdown"]
        self.assertEqual(evidence["strategy"], "typed_values")
        self.assertTrue(evidence["applied"])
        self.assertEqual(evidence["input_row_count"], 3)
        self.assertEqual(evidence["unique_binding_count"], 2)

    def test_bound_truncation_suppresses_answer_emission(self):
        adapter = BoundAwareAdapter(truncate_bound_response=True)
        result = RelationalExecutor(adapter, execution_id="bound-truncated").execute(candidate_filter_plan())

        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(result.observed_answers[0].value, uri("m.a"))
        self.assertEqual(result.emitted_answers, ())
        terminal_query = [event for event in result.events if event["event_type"] == "query_completed"][1]
        self.assertTrue(terminal_query["binding_pushdown"]["applied"])
        self.assertEqual(terminal_query["completeness"]["state"], "truncated")

    def test_values_limit_falls_back_to_complete_unbound_query(self):
        adapter = BoundAwareAdapter(max_values_rows=1)
        result = RelationalExecutor(adapter, execution_id="bound-limit").execute(candidate_filter_plan())

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.emitted_ids, ("m.a",))
        self.assertEqual(adapter.calls[-1], ("rel.approved", "unbound"))
        terminal_query = [event for event in result.events if event["event_type"] == "query_completed"][1]
        self.assertFalse(terminal_query["binding_pushdown"]["applied"])
        self.assertEqual(terminal_query["binding_pushdown"]["reason"], "values_row_limit_exceeded")

    def test_incomplete_left_relation_skips_remaining_conjunction_queries(self):
        adapter = BoundAwareAdapter()
        original_query = adapter.query

        def incomplete_first(atom, *, query_id):
            response = original_query(atom, query_id=query_id)
            return QueryResponse(
                rows=response.rows[:1],
                state=CompletenessState.TRUNCATED,
                reported_row_count=len(response.rows),
                row_limit=1,
            )

        adapter.query = incomplete_first
        result = RelationalExecutor(adapter, execution_id="incomplete-left").execute(candidate_filter_plan())

        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(result.emitted_answers, ())
        self.assertEqual(adapter.calls, [("rel.candidate", "unbound")])
        query_events = [event for event in result.events if event["event_type"] == "query_completed"]
        self.assertEqual([event["relation_id"] for event in query_events], ["rel.candidate"])
        merge = next(event for event in result.events if event["event_type"] == "branch_merge")
        self.assertEqual(merge["completeness"]["state"], "truncated")
        self.assertIn("missing", merge["completeness"]["child_states"].values())
        self.assertEqual(
            list(merge["completeness"]["skipped_branch_reasons"].values()),
            ["incomplete_left_input"],
        )


if __name__ == "__main__":
    unittest.main()
