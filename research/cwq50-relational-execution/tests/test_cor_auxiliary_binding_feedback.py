"""End-to-end CoR checks for estimates conditioned on shared auxiliary bindings."""

from __future__ import annotations

import copy
import unittest

from diagnostics.offline_cor_auxiliary_binding_feedback import run_auxiliary_binding_feedback
from diagnostics.trace_contract import TraceContractError, _validate_adaptive_replans
from integrations.cor_relational import _bound_statistics_for_candidates
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import AtomStatistics, InMemoryGraphAdapter
from relational.plan import RelationAtom, Variable, relation_atom_key


class CoRAuxiliaryBindingFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.summary, cls.traces = run_auxiliary_binding_feedback()
        cls.strategies = cls.summary["strategies"]

    def test_feedback_conditions_each_candidate_on_shared_typed_variables(self):
        answer_only = self.strategies["answer_only_estimates"]
        shared = self.strategies["shared_variable_estimates"]

        self.assertEqual(answer_only["executed_relation_order"], ["rel.a", "rel.c", "rel.b"])
        self.assertEqual(shared["executed_relation_order"], ["rel.a", "rel.b", "rel.c"])
        self.assertEqual(answer_only["feedback_estimates"], {"rel.b": 100, "rel.c": 50})
        self.assertEqual(shared["feedback_estimates"], {"rel.b": 5, "rel.c": 10})
        self.assertEqual(
            shared["feedback_input_variables_by_relation"],
            {"rel.b": ["answer", "organization"], "rel.c": ["answer", "organization"]},
        )
        self.assertEqual(shared["statistics_inputs"][0]["binding_variables"], ["answer"])
        self.assertEqual(
            shared["statistics_inputs"][1]["binding_variables"],
            ["answer", "organization"],
        )
        self.assertEqual(shared["statistics_inputs"][1]["effective_binding_variables"], [
            "answer", "organization",
        ])
        self.assertEqual(shared["intermediate_rows_after_each_join"], [20, 5, 5])
        self.assertEqual(answer_only["intermediate_rows_after_each_join"], [20, 10, 5])

    def test_end_to_end_answers_rows_lineage_and_budget_match(self):
        answer_only = self.strategies["answer_only_estimates"]
        shared = self.strategies["shared_variable_estimates"]

        self.assertEqual(shared["terminal_row_count"], answer_only["terminal_row_count"])
        self.assertEqual(shared["terminal_row_count"], 5)
        self.assertEqual(shared["terminal_organization_ids"], answer_only["terminal_organization_ids"])
        self.assertEqual(shared["terminal_organization_ids"], [f"m.a_org_{index:02d}" for index in range(5)])
        self.assertEqual(shared["emitted_answer_multiplicity"], {"m.answer": 1})
        self.assertEqual(shared["emitted_answer_multiplicity"], answer_only["emitted_answer_multiplicity"])
        self.assertEqual(shared["complete_lineage_query_counts"], [4])
        self.assertEqual(shared["complete_lineage_row_counts"], [4])
        self.assertEqual(shared["adapter_query_calls"], answer_only["adapter_query_calls"])
        self.assertEqual(shared["adapter_query_calls"], 4)
        self.assertEqual(shared["statistics_batches"], 2)
        self.assertEqual(shared["statistics_triple_visits"], 342)
        self.assertEqual(shared["statistics_atom_predicate_checks"], 855)
        self.assertEqual(shared["statistics_triple_visits"], answer_only["statistics_triple_visits"])
        self.assertEqual(shared["statistics_atom_predicate_checks"], answer_only["statistics_atom_predicate_checks"])
        self.assertEqual(
            self.summary["fixture"]["external_requests"],
            {"graph": 0, "openai": 0, "sparql": 0},
        )

    def test_trace_carries_and_validates_conditioning_variables(self):
        trace = self.traces["scenarios"]["shared_variable_estimates"]
        plan = next(event for event in trace if event["event_type"] == "plan_decision")
        _validate_adaptive_replans(plan)
        self.assertTrue(all(
            item["bound_statistics_input_variables"] == ["answer", "organization"]
            for item in plan["adaptive_replan_by_step"][1]["candidates"]
        ))

        invalid = copy.deepcopy(plan)
        invalid["adaptive_replan_by_step"][1]["candidates"][0][
            "bound_statistics_input_variables"
        ] = ["answer", "answer"]
        with self.assertRaisesRegex(TraceContractError, "unique, sorted names"):
            _validate_adaptive_replans(invalid)

    def test_empty_input_has_exact_zero_estimates_without_an_adapter_scan(self):
        adapter = InMemoryGraphAdapter(())
        atoms = (
            RelationAtom(Variable("answer", ValueKind.URI), "rel.one", BindingValue.uri("m.one")),
            RelationAtom(Variable("answer", ValueKind.URI), "rel.two", BindingValue.uri("m.two")),
        )
        statistics, input_variables = _bound_statistics_for_candidates(
            adapter,
            atoms,
            binding_rows=(),
        )

        self.assertEqual([item.row_count for item in statistics.values()], [0, 0])
        self.assertEqual(set(input_variables.values()), {()})

    def test_heterogeneous_candidate_signatures_are_grouped_without_extra_bindings(self):
        class RecordingAdapter:
            def __init__(self):
                self.signatures = []

            def statistics_for_bound_many(self, atoms, *, binding_rows, binding_variables):
                self.signatures.append(tuple(binding_variables))
                return {
                    relation_atom_key(atom): AtomStatistics(0, {})
                    for atom in atoms
                }

        adapter = RecordingAdapter()
        answer = Variable("answer", ValueKind.URI)
        organization = Variable("organization", ValueKind.URI)
        atoms = (
            RelationAtom(answer, "rel.shared", organization),
            RelationAtom(answer, "rel.answer_only", BindingValue.uri("m.value")),
        )
        rows = ({
            "answer": BindingValue.uri("m.answer"),
            "organization": BindingValue.uri("m.organization"),
        },)

        _, input_variables = _bound_statistics_for_candidates(adapter, atoms, binding_rows=rows)

        self.assertEqual(
            set(adapter.signatures),
            {("answer",), ("answer", "organization")},
        )
        self.assertEqual(
            set(input_variables.values()),
            {("answer",), ("answer", "organization")},
        )

        class PerAtomBatchAdapter:
            def __init__(self):
                self.calls = []

            def statistics_for_bound_candidates(
                self,
                candidates,
                *,
                binding_rows,
                binding_variables_by_atom,
            ):
                self.calls.append(dict(binding_variables_by_atom))
                return {
                    relation_atom_key(atom): AtomStatistics(0, {})
                    for atom in candidates
                }

        per_atom_adapter = PerAtomBatchAdapter()
        _, per_atom_variables = _bound_statistics_for_candidates(
            per_atom_adapter,
            atoms,
            binding_rows=rows,
        )
        self.assertEqual(len(per_atom_adapter.calls), 1)
        self.assertEqual(per_atom_adapter.calls[0], per_atom_variables)
        self.assertEqual(set(per_atom_adapter.calls[0].values()), {
            ("answer",),
            ("answer", "organization"),
        })


if __name__ == "__main__":
    unittest.main()
