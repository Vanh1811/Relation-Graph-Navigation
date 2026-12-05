"""Evidence checks for the controlled synthetic CoR overlap sweep."""

from __future__ import annotations

import unittest
import copy

from diagnostics.offline_cor_feedback_sweep import run_feedback_sweep
from diagnostics.trace_contract import TraceContractError, _validate_adaptive_replans


class CoRFeedbackSweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record, cls.trace_record = run_feedback_sweep()
        cls.scenarios = cls.record["scenarios"]

    def test_iterative_feedback_helps_only_on_the_gain_pattern(self):
        self.assertEqual(
            [
                self.scenarios[f"{pattern}_iterative_feedback"]["terminal_returned_rows"]
                - self.scenarios[f"{pattern}_path_conditioned"]["terminal_returned_rows"]
                for pattern in ("feedback_gain", "feedback_neutral", "feedback_tie")
            ],
            [-44, 0, 0],
        )

    def test_batching_and_singleton_skip_limit_feedback_to_one_extra_pass(self):
        graph_size = self.record["fixture"]["triple_count"]
        for pattern in ("feedback_gain", "feedback_neutral", "feedback_tie"):
            path = self.scenarios[f"{pattern}_path_conditioned"]
            iterative = self.scenarios[f"{pattern}_iterative_feedback"]
            self.assertEqual(path["estimator_graph_passes"], 2)
            self.assertEqual(iterative["estimator_graph_passes"], 3)
            self.assertEqual(path["estimator_single_atom_relation_ids"], ["rel.employer"])
            self.assertEqual(iterative["estimator_single_atom_relation_ids"], ["rel.employer"])
            self.assertEqual(
                [batch["candidate_atom_count"] for batch in path["estimator_batches"]],
                [3],
            )
            self.assertEqual(
                [batch["candidate_atom_count"] for batch in iterative["estimator_batches"]],
                [3, 2],
            )
            self.assertEqual(
                iterative["estimator_triple_visits"] - path["estimator_triple_visits"],
                graph_size,
            )
            self.assertEqual(
                iterative["estimator_atom_predicate_checks"],
                12288,
            )
            self.assertIsNone(
                iterative["adaptive_replan_by_step"][-1]["candidates"][0][
                    "bound_match_row_estimate"
                ]
            )

    def test_bad_feedback_can_worsen_rows_without_changing_complete_results(self):
        exact = self.scenarios["feedback_neutral_path_conditioned"]
        biased = self.scenarios["feedback_neutral_biased_feedback"]
        self.assertEqual(exact["terminal_returned_rows"], 52)
        self.assertEqual(biased["terminal_returned_rows"], 96)
        for field in (
            "answer_ids_sha256",
            "answer_multiplicity_sha256",
            "lineage_shape_sha256",
        ):
            self.assertEqual(exact[field], biased[field])

    def test_runs_are_complete_trace_valid_and_offline(self):
        for scenario in self.scenarios.values():
            self.assertEqual(scenario["transport_dispatches"], 5)
            self.assertEqual(scenario["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
            self.assertEqual(scenario["trace_validation_errors"], [[], []])
            self.assertEqual(scenario["direct_fallback_calls"], 0)
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        self.assertEqual(self.trace_record["external_requests"], self.record["external_requests"])

    def test_trace_allows_missing_estimate_only_for_single_candidate(self):
        terminal_trace = self.trace_record["scenarios"]["feedback_gain_iterative_feedback"][1]
        plan = next(event for event in terminal_trace if event["event_type"] == "plan_decision")
        invalid = copy.deepcopy(plan)
        invalid["adaptive_replan_by_step"][0]["candidates"][0][
            "bound_match_row_estimate"
        ] = None
        with self.assertRaisesRegex(TraceContractError, "only when one candidate remains"):
            _validate_adaptive_replans(invalid)


if __name__ == "__main__":
    unittest.main()
