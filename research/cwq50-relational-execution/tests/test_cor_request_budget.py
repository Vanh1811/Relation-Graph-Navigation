"""End-to-end offline budget checks through the actual CoRAgent answer loop."""

import unittest

from diagnostics.offline_cor_budget import run_cor_budget_comparison


class CoRRequestBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = run_cor_budget_comparison()
        cls.scenarios = {
            scenario["scenario_id"]: scenario
            for scenario in cls.record["scenarios"]
        }

    def test_actual_cor_path_keeps_all_candidates_and_sufficient_budget_matches_reference(self):
        reference = self.scenarios["unlimited_reference"]
        sufficient = self.scenarios["budget_covers_path_and_terminal_chunks"]

        self.assertIsNone(reference["reserved_sparql_attempts"])
        self.assertFalse(reference["request_budget_enabled"])
        self.assertEqual(reference["answer_ids"], ["m.alice"])
        self.assertEqual(sufficient["answer_ids"], reference["answer_ids"])
        self.assertEqual(sufficient["approved_constraint_ids"], reference["approved_constraint_ids"])
        self.assertEqual(sufficient["path_candidate_ids"], ["m.alice", "m.blair", "m.cara"])
        self.assertEqual(sufficient["reasoning_candidates"], ["Alice Example", "Blair Example", "Cara Example"])
        self.assertEqual(sufficient["terminal_action"], "Stop")
        self.assertEqual(sufficient["path_state"], "complete")
        self.assertEqual(sufficient["constraint_state"], "complete")
        self.assertEqual(sufficient["attempt_limit"], 6)
        self.assertTrue(sufficient["request_budget_enabled"])
        self.assertEqual(sufficient["reserved_sparql_attempts"], 6)
        self.assertEqual(sufficient["transport_dispatches"], 6)
        self.assertEqual(sufficient["denied_dispatches"], 0)
        self.assertEqual(sufficient["execution_query_counts"], [1, 5])
        self.assertEqual(sufficient["direct_fallback_calls"], 0)
        self.assertEqual(sufficient["trace_validation_errors"], [[], []])

    def test_exhaustion_mid_constraint_chunk_suppresses_answer_and_direct_fallback(self):
        denied = self.scenarios["denied_during_terminal_chunking"]

        self.assertEqual(denied["attempt_limit"], 2)
        self.assertEqual(denied["reserved_sparql_attempts"], 2)
        self.assertEqual(denied["transport_dispatches"], 2)
        self.assertEqual(denied["denied_dispatches"], 1)
        self.assertEqual(denied["terminal_action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(denied["answer_ids"], [])
        self.assertEqual(denied["path_state"], "complete")
        self.assertEqual(denied["path_candidate_ids"], ["m.alice", "m.blair", "m.cara"])
        self.assertEqual(denied["reasoning_candidates"], ["Alice Example", "Blair Example", "Cara Example"])
        self.assertEqual(denied["constraint_state"], "failed")
        self.assertEqual(denied["direct_fallback_calls"], 0)
        self.assertEqual(denied["execution_query_counts"], [1, 2])
        self.assertEqual(denied["trace_validation_errors"], [[], []])

        terminal_trace = denied["execution_traces"][1]
        attempts = [event for event in terminal_trace if event["event_type"] == "request_attempt"]
        self.assertEqual([event["outcome"] for event in attempts], ["completed", "denied_before_dispatch"])
        query_events = [event for event in terminal_trace if event["event_type"] == "query_completed"]
        denied_children = [
            child
            for event in query_events
            for child in event.get("binding_pushdown", {}).get("subqueries", [])
            if child["dispatch_outcome"] == "denied_before_dispatch"
        ]
        self.assertEqual(len(denied_children), 1)
        self.assertEqual(denied_children[0]["failure_code"], "REQUEST_BUDGET_DENIED")
        self.assertEqual(denied_children[0]["query_sha256"], attempts[-1]["query_sha256"])
        self.assertFalse(denied_children[0]["transport_executed"])
        accounting = next(event for event in terminal_trace if event["event_type"] == "operational_accounting")
        self.assertEqual(accounting["sparql_attempts"], 1)

    def test_report_is_synthetic_and_all_coR_execution_traces_validate(self):
        self.assertEqual(self.record["schema"], "cor-relational-request-budget.v1")
        self.assertEqual(
            self.record["dataset_scope"],
            "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts",
        )
        self.assertEqual(self.record["external_requests"], {"graph": 0, "openai": 0, "sparql": 0})
        for scenario in self.record["scenarios"]:
            self.assertTrue(scenario["execution_traces"])
            self.assertTrue(all(not errors for errors in scenario["trace_validation_errors"]))
            request_events = [
                event
                for trace in scenario["execution_traces"]
                for event in trace
                if event["event_type"] == "request_attempt"
            ]
            accounting_attempts = sum(
                event["sparql_attempts"]
                for trace in scenario["execution_traces"]
                for event in trace
                if event["event_type"] == "operational_accounting"
            )
            if scenario["attempt_limit"] is not None:
                self.assertEqual(accounting_attempts, scenario["reserved_sparql_attempts"])
                self.assertEqual(len(request_events), scenario["transport_dispatches"] + scenario["denied_dispatches"])


if __name__ == "__main__":
    unittest.main()
