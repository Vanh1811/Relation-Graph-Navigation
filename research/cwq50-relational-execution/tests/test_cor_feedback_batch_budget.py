"""Integrity checks for bounded CoR estimator feedback budgets."""

from __future__ import annotations

import copy
import gzip
import json
from pathlib import Path
import unittest

from chain_of_relations.schema import Entity, Relation
from diagnostics.offline_cor_feedback_batch_budget import (
    STRATEGIES,
    validate_feedback_batch_budget_sweep,
)
from diagnostics.trace_contract import TraceContractError, _validate_adaptive_replans, _validate_feedback_batch_budget
from integrations.cor_relational import execute_cor_constraints


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class CoRFeedbackBatchBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.summary = json.loads(
            (WEB / "cor-feedback-batch-budget.v1.json").read_text(encoding="utf-8")
        )
        cls.trace_record = json.loads(
            gzip.decompress((WEB / "cor-feedback-batch-budget-traces.v1.json.gz").read_bytes())
        )
        validate_feedback_batch_budget_sweep(cls.summary, cls.trace_record)

    def _terminal_plan(self, mode: str, strategy: str) -> dict:
        trace_pair = self.trace_record["scenarios"][f"batch_{mode}_00_{strategy}"]
        return next(event for event in trace_pair[1] if event["event_type"] == "plan_decision")

    def test_all_sixty_fixtures_preserve_results_under_zero_one_and_two_batches(self):
        self.assertEqual(len(self.summary["cases"]), 60)
        for case in self.summary["cases"]:
            runs = case["strategy_runs"]
            self.assertEqual(set(runs), set(STRATEGIES))
            for field in (
                "answer_count",
                "answer_ids_sha256",
                "answer_multiplicity_sha256",
                "lineage_shape_sha256",
            ):
                self.assertEqual(len({runs[strategy][field] for strategy in STRATEGIES}), 1)
            self.assertEqual([runs[strategy]["adaptive_feedback_batches_used"] for strategy in STRATEGIES], [0, 1, 2])
            self.assertEqual([runs[strategy]["estimator_graph_passes"] for strategy in STRATEGIES], [2, 3, 4])
            self.assertTrue(all(runs[strategy]["transport_dispatches"] == 6 for strategy in STRATEGIES))
            self.assertEqual(
                runs[STRATEGIES[1]]["estimator_triple_visits"] - runs[STRATEGIES[0]]["estimator_triple_visits"],
                2560,
            )
            self.assertEqual(
                runs[STRATEGIES[2]]["estimator_triple_visits"] - runs[STRATEGIES[1]]["estimator_triple_visits"],
                2560,
            )
            self.assertEqual(
                runs[STRATEGIES[1]]["estimator_atom_predicate_checks"] - runs[STRATEGIES[0]]["estimator_atom_predicate_checks"],
                7680,
            )
            self.assertEqual(
                runs[STRATEGIES[2]]["estimator_atom_predicate_checks"] - runs[STRATEGIES[1]]["estimator_atom_predicate_checks"],
                5120,
            )

    def test_second_batch_has_small_incremental_row_reduction(self):
        overall = self.summary["comparison"]["incremental_rows_saved_by_second_batch_overall"]
        self.assertEqual(
            (overall["wins"], overall["ties"], overall["regressions"], overall["mean_rows_saved"], overall["max_rows_saved"]),
            (4, 56, 0, 0.067, 1),
        )
        self.assertEqual(
            self.summary["comparison"]["rows_saved_cap0_vs_cap1_overall"]["wins"],
            16,
        )
        self.assertEqual(
            self.summary["comparison"]["rows_saved_cap0_vs_cap2_overall"]["wins"],
            18,
        )
        self.assertEqual(
            sum(case["rows_saved_by_feedback"]["cap0_vs_cap1"] for case in self.summary["cases"]),
            512,
        )
        self.assertEqual(
            sum(case["rows_saved_by_feedback"]["cap0_vs_cap2"] for case in self.summary["cases"]),
            516,
        )

    def test_traces_distinguish_fresh_feedback_from_cached_order(self):
        cap0 = self._terminal_plan("independent", STRATEGIES[0])
        cap1 = self._terminal_plan("independent", STRATEGIES[1])
        cap2 = self._terminal_plan("independent", STRATEGIES[2])
        self.assertNotIn("adaptive_replan_by_step", cap0)
        self.assertEqual(cap0["adaptive_feedback_batches_used"], 0)
        invalid_zero = copy.deepcopy(cap0)
        invalid_zero["adaptive_replan_by_step"] = copy.deepcopy(cap1["adaptive_replan_by_step"])
        with self.assertRaisesRegex(TraceContractError, "zero-feedback"):
            _validate_feedback_batch_budget(invalid_zero)
        self.assertEqual(
            [step["selection_source"] for step in cap1["adaptive_replan_by_step"]],
            ["path_conditioned", "fresh_feedback", "cached_order", "singleton"],
        )
        self.assertEqual(
            [step["selection_source"] for step in cap2["adaptive_replan_by_step"]],
            ["path_conditioned", "fresh_feedback", "fresh_feedback", "singleton"],
        )
        cached = cap1["adaptive_replan_by_step"][2]
        self.assertTrue(all(candidate["bound_match_row_estimate"] is None for candidate in cached["candidates"]))

    def test_trace_validator_rejects_cached_order_and_budget_tampering(self):
        plan = copy.deepcopy(self._terminal_plan("independent", STRATEGIES[1]))
        plan["adaptive_replan_by_step"][2]["ranked_remaining_atom_keys"].reverse()
        with self.assertRaisesRegex(TraceContractError, "cached order"):
            _validate_adaptive_replans(plan)

        plan = copy.deepcopy(self._terminal_plan("independent", STRATEGIES[2]))
        plan["adaptive_feedback_batches_used"] = 3
        with self.assertRaisesRegex(TraceContractError, "batch count"):
            _validate_feedback_batch_budget(plan)

        zero_plan = copy.deepcopy(self._terminal_plan("independent", STRATEGIES[0]))
        zero_plan["adaptive_execution_plan_sha256"] = "0" * 64
        with self.assertRaisesRegex(TraceContractError, "zero-feedback execution plan"):
            _validate_feedback_batch_budget(zero_plan)

    def test_explicit_batch_limit_requires_valid_opt_in_statistics(self):
        topic = Entity(id="m.acme", name="Example Company")
        path = (Relation(id="rel.employer", score=1.0, left=False),)
        for invalid in (-1, True):
            with self.subTest(limit=invalid), self.assertRaisesRegex(ValueError, "non-negative integer"):
                execute_cor_constraints(topic, path, (), object(), max_iterative_bound_statistics_batches=invalid)
        with self.assertRaisesRegex(ValueError, "requires bound and iterative statistics"):
            execute_cor_constraints(
                topic,
                path,
                (),
                object(),
                use_iterative_bound_statistics=True,
                max_iterative_bound_statistics_batches=0,
            )

    def test_demo_and_report_link_the_reproducible_artifacts(self):
        page = (WEB / "cor-feedback-batch-budget.html").read_text(encoding="utf-8")
        script = (WEB / "cor-feedback-batch-budget.mjs").read_text(encoding="utf-8")
        report = (ROOT / "reports" / "COR_FEEDBACK_BATCH_BUDGET.md").read_text(encoding="utf-8")
        self.assertIn("cor-feedback-batch-budget.mjs", page)
        self.assertIn("cor-feedback-batch-budget.v1.json", script)
        self.assertIn("COR_FEEDBACK_BATCH_BUDGET.md", page)
        self.assertIn("offline_cor_feedback_batch_budget", report)
        self.assertIn("zero, one, and two", report)
        self.assertIn("60", report)


if __name__ == "__main__":
    unittest.main()
