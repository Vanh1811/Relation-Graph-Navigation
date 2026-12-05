"""End-to-end tests for observed-binding CoR constraint replanning."""

from __future__ import annotations

import copy
import unittest

from chain_of_relations.schema import Entity, Relation
from diagnostics.offline_cor_chunk_stress import _uri
from diagnostics.offline_cor_iterative_feedback import run_iterative_feedback_comparison
from diagnostics.trace_contract import TraceContractError, _validate_adaptive_replans
from integrations.cor_relational import CoRIntegrationError, execute_cor_constraints
from relational.bindings import ValueKind
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable


class CoRIterativeFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record, cls.trace_record = run_iterative_feedback_comparison()
        cls.scenarios = cls.record["scenarios"]

    def test_iterative_feedback_replans_from_each_observed_join(self):
        one_shot = self.scenarios["path_conditioned"]
        iterative = self.scenarios["iterative_feedback"]
        self.assertEqual(
            one_shot["executed_relation_order"],
            ["rel.department", "rel.nationality", "rel.profession"],
        )
        self.assertEqual(
            iterative["executed_relation_order"],
            ["rel.department", "rel.profession", "rel.nationality"],
        )
        steps = iterative["adaptive_replan_by_step"]
        self.assertEqual(
            [step["input_row_count"] for step in steps],
            [512, 50, 1],
        )
        self.assertEqual(
            [step["output_row_count"] for step in steps],
            [50, 1, 1],
        )
        self.assertEqual(
            [step["selected_relation_id"] for step in steps],
            ["rel.department", "rel.profession", "rel.nationality"],
        )
        self.assertEqual(
            [
                {candidate["relation_id"]: candidate["bound_match_row_estimate"] for candidate in step["candidates"]}
                for step in steps
            ],
            [
                {"rel.profession": 100, "rel.nationality": 60, "rel.department": 50},
                {"rel.profession": 1, "rel.nationality": 45},
                {"rel.nationality": None},
            ],
        )

    def test_all_complete_orders_preserve_answers_multiplicity_and_lineage_shape(self):
        complete = [
            self.scenarios[name]
            for name in ("static", "stale_global", "path_conditioned", "iterative_feedback")
        ]
        self.assertEqual(
            {item["answer_ids_sha256"] for item in complete},
            {complete[0]["answer_ids_sha256"]},
        )
        self.assertEqual(
            {item["answer_multiplicity_sha256"] for item in complete},
            {complete[0]["answer_multiplicity_sha256"]},
        )
        self.assertEqual(
            {item["lineage_shape_sha256"] for item in complete},
            {complete[0]["lineage_shape_sha256"]},
        )
        for item in complete:
            self.assertEqual(item["answer_count"], 1)
            self.assertEqual(item["answer_multiplicity"], {"m.seed0000": 1})
            self.assertEqual(item["constraint_state"], "complete")
            self.assertEqual(item["transport_dispatches"], 5)
            self.assertEqual(item["attempt_limit"], 5)
            self.assertEqual(item["denied_before_dispatch"], 0)
            self.assertEqual(item["direct_fallback_calls"], 0)
            self.assertEqual(item["trace_validation_errors"], [[], []])

    def test_iterative_feedback_reduces_rows_under_the_same_call_cap(self):
        static = self.scenarios["static"]
        stale = self.scenarios["stale_global"]
        one_shot = self.scenarios["path_conditioned"]
        iterative = self.scenarios["iterative_feedback"]
        self.assertEqual(static["terminal_returned_rows"], 102)
        self.assertEqual(stale["terminal_returned_rows"], 102)
        self.assertEqual(one_shot["terminal_returned_rows"], 96)
        self.assertEqual(iterative["terminal_returned_rows"], 52)
        self.assertEqual(
            self.record["comparison"]["iterative_terminal_row_reduction_vs_path_conditioned"],
            0.458333,
        )
        self.assertNotEqual(stale["planner_relation_order"], one_shot["planner_relation_order"])
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})

    def test_cap_four_denies_final_dispatch_and_suppresses_answers(self):
        denied = self.scenarios["iterative_feedback_cap4"]
        self.assertEqual(denied["attempt_limit"], 4)
        self.assertEqual(denied["transport_dispatches"], 4)
        self.assertEqual(denied["denied_before_dispatch"], 1)
        self.assertEqual(denied["constraint_state"], "failed")
        self.assertEqual(denied["terminal_action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(denied["answer_count"], 0)
        self.assertEqual(denied["direct_fallback_calls"], 0)
        self.assertEqual(denied["request_attempts"][-1]["outcome"], "denied_before_dispatch")
        self.assertFalse(denied["request_attempts"][-1]["reservation_made"])
        self.assertEqual(denied["trace_validation_errors"], [[], []])

    def test_trace_contract_rejects_a_replan_disconnected_from_intermediate_rows(self):
        trace = self.trace_record["scenarios"]["iterative_feedback"][1]
        plan_event = next(event for event in trace if event["event_type"] == "plan_decision")
        corrupted = copy.deepcopy(plan_event)
        corrupted["adaptive_replan_by_step"][1]["input_rows_sha256"] = "0" * 64
        with self.assertRaisesRegex(TraceContractError, "prior observed intermediate rows"):
            _validate_adaptive_replans(corrupted)

    def test_trace_fixture_is_separate_from_cohort_and_has_full_execution_events(self):
        self.assertEqual(self.record["dataset_scope"], "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts")
        self.assertEqual(self.trace_record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        for scenario_traces in self.trace_record["scenarios"].values():
            self.assertEqual(len(scenario_traces), 2)
            terminal_trace = scenario_traces[1]
            self.assertTrue(any(event["event_type"] == "query_completed" for event in terminal_trace))
            self.assertTrue(any(event["event_type"] == "branch_merge" for event in terminal_trace))
            self.assertTrue(any(event["event_type"] == "terminal_selection" for event in terminal_trace))

    def test_missing_bound_statistics_hook_is_rejected_before_path_queries(self):
        adapter = InMemoryGraphAdapter((
            Triple(_uri("m.person"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.person"), "rel.flag", _uri("m.yes")),
        ))
        constraint = RelationAtom(
            Variable("answer", ValueKind.URI),
            "rel.flag",
            _uri("m.yes"),
        )
        with self.assertRaisesRegex(CoRIntegrationError, "does not provide statistics_for_bound"):
            execute_cor_constraints(
                Entity(id="m.acme", name="Example Company"),
                (Relation(id="rel.employer", score=1.0, left=False),),
                (constraint,),
                adapter,
                run_id="iterative-missing-statistics-hook",
                use_iterative_bound_statistics=True,
            )
        self.assertEqual(adapter.calls, [])


if __name__ == "__main__":
    unittest.main()
