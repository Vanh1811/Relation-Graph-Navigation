"""Offline regression tests for typed numeric/date relational filters."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest

from diagnostics.trace_contract import TraceRecorder
from relational.bindings import BindingValue, CompletenessState, ValueKind
from relational.comparisons import ComparisonOperator, ComparisonValueError, compare_values
from relational.executor import RelationalExecutor
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import And, Compare, PlanValidationError, RelationAtom, RelationalPlan, Variable
from relational.trace_adapter import append_execution_events


XSD = "http://www.w3.org/2001/XMLSchema#"


def uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


def literal(value: str, datatype: str) -> BindingValue:
    return BindingValue.literal(value, datatype=XSD + datatype)


def comparison_plan() -> RelationalPlan:
    answer = Variable("answer", ValueKind.URI)
    amount = Variable("amount", ValueKind.LITERAL)
    source = And(
        RelationAtom(uri("m.root"), "rel.candidate", answer),
        RelationAtom(answer, "rel.amount", amount),
    )
    return RelationalPlan(
        Compare(source, amount, ComparisonOperator.LT, literal("10", "integer")),
        answer,
    )


def fixture_triples() -> tuple[Triple, ...]:
    return (
        Triple(uri("m.root"), "rel.candidate", uri("m.a")),
        Triple(uri("m.root"), "rel.candidate", uri("m.b")),
        Triple(uri("m.root"), "rel.candidate", uri("m.c")),
        Triple(uri("m.a"), "rel.amount", literal("5", "integer")),
        Triple(uri("m.a"), "rel.amount", literal("8.5", "decimal")),
        Triple(uri("m.b"), "rel.amount", literal("10", "integer")),
        Triple(uri("m.c"), "rel.amount", literal("12", "integer")),
    )


class TypedComparisonTests(unittest.TestCase):
    def test_numeric_and_calendar_types_compare_without_cross_family_coercion(self):
        self.assertTrue(compare_values(literal("9", "integer"), literal("9.1", "decimal"), ComparisonOperator.LT))
        self.assertTrue(compare_values(literal("1966-06-01", "date"), literal("1966-07-01", "date"), ComparisonOperator.LT))
        self.assertTrue(compare_values(literal("1975", "gYear"), literal("1982", "gYear"), ComparisonOperator.LT))
        with self.assertRaises(ComparisonValueError):
            compare_values(literal("1982", "gYear"), literal("1982-01-01", "date"), ComparisonOperator.EQ)
        with self.assertRaises(ComparisonValueError):
            compare_values(BindingValue.literal("not-a-date", datatype=XSD + "date"), literal("1982-01-01", "date"), ComparisonOperator.EQ)
        with self.assertRaises(ComparisonValueError):
            compare_values(BindingValue.literal("1966-01-01Z", datatype=XSD + "date"), literal("1967-01-01", "date"), ComparisonOperator.LT)
        with self.assertRaisesRegex(ComparisonValueError, "lexical length limit"):
            compare_values(literal("9" * 257, "integer"), literal("10", "integer"), ComparisonOperator.LT)

    def test_v2_plan_round_trip_and_legacy_v1_schema_stays_unchanged(self):
        plan = comparison_plan()
        encoded = plan.to_dict()
        self.assertEqual(encoded["schema"], "relational-plan.v2")
        self.assertEqual(RelationalPlan.from_json(plan.canonical_json), plan)

        comparison_as_v1 = dict(encoded)
        comparison_as_v1["schema"] = "relational-plan.v1"
        with self.assertRaisesRegex(PlanValidationError, "comparison nodes require relational-plan.v2"):
            RelationalPlan.from_dict(comparison_as_v1)

        legacy = RelationalPlan(
            RelationAtom(Variable("root", ValueKind.URI), "rel.edge", Variable("answer", ValueKind.URI)),
            Variable("answer", ValueKind.URI),
        )
        self.assertEqual(legacy.to_dict()["schema"], "relational-plan.v1")
        self.assertEqual(RelationalPlan.from_dict(legacy.to_dict()), legacy)

    def test_untyped_comparison_variables_are_rejected(self):
        with self.assertRaisesRegex(PlanValidationError, "comparison variable must have literal value kind"):
            Compare(
                RelationAtom(uri("m.root"), "rel.amount", Variable("amount")),
                Variable("amount"),
                ComparisonOperator.GT,
                literal("5", "integer"),
            )

    def test_filter_preserves_typed_answers_and_row_provenance_in_both_execution_arms(self):
        plan = comparison_plan()
        outputs = []
        for index, pushdown in enumerate((False, True)):
            result = RelationalExecutor(
                InMemoryGraphAdapter(fixture_triples()),
                execution_id=f"comparison-arm-{index}",
                conjunction_pushdown=pushdown,
            ).execute(plan)
            outputs.append(result)
            self.assertEqual(result.state, CompletenessState.COMPLETE)
            self.assertEqual(result.emitted_ids, ("m.a",))
            self.assertEqual(len(result.emitted_answers), 1)
            self.assertEqual(len(result.emitted_answers[0].row_ids), 3)
            matched_source_row_ids = tuple(dict.fromkeys(
                row_id for row in result.rows for row_id in row.source_row_ids
            ))
            self.assertEqual(result.emitted_answers[0].row_ids, matched_source_row_ids)
            filter_event = next(event for event in result.events if event["event_type"] == "comparison_filter")
            self.assertEqual(filter_event["matched_row_ids"], [row.row_id for row in result.rows])
            self.assertEqual(filter_event["matched_row_count"], 2)
            self.assertEqual(filter_event["rejected_row_count"], 2)
            self.assertTrue(set(filter_event["matched_row_ids"]).issubset(filter_event["input_row_ids"]))

            trace = TraceRecorder(
                dataset="synthetic-comparison",
                question_id=f"mock-{index}",
                cohort_hash="synthetic-comparison-fixture-v1",
                method="relational_executor",
                run_id=f"comparison-trace-{index}",
                config_hash=plan.sha256,
                clock=lambda: datetime(2026, 12, 6, tzinfo=timezone.utc),
            )
            append_execution_events(result, trace)
            trace.record_accounting(
                llm_requests=0,
                sparql_attempts=0,
                retries=0,
                input_tokens=0,
                output_tokens=0,
                latency_ms=0.0,
                cost_usd=0.0,
                cost_source="synthetic_no_external_requests",
            )
            trace.finish(terminal_status="completed")
            self.assertEqual(trace.validate(), [])
            traced_filter = next(event for event in trace.events if event["event_type"] == "comparison_filter")
            self.assertEqual(traced_filter["matched_row_ids"], filter_event["matched_row_ids"])

        self.assertEqual(outputs[0].emitted_ids, outputs[1].emitted_ids)
        self.assertEqual(
            [item.value.to_dict() for item in outputs[0].emitted_answers],
            [item.value.to_dict() for item in outputs[1].emitted_answers],
        )

    def test_incomplete_input_remains_incomplete_and_suppresses_answers(self):
        plan = comparison_plan()
        result = RelationalExecutor(
            InMemoryGraphAdapter(fixture_triples(), row_limit=1),
            execution_id="comparison-truncated",
        ).execute(plan)

        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(result.emitted_answers, ())
        event = next(event for event in result.events if event["event_type"] == "comparison_filter")
        self.assertEqual(event["completeness"]["state"], "truncated")
        self.assertEqual(result.events[-1]["emitted_ids"], [])

    def test_invalid_observed_literal_fails_closed(self):
        answer = Variable("answer", ValueKind.URI)
        amount = Variable("amount", ValueKind.LITERAL)
        plan = RelationalPlan(
            Compare(
                And(
                    RelationAtom(uri("m.root"), "rel.candidate", answer),
                    RelationAtom(answer, "rel.amount", amount),
                ),
                amount,
                ComparisonOperator.GT,
                literal("5", "integer"),
            ),
            answer,
        )
        bad_triples = (
            Triple(uri("m.root"), "rel.candidate", uri("m.a")),
            Triple(uri("m.a"), "rel.amount", BindingValue.literal("unknown", datatype=XSD + "string")),
        )
        result = RelationalExecutor(InMemoryGraphAdapter(bad_triples)).execute(plan)
        self.assertEqual(result.state, CompletenessState.FAILED)
        self.assertEqual(result.emitted_answers, ())
        event = next(event for event in result.events if event["event_type"] == "comparison_filter")
        self.assertEqual(event["failure_code"], "COMPARISON_VALUE_INVALID")
        self.assertEqual(event["matched_row_ids"], [])


if __name__ == "__main__":
    unittest.main()
