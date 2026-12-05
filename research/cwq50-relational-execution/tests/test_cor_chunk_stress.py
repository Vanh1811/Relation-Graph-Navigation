"""End-to-end checks for above-bound CoR candidate execution."""

import unittest

from diagnostics.offline_cor_chunk_stress import run_cor_chunk_stress_comparison


class CoRChunkStressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = run_cor_chunk_stress_comparison()
        cls.scenarios = {
            scenario["scenario_id"]: scenario
            for scenario in cls.record["scenarios"]
        }

    def test_chunked_and_unbound_runs_match_answers_and_path_lineage(self):
        unbound = self.scenarios["unbound_reference_cap5"]
        chunked = self.scenarios["chunked_values_cap5"]

        self.assertEqual(unbound["attempt_limit"], chunked["attempt_limit"])
        self.assertEqual(unbound["attempt_limit"], 5)
        self.assertEqual(unbound["binding_pushdown"], False)
        self.assertEqual(chunked["binding_pushdown"], True)
        self.assertEqual(unbound["path_candidate_count"], 257)
        self.assertEqual(chunked["path_candidate_count"], 257)
        self.assertEqual(unbound["path_row_count"], 257)
        self.assertEqual(chunked["path_row_count"], 257)
        self.assertEqual(unbound["reasoner_candidate_count"], 257)
        self.assertEqual(chunked["reasoner_candidate_count"], 257)
        self.assertEqual(unbound["answer_ids"], chunked["answer_ids"])
        self.assertEqual(len(unbound["answer_ids"]), 128)
        self.assertEqual(unbound["answer_multiplicity_by_id"], chunked["answer_multiplicity_by_id"])
        self.assertEqual(unbound["answer_row_count"], chunked["answer_row_count"])
        self.assertTrue(all(item["source_path_row_ids"] for item in chunked["answer_lineage"]))
        self.assertTrue(all(item["source_path_row_ids"] for item in unbound["answer_lineage"]))
        def lineage_shape(scenario):
            return sorted(
                (
                    item["answer_id"],
                    len(item["source_path_row_ids"]),
                    item["source_query_count"],
                    item["source_row_count"],
                )
                for item in scenario["answer_lineage"]
            )

        self.assertEqual(lineage_shape(unbound), lineage_shape(chunked))
        self.assertEqual(unbound["constraint_state"], "complete")
        self.assertEqual(chunked["constraint_state"], "complete")
        self.assertEqual(unbound["terminal_action"], "Stop")
        self.assertEqual(chunked["terminal_action"], "Stop")
        self.assertEqual(unbound["direct_fallback_calls"], 0)
        self.assertEqual(chunked["direct_fallback_calls"], 0)
        self.assertEqual(unbound["trace_validation_errors"], [[], []])
        self.assertEqual(chunked["trace_validation_errors"], [[], []])

    def test_chunked_values_reduces_local_terminal_rows_with_more_calls(self):
        comparison = self.record["comparison"]
        unbound = self.scenarios["unbound_reference_cap5"]
        chunked = self.scenarios["chunked_values_cap5"]

        self.assertEqual(comparison["same_request_cap"], 5)
        self.assertEqual(comparison["unbound_terminal_returned_rows"], 1352)
        self.assertEqual(comparison["chunked_terminal_returned_rows"], 328)
        self.assertEqual(comparison["terminal_returned_row_reduction_fraction"], 0.757396)
        self.assertEqual(unbound["transport_dispatches"], 3)
        self.assertEqual(chunked["transport_dispatches"], 4)
        self.assertEqual(unbound["reserved_sparql_attempts"], 3)
        self.assertEqual(chunked["reserved_sparql_attempts"], 4)
        self.assertEqual(unbound["denied_before_dispatch"], 0)
        self.assertEqual(chunked["denied_before_dispatch"], 0)
        self.assertEqual(chunked["returned_rows_by_relation"]["rel.nationality"]["returned_rows"], 200)
        self.assertEqual(chunked["returned_rows_by_relation"]["rel.profession"]["returned_rows"], 128)
        self.assertIn("does not measure endpoint graph scans", comparison["interpretation"])

    def test_budget_denial_after_partial_chunked_work_suppresses_the_result(self):
        denied = self.scenarios["chunked_values_denied_at_cap3"]

        self.assertEqual(denied["attempt_limit"], 3)
        self.assertEqual(denied["reserved_sparql_attempts"], 3)
        self.assertEqual(denied["transport_dispatches"], 3)
        self.assertEqual(denied["denied_before_dispatch"], 1)
        self.assertEqual(denied["path_candidate_count"], 257)
        self.assertEqual(denied["reasoner_candidate_count"], 257)
        self.assertEqual(denied["constraint_state"], "failed")
        self.assertEqual(denied["terminal_action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(denied["answer_ids"], [])
        self.assertEqual(denied["direct_fallback_calls"], 0)
        self.assertEqual(denied["trace_validation_errors"], [[], []])
        self.assertEqual(denied["request_attempts"][-1]["outcome"], "denied_before_dispatch")
        self.assertFalse(denied["request_attempts"][-1]["reservation_made"])

    def test_record_is_synthetic_and_reports_no_external_requests(self):
        self.assertEqual(self.record["schema"], "cor-relational-chunk-stress.v1")
        self.assertEqual(
            self.record["dataset_scope"],
            "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts",
        )
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        self.assertTrue(
            all(
                not errors
                for scenario in self.record["scenarios"]
                for errors in scenario["trace_validation_errors"]
            )
        )


if __name__ == "__main__":
    unittest.main()
