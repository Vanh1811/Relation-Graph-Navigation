"""Regression checks for heterogeneous CoR feedback over mock SPARQL."""

from __future__ import annotations

import unittest

from diagnostics.offline_cor_robustness_sweep import run_robustness_sweep


class CoRRobustnessSweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_robustness_sweep()

    def test_sweep_is_bounded_and_uses_no_external_requests(self):
        fixture = self.result["fixture_design"]
        self.assertEqual(fixture["fixture_count"], 12)
        self.assertEqual(fixture["total_end_to_end_runs"], 48)
        self.assertEqual(fixture["feedback_cap"], 1)
        self.assertEqual(fixture["external_requests"], {"model": 0, "sparql": 0, "graph": 0})
        self.assertEqual(set(self.result["strategy_summary"]), {"baseline", "exact", "neutral", "incorrect"})

    def test_answer_binding_and_full_query_lineage_are_invariant(self):
        self.assertEqual(self.result["parity"], {
            "same_typed_answer_organization_bindings": True,
            "same_provenance_relations_and_source_counts": True,
            "all_complete_traces_validate": True,
            "all_terminal_rows_keep_path_and_four_constraint_sources": True,
        })
        for strategy, summary in self.result["strategy_summary"].items():
            self.assertTrue(summary["all_provenance_valid"], strategy)
            self.assertEqual(summary["query_calls_min_max"], [5, 5], strategy)
            if strategy != "baseline":
                self.assertTrue(summary["all_heterogeneous_feedback_signatures_seen"], strategy)

    def test_estimator_sensitivity_changes_order_but_not_answers_or_provenance(self):
        for fixture in self.result["fixtures"]:
            strategies = fixture["strategies"]
            baseline = strategies["baseline"]
            exact = strategies["exact"]
            neutral = strategies["neutral"]
            incorrect = strategies["incorrect"]
            self.assertEqual(baseline["terminal_binding_count"], exact["terminal_binding_count"])
            self.assertEqual(baseline["terminal_binding_count"], neutral["terminal_binding_count"])
            self.assertEqual(baseline["terminal_binding_count"], incorrect["terminal_binding_count"])
            self.assertEqual(baseline["query_relation_order"], ["rel.a", "rel.c", "rel.b", "rel.d"])
            self.assertEqual(neutral["query_relation_order"], ["rel.a", "rel.c", "rel.b", "rel.d"])
            self.assertEqual(incorrect["query_relation_order"][:2], ["rel.a", "rel.d"])
            self.assertEqual(set(incorrect["query_relation_order"][2:]), {"rel.b", "rel.c"})
            expected_exact_second = "rel.b" if fixture["overlap_size"] < 7 else "rel.c"
            self.assertEqual(exact["query_relation_order"][1], expected_exact_second)
            self.assertEqual(neutral["join_output_rows"][1], 7)
            self.assertEqual(incorrect["join_output_rows"][1], 8)
            if fixture["overlap_size"] < 7:
                self.assertEqual(exact["join_output_rows"][1], fixture["overlap_size"])
                self.assertGreater(incorrect["join_output_rows"][1], exact["join_output_rows"][1])

    def test_cost_counts_expose_feedback_work_separately_from_mock_transport(self):
        baseline = self.result["strategy_summary"]["baseline"]
        exact = self.result["strategy_summary"]["exact"]
        self.assertEqual(baseline["mean_statistics_batches"], 0)
        self.assertEqual(exact["mean_statistics_batches"], 2)
        self.assertEqual(exact["mean_statistics_triple_visits"], 346)
        self.assertGreater(exact["mean_statistics_atom_predicate_checks"], 0)
        self.assertEqual(exact["query_calls_min_max"], [5, 5])
        self.assertGreater(baseline["mean_end_to_end_elapsed_ms"], 0)
        self.assertGreater(exact["mean_statistics_elapsed_ms"], 0)


if __name__ == "__main__":
    unittest.main()
