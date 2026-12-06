"""Offline contract tests for typed, provenance-preserving relational execution."""

from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from relational.bindings import BindingRow, BindingValue, CompletenessState, QueryResponse, ValueKind
from relational.executor import ExecutionContractError, RelationalExecutor
from relational.plan import And, Direction, Or, PlanValidationError, RelationAtom, RelationalPlan, Variable


def uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


class FakeAdapter:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def query(self, atom, *, query_id):
        self.calls.append((atom, query_id))
        response = self.responses[atom.relation_id]
        if isinstance(response, list):
            return response.pop(0)
        return response


def person_plan():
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


class RelationalPlanTests(unittest.TestCase):
    def test_plan_hash_is_deterministic_and_direction_is_part_of_identity(self):
        forward = RelationalPlan(
            RelationAtom(Variable("root", ValueKind.URI), "rel.edge", Variable("answer", ValueKind.URI)),
            Variable("answer", ValueKind.URI),
        )
        same = RelationalPlan(
            RelationAtom(Variable("root", ValueKind.URI), "rel.edge", Variable("answer", ValueKind.URI)),
            Variable("answer", ValueKind.URI),
        )
        reverse = RelationalPlan(
            RelationAtom(
                Variable("root", ValueKind.URI), "rel.edge", Variable("answer", ValueKind.URI), Direction.REVERSE,
            ),
            Variable("answer", ValueKind.URI),
        )
        self.assertEqual(forward.sha256, same.sha256)
        self.assertNotEqual(forward.sha256, reverse.sha256)

    def test_versioned_plan_json_round_trips_nested_typed_nodes_and_constants(self):
        answer = Variable("answer", ValueKind.URI)
        label = Variable("label", ValueKind.LITERAL)
        plan = RelationalPlan(
            And(
                And(
                    RelationAtom(answer, "rel.reverse", uri("m.root"), Direction.REVERSE),
                    RelationAtom(answer, "rel.language", BindingValue.literal("en", language="en")),
                ),
                Or((
                    RelationAtom(answer, "rel.label", label),
                    RelationAtom(answer, "rel.alias", label),
                )),
            ),
            answer,
        )

        from_dict = RelationalPlan.from_dict(plan.to_dict())
        from_json = RelationalPlan.from_json(plan.canonical_json)

        self.assertEqual(from_dict, plan)
        self.assertEqual(from_json, plan)
        self.assertEqual(from_json.canonical_json, plan.canonical_json)
        self.assertEqual(from_json.sha256, plan.sha256)

    def test_plan_parser_rejects_unknown_schema_fields_and_invalid_json(self):
        plan = person_plan()

        wrong_version = plan.to_dict()
        wrong_version["schema"] = "relational-plan.v3"
        with self.assertRaisesRegex(PlanValidationError, "unsupported plan schema"):
            RelationalPlan.from_dict(wrong_version)

        unknown_field = plan.to_dict()
        unknown_field["debug"] = True
        with self.assertRaisesRegex(PlanValidationError, "unknown keys"):
            RelationalPlan.from_dict(unknown_field)

        duplicate_json_key = '{"schema":"relational-plan.v1","schema":"relational-plan.v1","root":{},"answer":{}}'
        with self.assertRaisesRegex(PlanValidationError, "duplicate JSON key"):
            RelationalPlan.from_json(duplicate_json_key)

        with self.assertRaisesRegex(PlanValidationError, "non-finite JSON number"):
            RelationalPlan.from_json('{"schema":"relational-plan.v1","root":NaN,"answer":null}')

        malformed = plan.to_dict()
        malformed["root"]["left"]["direction"] = "sideways"
        with self.assertRaisesRegex(PlanValidationError, "unknown relation direction"):
            RelationalPlan.from_dict(malformed)

        union_answer = Variable("union_answer", ValueKind.URI)
        union_source = Variable("union_source", ValueKind.URI)
        union_plan = RelationalPlan(
            Or((
                RelationAtom(union_answer, "rel.union_a", union_source),
                RelationAtom(union_answer, "rel.union_b", union_source),
            )),
            union_answer,
        )
        malformed_union = union_plan.to_dict()
        malformed_union["root"]["arms"][1]["right"]["name"] = "other"
        with self.assertRaisesRegex(PlanValidationError, "OR arms must bind the same variables"):
            RelationalPlan.from_dict(malformed_union)

        non_variable_answer = plan.to_dict()
        non_variable_answer["answer"] = {
            "kind": "uri", "value": "m.answer", "datatype": None, "language": None,
        }
        with self.assertRaisesRegex(PlanValidationError, "answer must be a variable"):
            RelationalPlan.from_dict(non_variable_answer)

    def test_plan_rejects_unbound_answers_bad_directions_and_union_schema_mismatch(self):
        with self.assertRaises(PlanValidationError):
            RelationalPlan(
                RelationAtom(Variable("root"), "rel.edge", Variable("next")),
                Variable("answer"),
            )
        with self.assertRaises(ValueError):
            RelationAtom(Variable("root"), "rel.edge", Variable("answer"), "sideways")
        with self.assertRaises(PlanValidationError):
            RelationalPlan(
                Or((
                    RelationAtom(Variable("answer"), "rel.left", Variable("kind")),
                    RelationAtom(Variable("answer"), "rel.right", Variable("other")),
                )),
                Variable("answer"),
            )

    def test_plan_rejects_conflicting_types_for_the_same_variable(self):
        with self.assertRaises(PlanValidationError):
            RelationalPlan(
                And(
                    RelationAtom(Variable("answer", ValueKind.URI), "rel.left", Variable("x")),
                    RelationAtom(Variable("answer", ValueKind.LITERAL), "rel.right", Variable("y")),
                ),
                Variable("answer", ValueKind.URI),
            )

    def test_plan_rejects_non_string_names_and_relation_ids(self):
        with self.assertRaises(PlanValidationError):
            Variable(7)
        with self.assertRaises(PlanValidationError):
            RelationAtom(Variable("root"), 7, Variable("answer"))


