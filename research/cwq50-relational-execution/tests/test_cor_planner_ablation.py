"""End-to-end tests for statistics-guided CoR constraint ordering."""

import unittest

from diagnostics.offline_cor_planner_ablation import (
    CANDIDATE_COUNTS,
    DECOY_COUNTS,
    run_cor_planner_order_ablation,
)
from diagnostics.offline_cor_chunk_stress import build_cor_chunk_stress_run


class CoRPlannerOrderAblationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record, cls.trace_record = run_cor_planner_order_ablation()
        cls.points = {
            (point["candidate_count"], point["decoy_rows_per_predicate"]): point
            for point in cls.record["grid"]
        }

    def test_statistics_change_constraint_order_but_preserve_answers_and_lineage(self):
        self.assertEqual(len(self.record["grid"]), 10)
        self.assertEqual(self.record["fixture"]["candidate_counts"], list(CANDIDATE_COUNTS))
        self.assertEqual(self.record["fixture"]["decoy_rows_per_predicate"], list(DECOY_COUNTS))
        for point in self.record["grid"]:
            with self.subTest(candidates=point["candidate_count"], decoys=point["decoy_rows_per_predicate"]):
                baseline = point["unbound_reference"]
                source_order = point["chunked_source_order"]
                planned = point["chunked_statistics_order"]
                self.assertEqual(source_order["planner_relation_order"], ["rel.nationality", "rel.profession"])
                self.assertEqual(planned["planner_relation_order"], ["rel.profession", "rel.nationality"])
                self.assertEqual(baseline["planner_hint_source"], "none")
                self.assertIn("statistics_for", planned["planner_hint_source"])
                for item in (baseline, source_order, planned):
                    self.assertEqual(item["path_candidate_count"], point["candidate_count"])
                    self.assertEqual(item["reasoner_candidate_count"], point["candidate_count"])
                    self.assertEqual(item["constraint_state"], "complete")
                    self.assertEqual(item["terminal_action"], "Stop")
                    self.assertEqual(item["direct_fallback_calls"], 0)
                    self.assertEqual(item["trace_validation_error_count"], 0)
                    self.assertTrue(item["all_answer_rows_retain_path_lineage"])
                    self.assertTrue(item["all_requests_completed"])
                    self.assertLessEqual(item["transport_dispatches"], 5)
                self.assertTrue(point["comparison"]["same_answer_ids"])
                self.assertTrue(point["comparison"]["same_answer_row_multiplicity"])
                self.assertTrue(point["comparison"]["same_lineage_shape"])

    def test_selective_order_saves_rows_and_avoids_a_chunk_call_at_larger_sizes(self):
        expected = {128: (36, 0), 256: (72, 0), 257: (72, 0), 384: (107, 1), 512: (143, 1)}
        for candidates, (rows_saved, calls_saved) in expected.items():
            for decoys in DECOY_COUNTS:
                point = self.points[(candidates, decoys)]
                self.assertEqual(
                    point["comparison"]["statistics_order_rows_saved_vs_source_order"],
                    rows_saved,
                )
                self.assertEqual(
                    point["comparison"]["statistics_order_calls_saved_vs_source_order"],
                    calls_saved,
                )
                self.assertEqual(point["chunked_statistics_order"]["terminal_returned_rows"], 2 * point["chunked_statistics_order"]["answer_count"])

    def test_decoys_change_unbound_rows_but_not_chunked_plan_outputs(self):
        for candidates in CANDIDATE_COUNTS:
            no_decoys = self.points[(candidates, 0)]
            many_decoys = self.points[(candidates, 512)]
            self.assertEqual(
                no_decoys["chunked_statistics_order"]["answer_ids_sha256"],
                many_decoys["chunked_statistics_order"]["answer_ids_sha256"],
            )
            self.assertEqual(
                no_decoys["chunked_statistics_order"]["terminal_returned_rows"],
                many_decoys["chunked_statistics_order"]["terminal_returned_rows"],
            )
            self.assertEqual(
                many_decoys["unbound_reference"]["terminal_returned_rows"]
                - no_decoys["unbound_reference"]["terminal_returned_rows"],
                1024,
            )

    def test_full_trace_shows_statistics_selected_queries_and_request_accounting(self):
        self.assertEqual(self.trace_record["schema"], "cor-relational-planner-order-traces.v1")
        self.assertEqual(len(self.trace_record["scenarios"]), 1)
        scenario = self.trace_record["scenarios"][0]
        self.assertEqual(scenario["planner_relation_order"], ["rel.profession", "rel.nationality"])
        self.assertEqual(scenario["transport_dispatches"], 4)
        self.assertEqual(scenario["trace_validation_errors"], [[], []])
        self.assertEqual(len(scenario["execution_traces"]), 2)
        plan_decision = next(
            event for event in scenario["execution_traces"][1]
            if event["event_type"] == "plan_decision"
        )
        self.assertEqual(plan_decision["relation_order"], ["rel.profession", "rel.nationality"])
        self.assertIn("statistics_for", plan_decision["hint_source"])
        self.assertEqual(len(scenario["request_attempts"]), 4)
        self.assertTrue(all(attempt["outcome"] == "completed" for attempt in scenario["request_attempts"]))

    def test_evidence_is_synthetic_only_and_never_sends_external_requests(self):
        self.assertEqual(self.record["dataset_scope"], "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts")
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        self.assertEqual(self.trace_record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})

    def test_fixture_statistics_flag_requires_a_boolean(self):
        with self.assertRaisesRegex(ValueError, "use_fixture_statistics"):
            build_cor_chunk_stress_run(
                binding_pushdown=True,
                attempt_limit=5,
                run_id="invalid-statistics-flag",
                use_fixture_statistics=1,
            )


if __name__ == "__main__":
    unittest.main()
