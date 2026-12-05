"""Offline checks that a shared attempt budget gates physical VALUES chunks."""

import unittest

from diagnostics.offline_chunk_budget import run_case, run_synthetic_demo


class ChunkedRequestBudgetTests(unittest.TestCase):
    def test_budget_reserves_each_physical_batch_and_traces_pre_dispatch_denial(self):
        scenario = run_case(2)

        self.assertEqual(scenario["terminal_state"], "failed")
        self.assertEqual(scenario["answer_ids"], [])
        self.assertEqual(scenario["reserved_sparql_attempts"], 2)
        self.assertEqual(scenario["transport_dispatches"], 2)
        self.assertEqual(scenario["denied_dispatches"], 1)

        evidence = scenario["terminal_query"]["binding_pushdown"]
        self.assertEqual(evidence["planned_chunk_count"], 3)
        self.assertEqual(evidence["attempted_chunk_count"], 2)
        self.assertEqual(evidence["executed_chunk_count"], 1)
        self.assertEqual(
            [item["dispatch_outcome"] for item in evidence["subqueries"]],
            ["transport_invoked", "denied_before_dispatch"],
        )
        denied_child = evidence["subqueries"][-1]
        self.assertFalse(denied_child["transport_executed"])
        self.assertEqual(denied_child["failure_code"], "REQUEST_BUDGET_DENIED")
        self.assertIn("sparql_attempts", denied_child["dispatch_denial_reason"])

        attempts = scenario["request_attempts"]
        self.assertEqual(
            [event["outcome"] for event in attempts],
            ["completed", "completed", "denied_before_dispatch"],
        )
        self.assertEqual(attempts[-1]["query_sha256"], denied_child["query_sha256"])
        trace_terminal = scenario["terminal_trace_event"]
        self.assertEqual(
            trace_terminal["binding_pushdown"]["subqueries"][-1]["dispatch_outcome"],
            "denied_before_dispatch",
        )
        self.assertEqual(scenario["trace_validation_errors"], [])

    def test_sufficient_budget_dispatches_every_chunk_and_preserves_answers(self):
        scenario = run_case(4)

        self.assertEqual(scenario["terminal_state"], "complete")
        self.assertEqual(scenario["answer_ids"], [f"m.seed{index}" for index in range(5)])
        self.assertEqual(scenario["reserved_sparql_attempts"], 4)
        self.assertEqual(scenario["transport_dispatches"], 4)
        self.assertEqual(scenario["denied_dispatches"], 0)
        self.assertEqual(
            [event["outcome"] for event in scenario["request_attempts"]],
            ["completed"] * 4,
        )
        evidence = scenario["terminal_query"]["binding_pushdown"]
        self.assertEqual(evidence["executed_chunk_count"], 3)
        self.assertEqual(scenario["trace_validation_errors"], [])

    def test_zero_budget_denial_is_traced_on_initial_atom_and_suppresses_answers(self):
        scenario = run_case(0)

        self.assertEqual(scenario["terminal_state"], "failed")
        self.assertEqual(scenario["answer_ids"], [])
        self.assertEqual(scenario["reserved_sparql_attempts"], 0)
        self.assertEqual(scenario["transport_dispatches"], 0)
        self.assertEqual(scenario["denied_dispatches"], 1)
        self.assertEqual(len(scenario["request_attempts"]), 1)
        self.assertEqual(scenario["request_attempts"][0]["outcome"], "denied_before_dispatch")
        initial_query = next(
            event for event in scenario["trace_events"]
            if event["event_type"] == "query_completed"
            and event["relation_ids"][0]["relation_id"] == "rel.candidate"
        )
        self.assertEqual(initial_query["dispatch_evidence"]["outcome"], "denied_before_dispatch")
        merge = next(event for event in scenario["trace_events"] if event["event_type"] == "branch_merge")
        self.assertIn("incomplete_left_input", merge["completeness"]["skipped_branch_reasons"].values())
        self.assertEqual(scenario["trace_validation_errors"], [])

    def test_browser_record_contains_only_validated_offline_scenarios(self):
        record = run_synthetic_demo()

        self.assertEqual(record["schema"], "relational-chunk-request-budget.v1")
        self.assertEqual(record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        self.assertEqual(
            [scenario["scenario_id"] for scenario in record["scenarios"]],
            ["denied_before_first_send", "denied_during_chunking", "budget_covers_all_chunks"],
        )
        self.assertTrue(all(scenario["trace_validation_errors"] == [] for scenario in record["scenarios"]))


if __name__ == "__main__":
    unittest.main()
