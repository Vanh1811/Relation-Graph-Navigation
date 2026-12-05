"""Sensitivity checks for chunked CoR binding execution."""

import unittest

from diagnostics.offline_cor_sensitivity import (
    CANDIDATE_COUNTS,
    DECOY_COUNTS,
    run_cor_chunk_sensitivity,
)
from diagnostics.offline_cor_chunk_stress import build_cor_chunk_stress_run


class CoRChunkSensitivityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = run_cor_chunk_sensitivity()
        cls.points = {
            (point["candidate_count"], point["decoy_rows_per_predicate"]): point
            for point in cls.record["grid"]
        }

    def test_full_grid_preserves_answers_multiplicity_lineage_and_valid_traces(self):
        self.assertEqual(len(self.record["grid"]), 15)
        self.assertEqual(self.record["fixture"]["candidate_counts"], list(CANDIDATE_COUNTS))
        self.assertEqual(self.record["fixture"]["decoy_rows_per_predicate"], list(DECOY_COUNTS))
        for point in self.record["grid"]:
            with self.subTest(candidates=point["candidate_count"], decoys=point["decoy_rows_per_predicate"]):
                self.assertTrue(point["comparison"]["same_answer_ids"])
                self.assertTrue(point["comparison"]["same_answer_row_multiplicity"])
                self.assertTrue(point["comparison"]["same_lineage_shape"])
                for strategy in (point["unbound"], point["chunked_values"]):
                    self.assertEqual(strategy["path_candidate_count"], point["candidate_count"])
                    self.assertEqual(strategy["reasoner_candidate_count"], point["candidate_count"])
                    self.assertEqual(strategy["constraint_state"], "complete")
                    self.assertEqual(strategy["terminal_action"], "Stop")
                    self.assertEqual(strategy["direct_fallback_calls"], 0)
                    self.assertEqual(strategy["trace_validation_error_count"], 0)
                    self.assertEqual(len(strategy["trace_event_counts"]), 2)
                    self.assertTrue(strategy["all_requests_completed"])
                    self.assertTrue(strategy["all_answer_rows_retain_path_lineage"])
                    self.assertEqual(strategy["denied_before_dispatch"], 0)

    def test_zero_decoys_exposes_call_overhead_without_row_reduction(self):
        for candidates in CANDIDATE_COUNTS:
            with self.subTest(candidates=candidates):
                point = self.points[(candidates, 0)]
                self.assertEqual(point["comparison"]["row_reduction"], 0)
                self.assertEqual(point["comparison"]["row_reduction_fraction"], 0.0)
                expected_chunk_calls = 3 if candidates <= 256 else 4 if candidates == 257 else 5
                self.assertEqual(point["unbound"]["transport_dispatches"], 3)
                self.assertEqual(point["chunked_values"]["transport_dispatches"], expected_chunk_calls)

    def test_decoy_selectivity_changes_row_reduction_without_answer_changes(self):
        for candidates in CANDIDATE_COUNTS:
            no_decoys = self.points[(candidates, 0)]
            many_decoys = self.points[(candidates, 512)]
            self.assertEqual(no_decoys["unbound"]["answer_ids_sha256"], many_decoys["unbound"]["answer_ids_sha256"])
            self.assertEqual(no_decoys["unbound"]["answer_count"], many_decoys["unbound"]["answer_count"])
            self.assertGreater(many_decoys["comparison"]["row_reduction"], 0)
            self.assertEqual(many_decoys["comparison"]["row_reduction"], 1024)

    def test_fixture_parameter_bounds_match_configured_chunk_capacity(self):
        with self.assertRaisesRegex(ValueError, "candidate_count"):
            build_cor_chunk_stress_run(
                binding_pushdown=True,
                attempt_limit=5,
                run_id="invalid-candidate-count",
                candidate_count=513,
            )
        with self.assertRaisesRegex(ValueError, "decoy_count_per_predicate"):
            build_cor_chunk_stress_run(
                binding_pushdown=True,
                attempt_limit=5,
                run_id="invalid-decoy-count",
                decoy_count_per_predicate=-1,
            )

    def test_record_has_no_external_calls_or_cohort_data(self):
        self.assertEqual(self.record["dataset_scope"], "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts")
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        self.assertEqual(self.record["fixture"]["shared_request_cap"], 5)


if __name__ == "__main__":
    unittest.main()
