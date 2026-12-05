"""Checks that the reviewable demo remains synthetic and evidence-backed."""

from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from diagnostics.relational_demo import build_demo
from diagnostics.trace_contract import TRACE_SCHEMA_VERSION
from relational.plan import RelationalPlan


class RelationalDemoTests(unittest.TestCase):
    def test_demo_build_is_deterministic(self):
        self.assertEqual(build_demo(), build_demo())

    def test_demo_is_synthetic_and_every_trace_validates(self):
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network access attempted")):
            demo = build_demo()

        self.assertEqual(demo["schema"], "relational-demo.v1")
        self.assertTrue(demo["synthetic"])
        self.assertFalse(demo["evidence_boundary"]["frozen_cohort_used"])
        self.assertFalse(demo["evidence_boundary"]["historical_fresh50_used"])
        self.assertEqual(demo["evidence_boundary"]["external_model_requests"], 0)
        self.assertEqual(demo["evidence_boundary"]["external_graph_requests"], 0)
        self.assertFalse(demo["evidence_boundary"]["benchmark_result"])
        self.assertEqual(len(demo["scenarios"]), 22)
        for scenario in demo["scenarios"]:
            self.assertTrue(scenario["plan_round_trip_verified"])
            self.assertEqual(scenario["plan_json"]["schema"], "relational-plan.v1")
            self.assertEqual(RelationalPlan.from_dict(scenario["plan_json"]).sha256, scenario["plan_sha256"])
            self.assertEqual(scenario["trace_validation_errors"], [])
            self.assertEqual(scenario["trace"][0]["trace_schema_version"], TRACE_SCHEMA_VERSION)
            context = next(event for event in scenario["trace"] if event["event_type"] == "execution_context")
            self.assertEqual(context["external_model_requests"], 0)
            self.assertEqual(context["external_graph_requests"], 0)
            self.assertEqual(context["execution_source"], "local_in_memory_graph_fixture")

    def test_complete_and_truncated_fixtures_show_row_and_emission_behavior(self):
        demo = build_demo()
        scenarios = {scenario["id"]: scenario for scenario in demo["scenarios"]}

        self.assertEqual(scenarios["complete_and"]["state"], "complete")
        self.assertEqual(scenarios["complete_and"]["emitted_ids"], ["m.synthetic_p1"])
        self.assertEqual(scenarios["truncated_and"]["state"], "truncated")
        self.assertEqual(scenarios["truncated_and"]["observed_ids"], ["m.synthetic_p1"])
        self.assertEqual(scenarios["truncated_and"]["emitted_ids"], [])
        self.assertEqual(scenarios["or_union"]["emitted_ids"], ["m.synthetic_answer"])
        or_merge = next(
            event
            for event in scenarios["or_union"]["trace"]
            if event["event_type"] == "branch_merge"
        )
        self.assertEqual(or_merge["operator"], "OR")
        self.assertEqual(or_merge["output_row_count"], 1)
        self.assertEqual(len(or_merge["output_rows"][0]["source_query_ids"]), 2)

    def test_typed_literal_comparison_is_narrow_and_explicit(self):
        comparison = build_demo()["controlled_comparison"]

        self.assertEqual(comparison["typed_executor"]["matching_binding_rows"], 0)
        self.assertEqual(comparison["typed_executor"]["emitted_ids"], [])
        self.assertEqual(comparison["lexical_only_comparison"]["matching_row_pairs"], 1)
        self.assertEqual(comparison["lexical_only_comparison"]["candidate_ids"], ["m.synthetic_person"])
        self.assertEqual(comparison["fixture"]["left_value"]["value"], "7")
        self.assertNotEqual(
            comparison["fixture"]["left_value"]["datatype"],
            comparison["fixture"]["right_value"]["datatype"],
        )
        self.assertIn("does not measure answer accuracy", comparison["interpretation"])

    def test_join_order_ablation_keeps_results_and_reduces_intermediate_rows(self):
        report = build_demo()["join_order_comparison"]

        self.assertEqual(report["fixed_relation_order"], ["rel.alpha", "rel.beta", "rel.gamma"])
        self.assertEqual(report["estimated_relation_order"], ["rel.gamma", "rel.alpha", "rel.beta"])
        self.assertEqual(report["fixed_order"]["peak_intermediate_rows"], 8)
        self.assertEqual(report["estimated_order"]["peak_intermediate_rows"], 1)
        self.assertEqual(report["fixed_order"]["adapter_query_count"], 3)
        self.assertEqual(report["estimated_order"]["adapter_query_count"], 3)
        self.assertEqual(report["perturbed_relation_order"], report["fixed_relation_order"])
        self.assertEqual(report["perturbed_order"]["peak_intermediate_rows"], 8)
        self.assertEqual(report["perturbed_order"]["adapter_query_count"], 3)
        self.assertTrue(report["same_typed_result_rows"])
        self.assertTrue(report["perturbed_typed_result_rows_match"])
        self.assertTrue(report["estimates_are_exact_for_synthetic_unfiltered_scans"])
        self.assertEqual(report["estimate_source"], "InMemoryGraphAdapter.statistics_for")
        self.assertEqual(report["shared_variables_by_step"][1], {
            "relation_id": "rel.alpha",
            "shared_variables": ["person"],
        })
        optimized = next(item for item in build_demo()["scenarios"] if item["id"] == "join_order_estimated")
        plan_event = next(event for event in optimized["trace"] if event["event_type"] == "plan_decision")
        self.assertEqual(plan_event["hint_source"], "InMemoryGraphAdapter.statistics_for")
        self.assertEqual(plan_event["row_count_hints"], {
            "rel.alpha": 8,
            "rel.beta": 8,
            "rel.gamma": 1,
        })
        perturbed = next(item for item in build_demo()["scenarios"] if item["id"] == "join_order_perturbed")
        perturbed_event = next(event for event in perturbed["trace"] if event["event_type"] == "plan_decision")
        self.assertEqual(perturbed_event["hint_source"], "deliberately_perturbed_synthetic_hints")

    def test_candidate_ranking_trace_matches_the_planned_atom_and_relation_order(self):
        optimized = next(
            item for item in build_demo()["scenarios"] if item["id"] == "join_order_estimated"
        )
        plan_event = next(
            event for event in optimized["trace"] if event["event_type"] == "plan_decision"
        )
        steps = plan_event["candidate_selection_by_step"]
        selected = [next(candidate for candidate in step["candidates"] if candidate["selected"]) for step in steps]

        self.assertEqual(len(steps[0]["candidates"]), 3)
        self.assertEqual([candidate["atom_key"] for candidate in selected], plan_event["atom_order"])
        self.assertEqual([candidate["relation_id"] for candidate in selected], plan_event["relation_order"])
        self.assertTrue(all(len(step["candidates"]) > 0 for step in steps))

    def test_distinct_counts_reduce_triangle_join_rows_with_same_answer_set(self):
        report = build_demo()["fanout_comparison"]

        self.assertEqual(report["row_counts"], {
            "rel.triangle_alpha": 4,
            "rel.triangle_beta": 4,
            "rel.triangle_gamma": 4,
        })
        self.assertEqual(report["cardinality_only_order"], [
            "rel.triangle_alpha",
            "rel.triangle_beta",
            "rel.triangle_gamma",
        ])
        self.assertEqual(report["distinct_count_order"], [
            "rel.triangle_alpha",
            "rel.triangle_gamma",
            "rel.triangle_beta",
        ])
        self.assertEqual(report["cardinality_only"]["peak_intermediate_rows"], 16)
        self.assertEqual(report["distinct_count"]["peak_intermediate_rows"], 4)
        self.assertEqual(report["cardinality_only"]["adapter_query_count"], 3)
        self.assertEqual(report["distinct_count"]["adapter_query_count"], 3)
        self.assertTrue(report["same_typed_result_rows"])
        self.assertEqual(report["distinct_count_estimated_intermediate_rows"], [
            {"relation_id": "rel.triangle_alpha", "estimated_rows": 4},
            {"relation_id": "rel.triangle_gamma", "estimated_rows": 4},
            {"relation_id": "rel.triangle_beta", "estimated_rows": 4},
        ])
        self.assertEqual(report["disjoint_domain_check"], {
            "estimated_join_rows": 2,
            "ndv_only_estimated_join_rows": 2,
            "frequency_estimated_join_rows": 0,
            "observed_join_rows": 0,
            "execution_state": "complete",
            "emitted_ids": [],
            "trace_merge_completeness": "complete",
        })
        disjoint = next(item for item in build_demo()["scenarios"] if item["id"] == "domain_overlap_mismatch")
        planning = next(event for event in disjoint["trace"] if event["event_type"] == "plan_decision")
        frequency = planning["frequency_estimates_by_atom_step"][-1]
        merge = next(event for event in disjoint["trace"] if event["event_type"] == "branch_merge")
        self.assertEqual(planning["ndv_only_estimated_join_rows"], 2)
        self.assertEqual(frequency["mode"], "typed_value_frequency")
        self.assertEqual(frequency["estimated_rows"], 0)
        self.assertEqual(merge["output_row_count"], 0)

    def test_distinct_count_propagation_is_bounded_and_traced(self):
        demo = build_demo()
        report = demo["distinct_count_consistency"]

        self.assertEqual(report["relation_order"], [
            "rel.cap_a",
            "rel.cap_b",
            "rel.cap_c",
            "rel.cap_d",
        ])
        self.assertTrue(report["distinct_counts_never_exceed_estimated_rows"])
        self.assertEqual(report["after_cap_b_x_distinct_count"], 1)
        self.assertTrue(report["same_typed_result_rows"])
        self.assertEqual(report["fixed_plan"]["final_row_count"], 3)
        self.assertEqual(report["planned"]["final_row_count"], 3)
        self.assertEqual(report["fixed_plan"]["adapter_query_count"], 4)
        self.assertEqual(report["planned"]["adapter_query_count"], 4)
        self.assertEqual(report["fixed_plan"]["peak_merge_rows"], report["planned"]["peak_merge_rows"])

        scenario = next(item for item in demo["scenarios"] if item["id"] == "distinct_count_cap_planned")
        decision = next(event for event in scenario["trace"] if event["event_type"] == "plan_decision")
        self.assertEqual(
            decision["distinct_count_propagation_rule"],
            "cap known variable counts at estimated intermediate rows",
        )
        self.assertEqual(decision["estimated_distinct_counts_by_atom_step"][1]["distinct_counts"]["x"], 1)

    def test_same_scan_statistics_expose_distinct_count_skew_blindness(self):
        demo = build_demo()
        report = demo["skew_estimate_comparison"]

        self.assertTrue(report["same_scan_statistics"])
        self.assertEqual(
            [item["ndv_only_estimated_join_rows"] for item in report["cases"]],
            [8, 8, 8],
        )
        self.assertEqual(
            [item["frequency_estimated_join_rows"] for item in report["cases"]],
            [8, 10, 6],
        )
        self.assertEqual(
            [item["observed_join_rows"] for item in report["cases"]],
            [8, 10, 6],
        )
        self.assertTrue(all(item["execution_state"] == "complete" for item in report["cases"]))
        self.assertTrue(all(item["trace_validation_errors"] == [] for item in report["cases"]))
        for label in ("balanced", "aligned_skew", "opposed_skew"):
            scenario = next(item for item in demo["scenarios"] if item["id"] == f"skew_{label}")
            planning = next(event for event in scenario["trace"] if event["event_type"] == "plan_decision")
            merge = next(event for event in scenario["trace"] if event["event_type"] == "branch_merge")
            frequency = planning["frequency_estimates_by_atom_step"][-1]
            self.assertEqual(frequency["mode"], "typed_value_frequency")
            self.assertEqual(frequency["estimated_rows"], merge["output_row_count"])
            self.assertEqual(merge["output_row_count"], report["cases"][
                ("balanced", "aligned_skew", "opposed_skew").index(label)
            ]["observed_join_rows"])

    def test_typed_frequency_summary_recovers_disjoint_domain_cardinality(self):
        comparison = build_demo()["fanout_comparison"]["disjoint_domain_check"]

        self.assertEqual(comparison["ndv_only_estimated_join_rows"], 2)
        self.assertEqual(comparison["frequency_estimated_join_rows"], 0)
        self.assertEqual(comparison["observed_join_rows"], 0)
        self.assertEqual(comparison["execution_state"], "complete")

    def test_frequency_summary_fallback_boundaries_are_visible_in_complete_traces(self):
        demo = build_demo()
        cases = demo["frequency_fallback_comparison"]["cases"]

        self.assertEqual([item["id"] for item in cases], ["over_cap_skew", "multi_variable_correlation"])
        self.assertEqual([item["estimate_mode"] for item in cases], ["distinct_count_uniform"] * 2)
        self.assertEqual([item["ndv_only_estimated_join_rows"] for item in cases], [68, 1])
        self.assertEqual([item["frequency_estimated_join_rows"] for item in cases], [68, 1])
        self.assertEqual([item["observed_join_rows"] for item in cases], [67, 0])
        self.assertTrue(all(item["execution_state"] == "complete" for item in cases))
        self.assertTrue(all(item["trace_validation_errors"] == [] for item in cases))

        over_cap = next(item for item in demo["scenarios"] if item["id"] == "frequency_fallback_over_cap_skew")
        over_cap_plan = next(event for event in over_cap["trace"] if event["event_type"] == "plan_decision")
        over_cap_evidence = over_cap_plan["frequency_estimates_by_atom_step"][-1]
        self.assertIsNone(over_cap_evidence["left_frequency_sha256"])
        multi = next(item for item in demo["scenarios"] if item["id"] == "frequency_fallback_multi_variable_correlation")
        multi_plan = next(event for event in multi["trace"] if event["event_type"] == "plan_decision")
        multi_evidence = multi_plan["frequency_estimates_by_atom_step"][-1]
        self.assertEqual(multi_evidence["shared_variables"], ["x", "y"])
        self.assertIsNone(multi_evidence["left_frequency_sha256"])

    def test_cartesian_frequency_propagation_and_empty_component_are_traced(self):
        comparison = build_demo()["cartesian_frequency_comparison"]
        cases = comparison["cases"]

        self.assertEqual([item["estimate_modes"] for item in cases], [
            ["typed_value_frequency", "cartesian_product", "typed_value_frequency"],
            ["typed_value_frequency", "zero_input_rows", "zero_input_rows"],
        ])
        self.assertEqual([item["estimated_rows_by_step"] for item in cases], [[2, 6, 8], [0, 0, 0]])
        self.assertEqual([item["observed_final_rows"] for item in cases], [8, 0])
        self.assertTrue(all(item["typed_binding_rows_match_original"] for item in cases))
        self.assertTrue(all(item["trace_validation_errors"] == [] for item in cases))

        empty = next(item for item in build_demo()["scenarios"] if item["id"] == "frequency_cartesian_empty_component")
        planning = next(event for event in empty["trace"] if event["event_type"] == "plan_decision")
        final_estimate = planning["frequency_estimates_by_atom_step"][-1]
        self.assertEqual(final_estimate["mode"], "zero_input_rows")
        self.assertIsNone(final_estimate["left_frequency_sha256"])

    def test_hash_join_ablation_matches_nested_reference_with_compact_complete_evidence(self):
        demo = build_demo()
        report = demo["join_algorithm_comparison"]

        self.assertEqual(report["left_input_rows"], 128)
        self.assertEqual(report["right_input_rows"], 128)
        self.assertEqual(report["reference_nested_loop_candidate_checks"], 128 * 128)
        self.assertEqual(report["reference_nested_loop_matches"], 0)
        self.assertEqual(report["hash_left_key_probes"], 128)
        self.assertEqual(report["hash_bucket_pairs"], 0)
        self.assertEqual(report["hash_matches"], 0)
        self.assertTrue(report["same_pair_sequence"])
        self.assertEqual(report["candidate_pairs_eliminated"], 128 * 128)
        self.assertEqual(report["partition_count"], 256)
        self.assertEqual(report["pairwise_rejection_records"], 0)
        self.assertEqual(report["evidence_schema"], "relational-join-evidence.v1")
        self.assertEqual(report["trace_validation_errors"], [])
        self.assertFalse(report["wall_clock_benchmark"])

        scenario = next(item for item in demo["scenarios"] if item["id"] == "join_hash_disjoint")
        merge = next(event for event in scenario["trace"] if event["event_type"] == "branch_merge")
        self.assertEqual(merge["elimination_evidence"]["candidate_pair_count"], 128 * 128)
        self.assertEqual(merge["elimination_evidence"]["eliminated_pair_count"], 128 * 128)

    def test_atom_level_hints_disambiguate_repeated_predicate_in_demo(self):
        demo = build_demo()
        report = demo["repeated_predicate_comparison"]

        self.assertEqual(report["relation_id"], "rel.edge")
        self.assertNotEqual(report["broad_atom_key"], report["selective_atom_key"])
        self.assertEqual(report["row_count_hints_by_atom"][report["broad_atom_key"]], 9)
        self.assertEqual(report["row_count_hints_by_atom"][report["selective_atom_key"]], 1)
        self.assertEqual(report["frequency_value_counts_by_atom"][report["broad_atom_key"]], 9)
        self.assertEqual(report["frequency_value_counts_by_atom"][report["selective_atom_key"]], 1)
        self.assertEqual(report["frequency_estimate_mode"], "typed_value_frequency")
        self.assertEqual(report["frequency_estimated_join_rows"], 1)
        self.assertEqual(
            report["relation_only_atom_order"],
            [report["broad_atom_key"], report["selective_atom_key"]],
        )
        self.assertEqual(
            report["atom_specific_atom_order"],
            [report["selective_atom_key"], report["broad_atom_key"]],
        )
        self.assertEqual(report["relation_only_query_row_counts"], [9, 1])
        self.assertEqual(report["atom_specific_query_row_counts"], [1, 9])
        self.assertEqual(report["relation_only_hash_key_probes"], 9)
        self.assertEqual(report["atom_specific_hash_key_probes"], 1)
        self.assertTrue(report["same_typed_result_rows"])
        self.assertTrue(report["same_emitted_ids"])
        self.assertEqual(report["relation_only_adapter_queries"], 2)
        self.assertEqual(report["atom_specific_adapter_queries"], 2)

        scenario = next(item for item in demo["scenarios"] if item["id"] == "repeated_predicate_atom_hints")
        decision = next(event for event in scenario["trace"] if event["event_type"] == "plan_decision")
        self.assertEqual(decision["atom_order"], report["atom_specific_atom_order"])
        frequency = decision["frequency_estimates_by_atom_step"][-1]
        self.assertEqual(frequency["mode"], "typed_value_frequency")
        self.assertEqual(frequency["left_frequency_value_count"], 1)
        self.assertEqual(frequency["candidate_frequency_value_count"], 9)


if __name__ == "__main__":
    unittest.main()
