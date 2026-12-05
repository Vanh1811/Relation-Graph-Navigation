import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const webPath = new URL("./", import.meta.url);
const demo = JSON.parse(await readFile(new URL("relational-demo.json", webPath), "utf8"));
const html = await readFile(new URL("relational-demo.html", webPath), "utf8");
const index = await readFile(new URL("index.html", webPath), "utf8");
const moduleSource = await readFile(new URL("relational-demo.mjs", webPath), "utf8");

test("the page and its data are clearly synthetic and not benchmark evidence", () => {
  assert.equal(demo.schema, "relational-demo.v1");
  assert.equal(demo.synthetic, true);
  assert.equal(demo.evidence_boundary.benchmark_result, false);
  assert.equal(demo.evidence_boundary.external_model_requests, 0);
  assert.equal(demo.evidence_boundary.external_graph_requests, 0);
  assert.match(html, /Not a benchmark result/);
  assert.match(html, /in-memory graph adapter/);
  assert.match(html, /do not use CWQ or Fresh50/);
  assert.match(index, /href="\.\/relational-demo\.html"/);
  assert.match(moduleSource, /fetch\("\.\/relational-demo\.json"/);
  assert.match(moduleSource, /textContent/);
});

test("each displayed scenario contains ordered, validated trace evidence", () => {
  assert.equal(demo.trace_schema_version, "cwq50.trace.v1");
  assert.equal(demo.scenarios.length, 22);
  for (const scenario of demo.scenarios) {
    assert.equal(scenario.plan_json.schema, "relational-plan.v1");
    assert.equal(scenario.plan_round_trip_verified, true);
    assert.deepEqual(scenario.trace_validation_errors, []);
    assert.ok(scenario.trace.length >= 5);
    scenario.trace.forEach((event, index) => {
      assert.equal(event.trace_schema_version, "cwq50.trace.v1");
      assert.equal(event.sequence_no, index + 1);
      assert.equal(event.dataset, "synthetic_relational_fixture");
    });
  }
});

test("typed-literal comparison shows the narrow synthetic distinction", () => {
  const comparison = demo.controlled_comparison;
  assert.equal(comparison.fixture.left_value.value, comparison.fixture.right_value.value);
  assert.notEqual(comparison.fixture.left_value.datatype, comparison.fixture.right_value.datatype);
  assert.equal(comparison.typed_executor.matching_binding_rows, 0);
  assert.equal(comparison.lexical_only_comparison.matching_row_pairs, 1);
  assert.equal(demo.scenarios.find((scenario) => scenario.id === "truncated_and").emitted_ids.length, 0);
  assert.equal(demo.scenarios.find((scenario) => scenario.id === "or_union").emitted_ids[0], "m.synthetic_answer");
});

test("join-order ablation reports identical results and synthetic row-count evidence", () => {
  const comparison = demo.join_order_comparison;
  assert.equal(comparison.same_typed_result_rows, true);
  assert.equal(comparison.fixed_order.peak_intermediate_rows, 8);
  assert.equal(comparison.estimated_order.peak_intermediate_rows, 1);
  assert.equal(comparison.perturbed_order.peak_intermediate_rows, 8);
  assert.equal(comparison.fixed_order.adapter_query_count, comparison.estimated_order.adapter_query_count);
  assert.equal(comparison.estimated_order.adapter_query_count, comparison.perturbed_order.adapter_query_count);
  assert.equal(comparison.perturbed_typed_result_rows_match, true);
  assert.equal(comparison.estimates_are_exact_for_synthetic_unfiltered_scans, true);
  assert.match(html, /Join-order sensitivity/);
  const optimized = demo.scenarios.find((scenario) => scenario.id === "join_order_estimated");
  const planDecision = optimized.trace.find((event) => event.event_type === "plan_decision");
  assert.ok(planDecision);
  const selectionSteps = planDecision.candidate_selection_by_step;
  assert.equal(selectionSteps[0].candidates.length, 3);
  const selectedCandidates = selectionSteps.map((step) => step.candidates.find((candidate) => candidate.selected));
  assert.ok(selectedCandidates.every(Boolean));
  assert.deepEqual(selectedCandidates.map((candidate) => candidate.atom_key), planDecision.atom_order);
  assert.deepEqual(selectedCandidates.map((candidate) => candidate.relation_id), planDecision.relation_order);
  const perturbed = demo.scenarios.find((scenario) => scenario.id === "join_order_perturbed");
  assert.ok(perturbed.trace.some((event) => event.event_type === "plan_decision"));
  assert.match(html, /Distinct counts and fan-out/);
  assert.equal(demo.fanout_comparison.cardinality_only.peak_intermediate_rows, 16);
  assert.equal(demo.fanout_comparison.distinct_count.peak_intermediate_rows, 4);
  assert.equal(demo.fanout_comparison.same_typed_result_rows, true);
  assert.equal(demo.fanout_comparison.disjoint_domain_check.estimated_join_rows, 2);
  assert.equal(demo.fanout_comparison.disjoint_domain_check.ndv_only_estimated_join_rows, 2);
  assert.equal(demo.fanout_comparison.disjoint_domain_check.frequency_estimated_join_rows, 0);
  assert.equal(demo.fanout_comparison.disjoint_domain_check.observed_join_rows, 0);
  assert.equal(demo.fanout_comparison.disjoint_domain_check.execution_state, "complete");
  const distinct = demo.scenarios.find((scenario) => scenario.id === "fanout_distinct_counts");
  assert.ok(distinct.trace.some((event) => event.event_type === "plan_decision"));
  assert.match(html, /Bounded estimates after joins/);
  const consistency = demo.distinct_count_consistency;
  assert.equal(consistency.distinct_counts_never_exceed_estimated_rows, true);
  assert.equal(consistency.after_cap_b_x_distinct_count, 1);
  assert.equal(consistency.same_typed_result_rows, true);
  assert.equal(consistency.fixed_plan.final_row_count, 3);
  assert.equal(consistency.planned.final_row_count, 3);
  const capped = demo.scenarios.find((scenario) => scenario.id === "distinct_count_cap_planned");
  const planning = capped.trace.find((event) => event.event_type === "plan_decision");
  assert.equal(planning.distinct_count_propagation_rule, "cap known variable counts at estimated intermediate rows");
  assert.equal(planning.estimated_distinct_counts_by_atom_step[1].distinct_counts.x, 1);
  assert.match(html, /Same scan counts, different skew/);
  const skew = demo.skew_estimate_comparison;
  assert.equal(skew.same_scan_statistics, true);
  assert.deepEqual(skew.cases.map((item) => item.ndv_only_estimated_join_rows), [8, 8, 8]);
  assert.deepEqual(skew.cases.map((item) => item.frequency_estimated_join_rows), [8, 10, 6]);
  assert.deepEqual(skew.cases.map((item) => item.observed_join_rows), [8, 10, 6]);
  assert.ok(skew.cases.every((item) => item.execution_state === "complete" && item.trace_validation_errors.length === 0));
  const disjoint = demo.scenarios.find((scenario) => scenario.id === "domain_overlap_mismatch");
  assert.ok(disjoint.trace.some((event) => event.event_type === "branch_merge"));
  const disjointPlan = disjoint.trace.find((event) => event.event_type === "plan_decision");
  assert.equal(disjointPlan.frequency_estimates_by_atom_step.at(-1).estimated_rows, 0);
  assert.equal(disjoint.trace_validation_errors.length, 0);
  assert.match(html, /Frequency summary fallback boundaries/);
  const fallback = demo.frequency_fallback_comparison;
  assert.deepEqual(fallback.cases.map((item) => item.estimate_mode), ["distinct_count_uniform", "distinct_count_uniform"]);
  assert.deepEqual(fallback.cases.map((item) => item.ndv_only_estimated_join_rows), [68, 1]);
  assert.deepEqual(fallback.cases.map((item) => item.frequency_estimated_join_rows), [68, 1]);
  assert.deepEqual(fallback.cases.map((item) => item.observed_join_rows), [67, 0]);
  assert.ok(fallback.cases.every((item) => item.execution_state === "complete" && item.trace_validation_errors.length === 0));
  for (const scenario of demo.scenarios.filter((item) => item.id.startsWith("frequency_fallback_"))) {
    const planning = scenario.trace.find((event) => event.event_type === "plan_decision");
    assert.equal(planning.frequency_estimates_by_atom_step.at(-1).mode, "distinct_count_uniform");
  }
  assert.match(html, /Histogram propagation across cartesian steps/);
  const cartesian = demo.cartesian_frequency_comparison;
  assert.deepEqual(cartesian.cases.map((item) => item.estimate_modes), [
    ["typed_value_frequency", "cartesian_product", "typed_value_frequency"],
    ["typed_value_frequency", "zero_input_rows", "zero_input_rows"],
  ]);
  assert.deepEqual(cartesian.cases.map((item) => item.estimated_rows_by_step), [[2, 6, 8], [0, 0, 0]]);
  assert.deepEqual(cartesian.cases.map((item) => item.observed_final_rows), [8, 0]);
  assert.ok(cartesian.cases.every((item) => item.typed_binding_rows_match_original && item.trace_validation_errors.length === 0));
});

test("the indexed join matches a nested reference with compact exact trace evidence", () => {
  const comparison = demo.join_algorithm_comparison;
  assert.equal(comparison.reference_nested_loop_candidate_checks, 128 * 128);
  assert.equal(comparison.hash_left_key_probes, 128);
  assert.equal(comparison.hash_bucket_pairs, 0);
  assert.equal(comparison.reference_nested_loop_matches, 0);
  assert.equal(comparison.hash_matches, 0);
  assert.equal(comparison.same_pair_sequence, true);
  assert.equal(comparison.candidate_pairs_eliminated, 128 * 128);
  assert.equal(comparison.partition_count, 256);
  assert.equal(comparison.pairwise_rejection_records, 0);
  assert.equal(comparison.wall_clock_benchmark, false);
  const scenario = demo.scenarios.find((item) => item.id === "join_hash_disjoint");
  const merge = scenario.trace.find((event) => event.event_type === "branch_merge");
  assert.equal(merge.elimination_evidence.schema, "relational-join-evidence.v1");
  assert.equal(merge.elimination_evidence.candidate_pair_count, 128 * 128);
  assert.equal(merge.elimination_evidence.eliminated_pair_count, 128 * 128);
  assert.match(html, /Indexed join and trace size/);
  assert.match(moduleSource, /Inspect relational-plan\.v1 JSON/);
});

test("atom-keyed estimates distinguish repeated predicates without changing answers", () => {
  const comparison = demo.repeated_predicate_comparison;
  assert.equal(comparison.relation_id, "rel.edge");
  assert.notEqual(comparison.broad_atom_key, comparison.selective_atom_key);
  assert.equal(comparison.row_count_hints_by_atom[comparison.broad_atom_key], 9);
  assert.equal(comparison.row_count_hints_by_atom[comparison.selective_atom_key], 1);
  assert.equal(comparison.frequency_value_counts_by_atom[comparison.broad_atom_key], 9);
  assert.equal(comparison.frequency_value_counts_by_atom[comparison.selective_atom_key], 1);
  assert.equal(comparison.frequency_estimate_mode, "typed_value_frequency");
  assert.equal(comparison.frequency_estimated_join_rows, 1);
  assert.deepEqual(comparison.relation_only_atom_order, [comparison.broad_atom_key, comparison.selective_atom_key]);
  assert.deepEqual(comparison.atom_specific_atom_order, [comparison.selective_atom_key, comparison.broad_atom_key]);
  assert.deepEqual(comparison.relation_only_query_row_counts, [9, 1]);
  assert.deepEqual(comparison.atom_specific_query_row_counts, [1, 9]);
  assert.equal(comparison.relation_only_hash_key_probes, 9);
  assert.equal(comparison.atom_specific_hash_key_probes, 1);
  assert.equal(comparison.same_typed_result_rows, true);
  assert.equal(comparison.same_emitted_ids, true);
  assert.equal(comparison.relation_only_adapter_queries, 2);
  assert.equal(comparison.atom_specific_adapter_queries, 2);
  const scenario = demo.scenarios.find((item) => item.id === "repeated_predicate_atom_hints");
  const decision = scenario.trace.find((event) => event.event_type === "plan_decision");
  assert.deepEqual(decision.atom_order, comparison.atom_specific_atom_order);
  const frequency = decision.frequency_estimates_by_atom_step.at(-1);
  assert.equal(frequency.left_frequency_value_count, 1);
  assert.equal(frequency.candidate_frequency_value_count, 9);
  assert.match(html, /Repeated predicate, distinct atoms/);
});
