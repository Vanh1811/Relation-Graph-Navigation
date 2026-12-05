"""Integrity and outcome checks for the seeded CoR overlap robustness sweep."""

from __future__ import annotations

import copy
import gzip
import json
from pathlib import Path
import unittest

from diagnostics.offline_cor_feedback_overlap_robustness import (
    MODES,
    RELATION_MATCH_COUNTS,
    validate_overlap_robustness_sweep,
    member_sets_for,
)


WEB = Path(__file__).resolve().parents[1] / "web"
PAGE = WEB / "cor-four-constraint-feedback.html"
REPORT = Path(__file__).resolve().parents[1] / "reports" / "COR_FEEDBACK_OVERLAP_ROBUSTNESS.md"


class CoRFeedbackOverlapRobustnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.summary = json.loads(
            (WEB / "cor-feedback-overlap-robustness.v1.json").read_text(encoding="utf-8")
        )
        trace_bytes = gzip.decompress(
            (WEB / "cor-feedback-overlap-robustness-traces.v1.json.gz").read_bytes()
        )
        cls.traces = json.loads(trace_bytes)
        validate_overlap_robustness_sweep(cls.summary, cls.traces)

    def test_fixed_seed_generators_keep_margins_and_a_known_answer(self):
        for mode in MODES:
            first = member_sets_for(mode, 7)
            second = member_sets_for(mode, 7)
            self.assertEqual(first, second)
            self.assertEqual(
                {relation: len(values) for relation, values in first.items()},
                RELATION_MATCH_COUNTS,
            )
            self.assertTrue(all(0 in values for values in first.values()))
        self.assertNotEqual(member_sets_for("independent", 7), member_sets_for("mixed", 7))

    def test_sweep_is_linked_from_the_review_page_and_has_reproduction_instructions(self):
        self.assertIn("COR_FEEDBACK_OVERLAP_ROBUSTNESS.md", PAGE.read_text(encoding="utf-8"))
        report = REPORT.read_text(encoding="utf-8")
        self.assertIn("60", report)
        self.assertIn("offline_cor_feedback_overlap_robustness", report)
        self.assertIn("fresh output paths", report)

    def test_all_sixty_actual_cor_runs_complete_with_answer_and_lineage_parity(self):
        self.assertEqual(len(self.summary["cases"]), 60)
        for case in self.summary["cases"]:
            self.assertEqual(set(case["strategy_runs"]), {"static", "path_conditioned", "iterative_feedback"})
            self.assertGreaterEqual(case["strategy_runs"]["path_conditioned"]["answer_count"], 1)
            for field in (
                "answer_count",
                "answer_ids_sha256",
                "answer_multiplicity_sha256",
                "lineage_shape_sha256",
            ):
                self.assertEqual(
                    len({run[field] for run in case["strategy_runs"].values()}),
                    1,
                    (case["case_id"], field),
                )
            self.assertEqual(case["path_conditioned_minus_iterative_rows"],
                             case["strategy_runs"]["path_conditioned"]["terminal_returned_rows"]
                             - case["strategy_runs"]["iterative_feedback"]["terminal_returned_rows"])

    def test_overlap_regime_distribution_and_estimator_work_are_recorded(self):
        comparison = self.summary["comparison"]
        overall = comparison["path_conditioned_minus_iterative_rows_over_all_fixtures"]
        self.assertEqual((overall["wins"], overall["ties"], overall["regressions"]), (18, 42, 0))
        self.assertEqual(overall["mean_rows_saved"], 8.6)
        modes = comparison["by_overlap_mode"]
        self.assertEqual(
            (modes["independent"]["path_conditioned_minus_iterative_rows"]["wins"],
             modes["independent"]["path_conditioned_minus_iterative_rows"]["ties"]),
            (8, 12),
        )
        self.assertEqual(
            modes["nested"]["path_conditioned_minus_iterative_rows"]["wins"],
            0,
        )
        self.assertEqual(
            (modes["mixed"]["path_conditioned_minus_iterative_rows"]["wins"],
             modes["mixed"]["path_conditioned_minus_iterative_rows"]["mean_rows_saved"]),
            (10, 24.5),
        )
        for result in modes.values():
            self.assertEqual(result["path_conditioned_graph_passes"], 2)
            self.assertEqual(result["iterative_graph_passes"], 4)
            self.assertEqual(result["additional_estimator_triple_visits_per_run"], 5120)
            self.assertEqual(result["additional_estimator_atom_checks_per_run"], 12800)

    def test_representative_full_trace_pairs_match_case_digests(self):
        self.assertEqual(len(self.traces["scenarios"]), 9)
        for mode in MODES:
            for strategy in ("static", "path_conditioned", "iterative_feedback"):
                key = f"overlap_{mode}_00_{strategy}"
                runs = self.traces["scenarios"][key]
                self.assertEqual(len(runs), 2)
                self.assertTrue(all(any(event["event_type"] == "case_end" for event in trace) for trace in runs))
                self.assertTrue(any(event["event_type"] == "terminal_selection" for event in runs[1]))

    def test_validator_rejects_changed_metrics_and_external_requests(self):
        changed = copy.deepcopy(self.summary)
        changed["cases"][0]["path_conditioned_minus_iterative_rows"] += 1
        with self.assertRaisesRegex(AssertionError, "row delta"):
            validate_overlap_robustness_sweep(changed, self.traces)
        changed = copy.deepcopy(self.summary)
        changed["external_requests"]["sparql"] = 1
        with self.assertRaisesRegex(AssertionError, "synthetic and offline"):
            validate_overlap_robustness_sweep(changed, self.traces)


if __name__ == "__main__":
    unittest.main()
