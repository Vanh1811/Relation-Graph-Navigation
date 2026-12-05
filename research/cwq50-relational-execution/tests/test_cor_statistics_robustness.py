"""End-to-end safety checks for stale CoR planner statistics."""

import unittest

from diagnostics.offline_cor_chunk_stress import build_cor_chunk_stress_run
from diagnostics.offline_cor_statistics_robustness import run_statistics_robustness


class CoRStatisticsRobustnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record, cls.trace_record = run_statistics_robustness()
        cls.scenarios = cls.record["scenarios"]
        cls.traces = {
            scenario["statistics_profile"] + f"_cap{scenario['attempt_limit']}": scenario
            for scenario in cls.trace_record["scenarios"]
        }

    def test_stale_statistics_change_order_but_not_complete_relational_results(self):
        exact = self.scenarios["exact_cap5"]
        stale = self.scenarios["stale_cap5"]
        self.assertEqual(exact["planner_relation_order"], ["rel.profession", "rel.nationality"])
        self.assertEqual(stale["planner_relation_order"], ["rel.nationality", "rel.profession"])
        self.assertEqual(stale["transport_dispatches"], exact["transport_dispatches"] + 1)
        for field in ("answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
            self.assertEqual(stale[field], exact[field])
        self.assertEqual(stale["constraint_state"], "complete")
        self.assertEqual(stale["answer_count"], 256)
        self.assertEqual(exact["terminal_returned_rows"], 512)
        self.assertEqual(stale["terminal_returned_rows"], 655)
        self.assertEqual(stale["direct_fallback_calls"], 0)
        self.assertEqual(stale["trace_validation_error_count"], 0)

    def test_path_bound_feedback_recovers_from_stale_global_statistics_under_cap(self):
        exact = self.scenarios["exact_cap4"]
        stale = self.scenarios["stale_cap4"]
        recovered = self.scenarios["path_bound_statistics_cap4"]
        self.assertTrue(recovered["misleading_fixture_statistics"])
        self.assertTrue(recovered["use_bound_statistics"])
        self.assertEqual(recovered["planner_relation_order"], ["rel.profession", "rel.nationality"])
        self.assertIn("statistics_for_bound", recovered["planner_hint_source"])
        self.assertEqual(recovered["transport_dispatches"], 4)
        self.assertEqual(recovered["terminal_returned_rows"], exact["terminal_returned_rows"])
        self.assertEqual(recovered["answer_count"], 256)
        self.assertEqual(recovered["constraint_state"], "complete")
        self.assertEqual(recovered["denied_before_dispatch"], 0)
        self.assertEqual(stale["answer_count"], 0)
        for field in ("answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
            self.assertEqual(recovered[field], exact[field])

    def test_stale_order_fails_closed_when_exact_order_fits_the_same_cap(self):
        exact = self.scenarios["exact_cap4"]
        stale = self.scenarios["stale_cap4"]
        self.assertEqual(exact["attempt_limit"], stale["attempt_limit"])
        self.assertEqual(exact["transport_dispatches"], 4)
        self.assertEqual(exact["constraint_state"], "complete")
        self.assertEqual(exact["answer_count"], 256)
        self.assertEqual(stale["transport_dispatches"], 4)
        self.assertEqual(stale["denied_before_dispatch"], 1)
        self.assertEqual(stale["constraint_state"], "failed")
        self.assertEqual(stale["terminal_action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(stale["answer_count"], 0)
        self.assertEqual(stale["direct_fallback_calls"], 0)
        self.assertEqual(stale["trace_validation_error_count"], 0)

    def test_cap_traces_prove_completed_and_denied_attempt_accounting(self):
        self.assertEqual(
            set(self.traces),
            {"exact_fixture_cap4", "misleading_predicate_swapped_cap4", "path_bound_fixture_cap4"},
        )
        exact = self.traces["exact_fixture_cap4"]
        stale = self.traces["misleading_predicate_swapped_cap4"]
        recovered = self.traces["path_bound_fixture_cap4"]
        self.assertEqual(exact["trace_validation_errors"], [[], []])
        self.assertEqual(stale["trace_validation_errors"], [[], []])
        self.assertEqual(len(exact["request_attempts"]), 4)
        self.assertTrue(all(item["outcome"] == "completed" for item in exact["request_attempts"]))
        self.assertEqual(len(stale["request_attempts"]), 5)
        self.assertTrue(all(item["outcome"] == "completed" for item in stale["request_attempts"][:4]))
        self.assertEqual(stale["request_attempts"][-1]["outcome"], "denied_before_dispatch")
        self.assertFalse(stale["request_attempts"][-1]["reservation_made"])
        self.assertEqual(recovered["trace_validation_errors"], [[], []])
        self.assertEqual(len(recovered["request_attempts"]), 4)
        self.assertTrue(all(item["outcome"] == "completed" for item in recovered["request_attempts"]))
        plan_event = next(
            event
            for event in recovered["execution_traces"][1]
            if event["event_type"] == "plan_decision"
        )
        self.assertIn("statistics_for_bound", plan_event["hint_source"])

    def test_evidence_scope_and_comparison_flags_are_synthetic_and_offline(self):
        self.assertEqual(
            self.record["dataset_scope"],
            "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts",
        )
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        self.assertTrue(all(self.record["comparison"].values()))
        self.assertEqual(self.trace_record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})

    def test_misleading_statistics_profile_requires_statistics_support(self):
        with self.assertRaisesRegex(ValueError, "requires use_fixture_statistics"):
            build_cor_chunk_stress_run(
                binding_pushdown=True,
                attempt_limit=1,
                run_id="invalid-misleading-statistics-profile",
                misleading_fixture_statistics=True,
            )

    def test_path_bound_statistics_profile_requires_fixture_adapter(self):
        with self.assertRaisesRegex(ValueError, "use_bound_statistics requires use_fixture_statistics"):
            build_cor_chunk_stress_run(
                binding_pushdown=True,
                attempt_limit=4,
                run_id="invalid-path-bound-statistics-profile",
                use_bound_statistics=True,
            )


if __name__ == "__main__":
    unittest.main()
