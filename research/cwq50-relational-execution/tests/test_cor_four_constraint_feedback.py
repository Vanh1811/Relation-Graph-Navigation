"""End-to-end checks for multiple four-constraint CoR replans."""

from __future__ import annotations

import hashlib
import unittest

from diagnostics.offline_cor_four_constraint_feedback import (
    run_four_constraint_feedback,
    _artifact_json,
)


class CoRFourConstraintFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record, cls.trace_record = run_four_constraint_feedback()
        cls.scenarios = cls.record["scenarios"]

    def test_gain_profile_replans_twice_from_observed_rows(self):
        path = self.scenarios["feedback_gain_path_conditioned_cap6"]
        iterative = self.scenarios["feedback_gain_iterative_feedback_cap6"]
        self.assertEqual(
            path["executed_relation_order"],
            ["rel.department", "rel.nationality", "rel.region", "rel.profession"],
        )
        self.assertEqual(
            iterative["executed_relation_order"],
            ["rel.department", "rel.profession", "rel.region", "rel.nationality"],
        )
        self.assertEqual(
            [step["input_row_count"] for step in iterative["adaptive_replan_by_step"]],
            [512, 50, 20, 1],
        )
        self.assertEqual(
            [step["selected_relation_id"] for step in iterative["adaptive_replan_by_step"]],
            ["rel.department", "rel.profession", "rel.region", "rel.nationality"],
        )
        self.assertEqual(
            [batch["candidate_atom_count"] for batch in iterative["estimator_batches"]],
            [4, 3, 2],
        )
        self.assertIsNone(
            iterative["adaptive_replan_by_step"][-1]["candidates"][0][
                "bound_match_row_estimate"
            ]
        )

    def test_gain_neutral_and_tie_profiles_preserve_complete_results(self):
        expected = {
            "feedback_gain": (112, 72),
            "feedback_neutral": (64, 64),
            "feedback_tie": (95, 95),
        }
        for profile, row_counts in expected.items():
            with self.subTest(profile=profile):
                static = self.scenarios[f"{profile}_static_cap6"]
                path = self.scenarios[f"{profile}_path_conditioned_cap6"]
                iterative = self.scenarios[f"{profile}_iterative_feedback_cap6"]
                self.assertEqual(
                    (path["terminal_returned_rows"], iterative["terminal_returned_rows"]),
                    row_counts,
                )
                for field in (
                    "answer_ids_sha256",
                    "answer_multiplicity_sha256",
                    "lineage_shape_sha256",
                ):
                    self.assertEqual(len({static[field], path[field], iterative[field]}), 1)
                for item in (static, path, iterative):
                    self.assertEqual(item["constraint_state"], "complete")
                    self.assertEqual(item["transport_dispatches"], 6)
                    self.assertEqual(item["trace_validation_errors"], [[], []])

    def test_wrong_second_feedback_increases_rows_without_changing_answers(self):
        exact = self.scenarios["feedback_gain_iterative_feedback_cap6"]
        biased = self.scenarios["feedback_gain_biased_feedback_cap6"]
        self.assertEqual(exact["terminal_returned_rows"], 72)
        self.assertEqual(biased["terminal_returned_rows"], 91)
        self.assertEqual(
            biased["executed_relation_order"],
            ["rel.department", "rel.profession", "rel.nationality", "rel.region"],
        )
        for field in (
            "answer_ids_sha256",
            "answer_multiplicity_sha256",
            "lineage_shape_sha256",
        ):
            self.assertEqual(exact[field], biased[field])

    def test_five_call_control_fails_closed_before_the_sixth_request(self):
        capped = self.scenarios["feedback_gain_iterative_cap5"]
        self.assertEqual(capped["transport_dispatches"], 5)
        self.assertEqual(capped["denied_before_dispatch"], 1)
        self.assertNotEqual(capped["constraint_state"], "complete")
        self.assertEqual(capped["answer_count"], 0)
        self.assertEqual(capped["direct_fallback_calls"], 0)
        self.assertEqual(capped["trace_validation_errors"], [[], []])

    def test_all_traces_are_synthetic_complete_evidence_with_a_stable_digest(self):
        self.assertEqual(self.record["dataset_scope"], "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts")
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        self.assertEqual(self.trace_record["external_requests"], self.record["external_requests"])
        self.assertEqual(
            hashlib.sha256(_artifact_json(self.trace_record)).hexdigest(),
            self.record["trace_record_sha256"],
        )
        for key, runs in self.trace_record["scenarios"].items():
            self.assertEqual(len(runs), 2, key)
            self.assertTrue(any(event["event_type"] == "terminal_selection" for event in runs[1]), key)


if __name__ == "__main__":
    unittest.main()
