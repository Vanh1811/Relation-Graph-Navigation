"""Regression checks for bounded CoR COUNT feedback over mock SPARQL."""

from __future__ import annotations

import unittest

from diagnostics.offline_cor_integration import OfflineConstrainedCoRAgent
from diagnostics.offline_cor_robustness_sweep import (
    ROOT,
    _MockProductionSparqlAdapter,
    _MeasuredMockTransport,
    _build_fixture,
    run_robustness_sweep,
)
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import Triple
from relational.plan import RelationAtom, Variable, relation_atom_key
from relational.sparql_adapter import SparqlStatisticsUnavailable


class CoRRobustnessSweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_robustness_sweep()

    def test_sweep_is_bounded_and_uses_no_external_requests(self):
        fixture = self.result["fixture_design"]
        self.assertEqual(fixture["fixture_count"], 12)
        self.assertEqual(fixture["strategy_count"], 5)
        self.assertEqual(fixture["total_end_to_end_runs"], 60)
        self.assertEqual(fixture["feedback_cap"], 1)
        self.assertEqual(fixture["mock_total_request_cap"], 12)
        self.assertEqual(fixture["statistics_query_cap_per_batch"], 16)
        self.assertEqual(fixture["statistics_branch_cap_per_query"], 16)
        self.assertEqual(fixture["statistics_values_row_cap_per_query"], 1024)
        self.assertEqual(fixture["statistics_query_byte_cap"], 262144)
        self.assertEqual(fixture["batched_statistics_query_cap_per_feedback_batch"], 1)
        self.assertEqual(fixture["external_requests"], {"model": 0, "sparql": 0, "graph": 0})
        self.assertEqual(
            set(self.result["strategy_summary"]),
            {"baseline", "exact", "exact_batched", "neutral", "incorrect"},
        )

    def test_answer_binding_and_full_query_lineage_are_invariant(self):
        self.assertEqual(self.result["parity"], {
            "same_typed_answer_organization_bindings": True,
            "same_provenance_relations_and_source_counts": True,
            "all_complete_traces_validate": True,
            "all_mock_queries_have_trace_attempts": True,
            "all_terminal_rows_keep_path_and_four_constraint_sources": True,
        })
        for strategy, summary in self.result["strategy_summary"].items():
            self.assertTrue(summary["all_provenance_valid"], strategy)
            expected_calls = {
                "baseline": [5, 5],
                "exact": [12, 12],
                "exact_batched": [7, 7],
                "neutral": [9, 9],
                "incorrect": [12, 12],
            }[strategy]
            self.assertEqual(summary["query_calls_min_max"], expected_calls, strategy)
            self.assertEqual(summary["mean_data_query_calls"], 5, strategy)
            if strategy != "baseline":
                self.assertTrue(summary["all_heterogeneous_feedback_signatures_seen"], strategy)

    def test_exact_count_queries_use_heterogeneous_signatures_and_typed_counts(self):
        exact = self.result["fixtures"][0]["strategies"]["exact"]
        self.assertEqual(exact["transport_statistics_query_calls"], 7)
        calls = exact["statistics_count_calls"]
        self.assertEqual(len(calls), 7)
        self.assertEqual(
            {item["relation_id"]: item["reported_count"] for item in calls[:4]},
            {"rel.a": 10, "rel.b": 100, "rel.c": 15, "rel.d": 18},
        )
        feedback = {
            item["relation_id"]: item
            for item in calls[-3:]
        }
        self.assertEqual(feedback["rel.b"]["binding_variables"], "answer,organization")
        self.assertEqual(feedback["rel.c"]["binding_variables"], "answer,organization")
        self.assertEqual(feedback["rel.d"]["binding_variables"], "answer")
        self.assertTrue(all(len(item["query_sha256"]) == 64 for item in calls))

    def test_mock_count_query_counts_distinct_triples_and_binding_rows(self):
        answer = BindingValue.uri("m.answer")
        organization = BindingValue.uri("m.organization")
        triple = Triple(answer, "rel.member_of", organization)
        triples = (triple, triple)
        transport = _MeasuredMockTransport(triples)
        adapter = _MockProductionSparqlAdapter(
            triples,
            transport,
            statistics_policy=None,
        )
        atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "rel.member_of",
            Variable("organization", ValueKind.URI),
        )

        result = adapter.statistics_for_bound_candidates(
            (atom,),
            binding_rows=(
                {"answer": answer, "organization": organization},
                {"answer": answer, "organization": organization},
            ),
            binding_variables_by_atom={
                relation_atom_key(atom): ("answer", "organization"),
            },
        )

        self.assertEqual(result[relation_atom_key(atom)].row_count, 1)
        self.assertEqual(adapter.statistics_query_count, 1)
        self.assertEqual(transport.returned_rows_by_kind["statistics"], 1)

    def test_estimator_sensitivity_changes_order_but_not_answers_or_provenance(self):
        for fixture in self.result["fixtures"]:
            strategies = fixture["strategies"]
            baseline = strategies["baseline"]
            exact = strategies["exact"]
            neutral = strategies["neutral"]
            incorrect = strategies["incorrect"]
            self.assertEqual(baseline["terminal_binding_count"], exact["terminal_binding_count"])
            self.assertEqual(baseline["terminal_binding_count"], strategies["exact_batched"]["terminal_binding_count"])
            self.assertEqual(baseline["terminal_binding_count"], neutral["terminal_binding_count"])
            self.assertEqual(baseline["terminal_binding_count"], incorrect["terminal_binding_count"])
            self.assertEqual(exact["join_output_rows"], strategies["exact_batched"]["join_output_rows"])
            self.assertEqual(exact["query_relation_order"], strategies["exact_batched"]["query_relation_order"])
            self.assertEqual(baseline["query_relation_order"], ["rel.a", "rel.c", "rel.b", "rel.d"])
            self.assertEqual(neutral["query_relation_order"], ["rel.a", "rel.c", "rel.b", "rel.d"])
            self.assertEqual(incorrect["query_relation_order"][:2], ["rel.a", "rel.d"])
            self.assertEqual(set(incorrect["query_relation_order"][2:]), {"rel.b", "rel.c"})
            expected_exact_second = "rel.b" if fixture["overlap_size"] < 7 else "rel.c"
            self.assertEqual(exact["query_relation_order"][1], expected_exact_second)
            self.assertEqual(neutral["join_output_rows"][1], 7)
            self.assertEqual(incorrect["join_output_rows"][1], 8)
            if fixture["overlap_size"] < 7:
                self.assertEqual(exact["join_output_rows"][1], fixture["overlap_size"])
                self.assertGreater(incorrect["join_output_rows"][1], exact["join_output_rows"][1])

    def test_cost_counts_include_bounded_statistics_transport_overhead(self):
        baseline = self.result["strategy_summary"]["baseline"]
        exact = self.result["strategy_summary"]["exact"]
        batched = self.result["strategy_summary"]["exact_batched"]
        self.assertEqual(baseline["mean_statistics_batches"], 0)
        self.assertEqual(exact["mean_statistics_batches"], 2)
        self.assertEqual(baseline["mean_statistics_query_calls"], 0)
        self.assertEqual(exact["mean_statistics_query_calls"], 7)
        self.assertEqual(exact["query_calls_min_max"], [12, 12])
        self.assertEqual(batched["mean_statistics_query_calls"], 2)
        self.assertEqual(batched["query_calls_min_max"], [7, 7])
        self.assertEqual(batched["mean_mock_evaluator_triple_visits"], exact["mean_mock_evaluator_triple_visits"])
        self.assertLess(batched["mean_statistics_query_bytes"], exact["mean_statistics_query_bytes"])
        self.assertLess(batched["mean_transport_query_bytes"], exact["mean_transport_query_bytes"])
        self.assertEqual(exact["mean_data_query_calls"], 5)
        self.assertGreater(exact["mean_statistics_query_bytes"], 0)
        self.assertGreater(exact["mean_transport_query_bytes"], baseline["mean_transport_query_bytes"])
        self.assertGreater(
            exact["mean_mock_evaluator_triple_visits"],
            baseline["mean_mock_evaluator_triple_visits"],
        )
        self.assertGreater(baseline["mean_end_to_end_elapsed_ms"], 0)
        self.assertGreater(exact["mean_statistics_elapsed_ms"], 0)
        self.assertEqual(
            self.result["strategy_summary"]["neutral"]["mean_statistics_query_calls"],
            4,
        )
        self.assertEqual(self.result["strategy_summary"]["incorrect"]["mean_statistics_query_calls"], 7)

    def test_batched_statistics_returns_the_same_candidate_estimates_with_two_requests(self):
        fixture = self.result["fixtures"][0]["strategies"]
        exact = fixture["exact"]["statistics_count_calls"]
        batched = fixture["exact_batched"]["statistics_count_calls"]
        estimate_key = lambda item: (
            item["relation_id"],
            item["binding_variables"],
            item["input_row_count"],
            item["reported_count"],
        )
        self.assertEqual(sorted(map(estimate_key, batched)), sorted(map(estimate_key, exact)))
        self.assertEqual(fixture["exact"]["transport_statistics_query_calls"], 7)
        self.assertEqual(fixture["exact_batched"]["transport_statistics_query_calls"], 2)
        self.assertEqual(
            len({item["query_sha256"] for item in batched}),
            2,
        )

    def test_partial_count_response_fails_closed_before_terminal_data_queries(self):
        triples, constraints, names = _build_fixture(3, 20261506)

        class PartialCountTransport(_MeasuredMockTransport):
            def __call__(self, query):
                response = super().__call__(query)
                if "SELECT (COUNT(*) AS ?__count)" in query:
                    return {"status": "partial", "rows": response["rows"]}
                return response

        transport = PartialCountTransport(triples)
        adapter = _MockProductionSparqlAdapter(
            triples,
            transport,
            statistics_policy=None,
        )
        agent = OfflineConstrainedCoRAgent(
            adapter=adapter,
            entity_names=names,
            run_id="partial-statistics-fail-closed",
            use_bound_statistics=True,
        )

        with self.assertRaisesRegex(SparqlStatisticsUnavailable, "PARTIAL_RESPONSE"):
            agent.answer(
                "Which synthetic people satisfy all four typed constraints?",
                [ROOT],
                relational_constraints=constraints,
            )

        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(transport.query_counts_by_kind["data"], 1)
        self.assertEqual(adapter.statistics_query_count, 1)
        self.assertEqual(adapter.statistics_calls[-1]["failure_code"], "PARTIAL_RESPONSE")
        self.assertEqual(agent.last_execution.path_seed.relation_ids, ("rel.employer",))


if __name__ == "__main__":
    unittest.main()