class RelationalExecutorTests(unittest.TestCase):
    def test_runtime_seed_joins_constraints_and_preserves_path_lineage(self):
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            And(
                RelationAtom(answer, "rel.nationality", uri("m.us")),
                RelationAtom(answer, "rel.profession", uri("m.actor")),
            ),
            answer,
        )
        seed_rows = (
            BindingRow(
                "path-row-a",
                {"answer": uri("m.a"), "path_1": uri("m.root")},
                ("path-query",),
                ("path-row-a",),
                ("path-branch",),
            ),
            BindingRow(
                "path-row-b",
                {"answer": uri("m.b"), "path_1": uri("m.root")},
                ("path-query",),
                ("path-row-b",),
                ("path-branch",),
            ),
        )
        adapter = FakeAdapter({
            "rel.nationality": QueryResponse(rows=(
                {"answer": uri("m.a")}, {"answer": uri("m.b")},
            )),
            "rel.profession": QueryResponse(rows=(
                {"answer": uri("m.a")}, {"answer": uri("m.other")},
            )),
        })

        result = RelationalExecutor(adapter, execution_id="seeded-terminal").execute(
            plan,
            initial_rows=seed_rows,
            initial_variable="answer",
        )

        self.assertEqual(result.emitted_ids, ("m.a",))
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(result.rows[0].bindings["path_1"], uri("m.root"))
        self.assertEqual(set(result.rows[0].source_query_ids), {"path-query", *[query_id for _, query_id in adapter.calls]})
        seed_merge = [event for event in result.events if event["event_type"] == "branch_merge"][-1]
        self.assertEqual(seed_merge["join_keys"], ["answer"])
        self.assertIn("path-row-a", {
            row["row_id"]
            for rows in seed_merge["input_rows"].values()
            for row in rows
        })
        self.assertEqual(result.events[-1]["event_type"], "terminal_selection")

    def test_empty_or_incomplete_runtime_seed_skips_constraint_queries(self):
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            RelationAtom(answer, "rel.approved", uri("m.yes")),
            answer,
        )
        adapter = FakeAdapter({"rel.approved": QueryResponse(rows=({"answer": uri("m.a")},))})

        empty = RelationalExecutor(adapter, execution_id="empty-seed").execute(
            plan,
            initial_rows=(),
            initial_variable="answer",
        )
        incomplete = RelationalExecutor(adapter, execution_id="partial-seed").execute(
            plan,
            initial_rows=(BindingRow(
                "partial-path-row",
                {"answer": uri("m.a")},
                ("path-query",),
                ("partial-path-row",),
            ),),
            initial_variable="answer",
            initial_state=CompletenessState.PARTIAL,
        )

        self.assertEqual(empty.state, CompletenessState.COMPLETE)
        self.assertEqual(empty.emitted_ids, ())
        self.assertEqual(incomplete.state, CompletenessState.PARTIAL)
        self.assertEqual(incomplete.emitted_ids, ())
        self.assertEqual(adapter.calls, [])

    def test_runtime_seed_requires_declared_typed_join_binding(self):
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(RelationAtom(answer, "rel.approved", uri("m.yes")), answer)
        adapter = FakeAdapter({"rel.approved": QueryResponse()})
        wrong_kind = BindingRow(
            "bad-path-row",
            {"answer": BindingValue.literal("m.a")},
            ("path-query",),
            ("bad-path-row",),
        )

        with self.assertRaisesRegex(ExecutionContractError, "incompatible type"):
            RelationalExecutor(adapter).execute(
                plan,
                initial_rows=(wrong_kind,),
                initial_variable="answer",
            )
        self.assertEqual(adapter.calls, [])

    def test_and_natural_join_retains_rows_and_partitioned_mismatch_evidence(self):
        plan = person_plan()
        adapter = FakeAdapter({
            "rel.profession": QueryResponse(rows=(
                {"person": uri("m.p1"), "profession": uri("m.actor")},
                {"person": uri("m.p2"), "profession": uri("m.actor")},
            )),
            "rel.nationality": QueryResponse(rows=(
                {"person": uri("m.p1"), "country": uri("m.us")},
                {"person": uri("m.p3"), "country": uri("m.us")},
            )),
        })

        result = RelationalExecutor(adapter).execute(plan)

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.emitted_ids, ("m.p1",))
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(set(result.rows[0].bindings), {"person", "profession", "country"})
        self.assertEqual(len(result.rows[0].source_query_ids), 2)
        merge = next(event for event in result.events if event["event_type"] == "branch_merge")
        self.assertEqual(merge["operator"], "AND")
        self.assertEqual(merge["join_keys"], ["person"])
        self.assertEqual(sorted(merge["input_row_counts"].values()), [2, 2])
        self.assertEqual(merge["output_row_count"], 1)
        evidence = merge["elimination_evidence"]
        self.assertEqual(merge["eliminations"], [])
        self.assertEqual(evidence["mode"], "exact_shared_key_partitions")
        self.assertEqual(evidence["candidate_pair_count"], 4)
        self.assertEqual(evidence["bucket_pair_count"], 1)
        self.assertEqual(evidence["matched_pair_count"], 1)
        self.assertEqual(evidence["eliminated_pair_count"], 3)
        self.assertEqual(evidence["reason"], "JOIN_KEY_MISMATCH")
        self.assertEqual(len(evidence["unmatched_left_row_ids"]), 1)
        self.assertEqual(len(evidence["unmatched_right_row_ids"]), 1)
        self.assertEqual(len(evidence["partitions"]), 3)
        self.assertEqual(len(evidence["matched_pairs"]), 1)
        self.assertEqual(merge["completeness"]["state"], "complete")

    def test_hash_join_preserves_duplicate_pair_multiplicity_and_input_order(self):
        key = Variable("key", ValueKind.URI)
        left_value = Variable("left_value", ValueKind.URI)
        right_value = Variable("right_value", ValueKind.URI)
        plan = RelationalPlan(
            And(
                RelationAtom(key, "rel.left", left_value),
                RelationAtom(key, "rel.right", right_value),
            ),
            left_value,
        )
        adapter = FakeAdapter({
            "rel.left": QueryResponse(rows=(
                {"key": uri("m.k1"), "left_value": uri("m.l1")},
                {"key": uri("m.k2"), "left_value": uri("m.l2")},
                {"key": uri("m.k1"), "left_value": uri("m.l3")},
            )),
            "rel.right": QueryResponse(rows=(
                {"key": uri("m.k1"), "right_value": uri("m.r1")},
                {"key": uri("m.k1"), "right_value": uri("m.r2")},
                {"key": uri("m.k2"), "right_value": uri("m.r3")},
            )),
        })

        result = RelationalExecutor(adapter).execute(plan)
        merge = next(event for event in result.events if event["event_type"] == "branch_merge")
        left_rows, right_rows = merge["input_rows"].values()
        expected_pairs = [
            (left_rows[0]["row_id"], right_rows[0]["row_id"]),
            (left_rows[0]["row_id"], right_rows[1]["row_id"]),
            (left_rows[1]["row_id"], right_rows[2]["row_id"]),
            (left_rows[2]["row_id"], right_rows[0]["row_id"]),
            (left_rows[2]["row_id"], right_rows[1]["row_id"]),
        ]
        evidence_pairs = [
            (pair["left_row_id"], pair["right_row_id"])
            for pair in merge["elimination_evidence"]["matched_pairs"]
        ]
        self.assertEqual(evidence_pairs, expected_pairs)
        self.assertEqual(len(result.rows), 5)
        self.assertEqual(merge["output_row_count"], 5)
        self.assertEqual(merge["elimination_evidence"]["candidate_pair_count"], 9)
        self.assertEqual(merge["elimination_evidence"]["bucket_pair_count"], 5)

    def test_disjoint_hash_keys_keep_exact_counts_without_pairwise_trace_expansion(self):
        key = Variable("key", ValueKind.URI)
        left_value = Variable("left_value", ValueKind.URI)
        right_value = Variable("right_value", ValueKind.URI)
        plan = RelationalPlan(
            And(
                RelationAtom(key, "rel.left", left_value),
                RelationAtom(key, "rel.right", right_value),
            ),
            left_value,
        )
        size = 256
        adapter = FakeAdapter({
            "rel.left": QueryResponse(rows=tuple(
                {"key": uri(f"m.left-key-{index}"), "left_value": uri(f"m.l-{index}")}
                for index in range(size)
            )),
            "rel.right": QueryResponse(rows=tuple(
                {"key": uri(f"m.right-key-{index}"), "right_value": uri(f"m.r-{index}")}
                for index in range(size)
            )),
        })

        result = RelationalExecutor(adapter).execute(plan)
        merge = next(event for event in result.events if event["event_type"] == "branch_merge")
        evidence = merge["elimination_evidence"]
        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.rows, ())
        self.assertEqual(evidence["candidate_pair_count"], size * size)
        self.assertEqual(evidence["bucket_pair_count"], 0)
        self.assertEqual(evidence["matched_pair_count"], 0)
        self.assertEqual(evidence["eliminated_pair_count"], size * size)
        self.assertEqual(evidence["key_probe_count"], size)
        self.assertEqual(evidence["pairwise_elimination_records"], False)
        self.assertEqual(len(evidence["partitions"]), size * 2)
        self.assertEqual(len(merge["eliminations"]), 0)
        self.assertEqual(
            sum(len(partition["left_row_ids"]) for partition in evidence["partitions"]),
            size,
        )
        self.assertEqual(
            sum(len(partition["right_row_ids"]) for partition in evidence["partitions"]),
            size,
        )

    def test_duplicate_answer_values_keep_distinct_source_rows(self):
        plan = person_plan()
        adapter = FakeAdapter({
            "rel.profession": QueryResponse(rows=(
                {"person": uri("m.p1"), "profession": uri("m.role1")},
                {"person": uri("m.p1"), "profession": uri("m.role2")},
            )),
            "rel.nationality": QueryResponse(rows=(
                {"person": uri("m.p1"), "country": uri("m.us")},
            )),
        })

        result = RelationalExecutor(adapter).execute(plan)

        self.assertEqual(len(result.rows), 2)
        self.assertEqual(result.emitted_ids, ("m.p1",))
        self.assertEqual(len(result.observed_answers), 1)
        self.assertEqual(len(result.observed_answers[0].row_ids), 3)
        self.assertEqual(len(result.observed_answers[0].query_ids), 2)

    def test_or_union_deduplicates_values_but_combines_lineage(self):
        answer = Variable("answer", ValueKind.URI)
        source = Variable("source", ValueKind.URI)
        plan = RelationalPlan(
            Or((
                RelationAtom(answer, "rel.primary", source),
                RelationAtom(answer, "rel.alias", source),
            )),
            answer,
        )
        adapter = FakeAdapter({
            "rel.primary": QueryResponse(rows=({"answer": uri("m.a"), "source": uri("m.s1")},)),
            "rel.alias": QueryResponse(rows=({"answer": uri("m.a"), "source": uri("m.s1")},)),
        })

        result = RelationalExecutor(adapter).execute(plan)

        self.assertEqual(result.emitted_ids, ("m.a",))
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(len(result.rows[0].source_row_ids), 2)
        self.assertEqual(len(result.rows[0].source_query_ids), 2)
        merge = next(event for event in result.events if event["event_type"] == "branch_merge")
        self.assertEqual(merge["operator"], "OR")
        self.assertEqual(merge["join_keys"], [])

    def test_direction_is_passed_explicitly_to_the_query_adapter(self):
        answer = Variable("answer", ValueKind.URI)
        root = Variable("root", ValueKind.URI)
        atom = RelationAtom(root, "rel.edge", answer, Direction.REVERSE)
        plan = RelationalPlan(atom, answer)
        adapter = FakeAdapter({
            "rel.edge": QueryResponse(rows=({"root": uri("m.root"), "answer": uri("m.answer")},)),
        })

        result = RelationalExecutor(adapter).execute(plan)

        self.assertEqual(adapter.calls[0][0].direction, Direction.REVERSE)
        query = next(event for event in result.events if event["event_type"] == "query_completed")
        self.assertEqual(query["direction"], "reverse")

    def test_complete_empty_and_missing_are_distinct_and_never_fabricate_answers(self):
        answer = Variable("answer", ValueKind.URI)
        atom = RelationAtom(Variable("root", ValueKind.URI), "rel.edge", answer)
        plan = RelationalPlan(atom, answer)

        empty = RelationalExecutor(FakeAdapter({"rel.edge": QueryResponse(rows=())})).execute(plan)
        missing = RelationalExecutor(FakeAdapter({"rel.edge": None})).execute(plan)

        self.assertEqual(empty.state, CompletenessState.COMPLETE)
        self.assertEqual(empty.emitted_ids, ())
        self.assertEqual(missing.state, CompletenessState.MISSING)
        self.assertEqual(missing.emitted_ids, ())
        self.assertEqual(empty.events[0]["returned_row_count"], 0)
        self.assertEqual(missing.events[0]["completeness"]["state"], "missing")

    def test_timeout_and_truncation_preserve_observed_rows_but_emit_nothing(self):
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            RelationAtom(Variable("root", ValueKind.URI), "rel.edge", answer),
            answer,
        )
        partial_row = {"root": uri("m.root"), "answer": uri("m.seen")}
        timeout = RelationalExecutor(FakeAdapter({
            "rel.edge": QueryResponse(rows=(partial_row,), state=CompletenessState.TIMEOUT, failure_code="TIMEOUT"),
        })).execute(plan)
        truncated = RelationalExecutor(FakeAdapter({
            "rel.edge": QueryResponse(
                rows=(partial_row,), state=CompletenessState.TRUNCATED,
                reported_row_count=3, row_limit=1,
            ),
        })).execute(plan)

        self.assertEqual(timeout.state, CompletenessState.TIMEOUT)
        self.assertEqual(timeout.observed_answers[0].value.value, "m.seen")
        self.assertEqual(timeout.emitted_ids, ())
        self.assertEqual(truncated.state, CompletenessState.TRUNCATED)
        self.assertEqual(truncated.emitted_ids, ())

    def test_a_response_at_its_cap_cannot_claim_complete_without_a_total_count(self):
        with self.assertRaisesRegex(ValueError, "needs a total count"):
            QueryResponse(
                rows=({"answer": uri("m.a")},),
                state=CompletenessState.COMPLETE,
                row_limit=1,
            )
        with self.assertRaisesRegex(ValueError, "complete response count"):
            QueryResponse(
                rows=({"answer": uri("m.a")},),
                state=CompletenessState.COMPLETE,
                reported_row_count=2,
                row_limit=1,
            )

    def test_literal_answer_keeps_datatype_and_is_not_serialized_as_entity_id(self):
        answer = Variable("answer", ValueKind.LITERAL)
        plan = RelationalPlan(
            RelationAtom(Variable("root", ValueKind.URI), "rel.count", answer),
            answer,
        )
        literal = BindingValue.literal("42", datatype="http://www.w3.org/2001/XMLSchema#integer")
        adapter = FakeAdapter({"rel.count": QueryResponse(rows=({"root": uri("m.root"), "answer": literal},))})

        result = RelationalExecutor(adapter).execute(plan)

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.emitted_ids, ())
        self.assertEqual(result.emitted_answers[0].value.kind, ValueKind.LITERAL)
        self.assertEqual(result.emitted_answers[0].value.datatype, literal.datatype)

    def test_uri_values_reject_literal_only_metadata(self):
        with self.assertRaisesRegex(ValueError, "cannot carry literal datatype"):
            BindingValue("m.entity", ValueKind.URI, datatype="http://example.test/type")
        with self.assertRaisesRegex(TypeError, "datatype must be a string"):
            BindingValue.literal("42", datatype=42)

    def test_lineage_identifiers_are_validated_and_frozen(self):
        with self.assertRaisesRegex(ValueError, "source_row_ids must contain"):
            BindingRow("row-1", {}, (), ("",))
        with self.assertRaisesRegex(TypeError, "not a string"):
            BindingRow("row-1", {}, (), "row-1")

    def test_query_response_cannot_capture_more_rows_than_its_limit(self):
        with self.assertRaisesRegex(ValueError, "cannot exceed row_limit"):
            QueryResponse(
                rows=({"answer": uri("m.a")}, {"answer": uri("m.b")}),
                state=CompletenessState.TRUNCATED,
                row_limit=1,
            )

    def test_rejects_missing_or_wrongly_typed_bindings(self):
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            RelationAtom(Variable("root", ValueKind.URI), "rel.edge", answer),
            answer,
        )
        with self.assertRaisesRegex(ExecutionContractError, "do not match atom variables"):
            RelationalExecutor(FakeAdapter({"rel.edge": QueryResponse(rows=({"answer": uri("m.a")},))})).execute(plan)
        with self.assertRaisesRegex(ExecutionContractError, "incompatible type"):
            RelationalExecutor(FakeAdapter({
                "rel.edge": QueryResponse(rows=({"root": uri("m.r"), "answer": BindingValue.literal("m.a")},)),
            })).execute(plan)

    def test_replay_is_deterministic_and_uses_no_network_transport(self):
        plan = person_plan()

        def run_once():
            adapter = FakeAdapter({
                "rel.profession": QueryResponse(rows=({"person": uri("m.p1"), "profession": uri("m.actor")},)),
                "rel.nationality": QueryResponse(rows=({"person": uri("m.p1"), "country": uri("m.us")},)),
            })
            return RelationalExecutor(adapter, execution_id="fixture-run").execute(plan)

        with patch.object(socket.socket, "connect", side_effect=AssertionError("network access attempted")) as connect:
            first = run_once()
            second = run_once()
        connect.assert_not_called()
        self.assertEqual(first.plan_sha256, second.plan_sha256)
        self.assertEqual([row.row_id for row in first.rows], [row.row_id for row in second.rows])
        self.assertEqual(first.emitted_ids, second.emitted_ids)

    def test_query_row_ids_survive_filtered_rows_and_distinguish_duplicate_occurrences(self):
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            RelationAtom(answer, "rel.values", uri("m.root")),
            answer,
        )

        def execute(values):
            adapter = FakeAdapter({
                "rel.values": QueryResponse(rows=tuple({"answer": uri(value)} for value in values)),
            })
            return RelationalExecutor(adapter, execution_id="stable-row-provenance").execute(plan)

        baseline = execute(("m.a", "m.a", "m.c"))
        with_unrelated_row = execute(("m.unrelated", "m.a", "m.a", "m.c"))

        def ids_for(result, value):
            return tuple(
                row.row_id for row in result.rows
                if row.bindings["answer"] == uri(value)
            )

        self.assertEqual(ids_for(baseline, "m.a"), ids_for(with_unrelated_row, "m.a"))
        self.assertEqual(len(set(ids_for(baseline, "m.a"))), 2)
        self.assertEqual(ids_for(baseline, "m.c"), ids_for(with_unrelated_row, "m.c"))


if __name__ == "__main__":
    unittest.main()
