"""End-to-end checks for bounded CoR terminal conjunction pushdown."""

from __future__ import annotations

import unittest

from diagnostics.offline_cor_conjunction_pushdown import run_conjunction_comparison


class CoRConjunctionPushdownTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.summary, cls.trace_record = run_conjunction_comparison()

    def test_sweep_is_bounded_and_uses_only_synthetic_local_inputs(self):
        design = self.summary["fixture_design"]
        self.assertEqual(design["fixture_count"], 12)
        self.assertEqual(design["overlap_sizes"], [3, 4, 5, 6, 7, 9])
        self.assertEqual(design["replicates_per_overlap"], 2)
        self.assertEqual(design["terminal_constraint_count"], 4)
        self.assertEqual(design["path_candidate_count"], 30)
        self.assertEqual(design["request_budgets"], [5, 2])
        self.assertEqual(design["total_end_to_end_runs"], 48)
        self.assertEqual(design["external_requests"], {"model": 0, "graph": 0, "sparql": 0})
        self.assertEqual(self.summary["dataset_scope"], "seeded_synthetic_overlap_fixtures_only")
        self.assertTrue(self.summary["parity"]["no_external_requests"])
        self.assertEqual(self.trace_record["external_requests"], {"model": 0, "graph": 0, "sparql": 0})

    def test_typed_answers_and_atom_lineage_are_invariant_at_the_complete_budget(self):
        self.assertTrue(self.summary["parity"]["same_answers_and_reconstructed_atom_provenance_at_cap_five"])
        self.assertTrue(self.summary["parity"]["all_complete_traces_validate"])
        for fixture in self.summary["fixtures"]:
            conditions = fixture["conditions"]
            control = conditions["per_atom_cap_5"]
            fused = conditions["conjunction_cap_5"]
            self.assertEqual(control["state"], "complete")
            self.assertEqual(fused["state"], "complete")
            self.assertEqual(
                control["answer_organization_bindings"],
                fused["answer_organization_bindings"],
            )
            self.assertEqual(control["answer_ids"], fused["answer_ids"])
            logical_lineage = lambda run: [
                (
                    row["answer"],
                    row["organization"],
                    row["source_relations"],
                    row["logical_atom_sources"],
                )
                for row in run["lineage"]
            ]
            self.assertEqual(logical_lineage(control), logical_lineage(fused))
            self.assertTrue(all(row["observed_query_row_count"] == 5 for row in control["lineage"]))
            self.assertTrue(all(row["observed_query_row_count"] == 2 for row in fused["lineage"]))
            self.assertTrue(all(row["logical_atom_source_count"] == 4 for row in fused["lineage"]))
            self.assertTrue(all(row["trace_errors"] == 0 for row in conditions.values()))

    def test_pushdown_reduces_transport_work_and_exposes_local_execution_overhead(self):
        summary = self.summary["strategy_summary"]
        control = summary["per_atom_cap_5"]
        fused = summary["conjunction_cap_5"]
        self.assertEqual(control["runs"], 12)
        self.assertEqual(fused["runs"], 12)
        self.assertEqual(control["mean_dispatched_calls"], 5)
        self.assertEqual(fused["mean_dispatched_calls"], 2)
        self.assertAlmostEqual(control["mean_returned_data_rows"], 55.1666666667)
        self.assertAlmostEqual(fused["mean_returned_data_rows"], 34.0833333333)
        self.assertAlmostEqual(control["mean_query_bytes"], 2891.75)
        self.assertAlmostEqual(fused["mean_query_bytes"], 1348.0)
        self.assertEqual(control["mean_triple_visits"], fused["mean_triple_visits"])
        self.assertGreater(control["median_elapsed_ms"], 0)
        self.assertGreater(fused["median_elapsed_ms"], 0)

    def test_two_request_budget_distinguishes_complete_fusion_from_fail_closed_control(self):
        self.assertTrue(
            self.summary["parity"]["fused_plan_completes_at_two_while_atom_control_fails_closed"]
        )
        for fixture in self.summary["fixtures"]:
            conditions = fixture["conditions"]
            control = conditions["per_atom_cap_2"]
            fused = conditions["conjunction_cap_2"]
            reference = conditions["conjunction_cap_5"]
            self.assertNotEqual(control["state"], "complete")
            self.assertEqual(control["answer_ids"], [])
            self.assertEqual(fused["state"], "complete")
            self.assertEqual(fused["answer_ids"], reference["answer_ids"])
            self.assertEqual(fused["answer_organization_bindings"], reference["answer_organization_bindings"])
            self.assertEqual(fused["dispatched_transport_calls"], 2)

    def test_representative_complete_and_budget_traces_are_preserved(self):
        self.assertEqual(
            self.trace_record["schema"],
            "cor-terminal-conjunction-pushdown-traces.v1",
        )
        scenarios = self.trace_record["scenarios"]
        self.assertEqual(
            set(scenarios),
            {
                "per_atom_cap_5",
                "conjunction_cap_5",
                "per_atom_cap_2",
                "conjunction_cap_2",
            },
        )
        for traces in scenarios.values():
            self.assertTrue(traces)
            for events in traces:
                self.assertGreaterEqual(len(events), 2)
                self.assertEqual(events[0]["event_type"], "case_start")
                self.assertEqual(events[-1]["event_type"], "case_end")
        fused_queries = [
            event
            for events in scenarios["conjunction_cap_5"]
            for event in events
            if event["event_type"] == "query_completed"
            and len(event.get("relation_ids", ())) > 1
        ]
        self.assertEqual(len(fused_queries), 1)
        self.assertEqual(
            {item["relation_id"] for item in fused_queries[0]["relation_ids"]},
            {"rel.a", "rel.b", "rel.c", "rel.d"},
        )
        atom_sources = fused_queries[0]["atom_provenance_by_row"][0]["atom_sources"]
        self.assertEqual(len(atom_sources), 4)


if __name__ == "__main__":
    unittest.main()
