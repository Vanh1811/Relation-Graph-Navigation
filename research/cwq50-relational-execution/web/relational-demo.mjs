const status = document.querySelector("#demo-status");
const error = document.querySelector("#demo-error");
const scenarioGrid = document.querySelector("#scenario-grid");
const comparisonRoot = document.querySelector("#comparison");
const joinOrderRoot = document.querySelector("#join-order-comparison");
const repeatedPredicateRoot = document.querySelector("#repeated-predicate-comparison");
const fanoutRoot = document.querySelector("#fanout-comparison");
const distinctCountConsistencyRoot = document.querySelector("#distinct-count-consistency");
const skewEstimateRoot = document.querySelector("#skew-estimate-comparison");
const frequencyFallbackRoot = document.querySelector("#frequency-fallback-comparison");
const cartesianFrequencyRoot = document.querySelector("#cartesian-frequency-comparison");
const joinAlgorithmRoot = document.querySelector("#join-algorithm-comparison");

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function stat(value, label) {
  const item = element("div", "stat");
  item.append(element("strong", "", String(value)), element("span", "", label));
  return item;
}

function renderScenario(scenario) {
  const card = element("article", "scenario-card");
  const top = element("div", "scenario-top");
  top.append(
    element("h3", "", scenario.id.replaceAll("_", " ")),
    element("span", `state-pill state-${scenario.state}`, scenario.state),
  );
  card.append(top, element("p", "", scenario.description));

  const stats = element("div", "stat-row");
  stats.append(
    stat(scenario.binding_row_count, "joined rows"),
    stat(scenario.observed_ids.length, "observed IDs"),
    stat(scenario.emitted_ids.length, "emitted IDs"),
  );
  card.append(stats);

  const observed = element("p", "id-list", `Observed: ${scenario.observed_ids.join(", ") || "none"}`);
  const emitted = element("p", "id-list", `Emitted: ${scenario.emitted_ids.join(", ") || "none"}`);
  card.append(observed, emitted);

  const planDetails = element("details");
  planDetails.append(element("summary", "", "Inspect relational-plan.v1 JSON"));
  planDetails.append(element("pre", "", JSON.stringify(scenario.plan_json, null, 2)));
  card.append(planDetails);

  const details = element("details");
  details.append(element("summary", "", `Inspect ${scenario.trace.length} trace events`));
  details.append(element("pre", "", JSON.stringify(scenario.trace, null, 2)));
  card.append(details);
  scenarioGrid.append(card);
}

function renderComparison(comparison) {
  const left = comparison.fixture.left_value;
  const right = comparison.fixture.right_value;
  const literalPair = element("div", "literal-pair");
  const leftCard = element("div", "literal-value");
  leftCard.append(
    element("strong", "", "Measured value"),
    element("code", "", `${left.value} · ${left.datatype}`),
  );
  const rightCard = element("div", "literal-value");
  rightCard.append(
    element("strong", "", "Declared value"),
    element("code", "", `${right.value} · ${right.datatype}`),
  );
  literalPair.append(leftCard, rightCard);

  const outcomes = element("div", "comparison-results");
  const typed = element("div", "result-panel typed");
  typed.append(
    element("strong", "", "Typed executor"),
    element("p", "", `${comparison.typed_executor.matching_binding_rows} matching rows · ${comparison.typed_executor.eliminated_pairs} pair rejected · no emitted entity`),
  );
  const lexical = element("div", "result-panel lexical");
  lexical.append(
    element("strong", "", "Lexical-only comparison"),
    element("p", "", `${comparison.lexical_only_comparison.matching_row_pairs} pair matches · candidate ${comparison.lexical_only_comparison.candidate_ids.join(", ") || "none"}`),
  );
  outcomes.append(typed, lexical);

  comparisonRoot.append(
    literalPair,
    outcomes,
    element("p", "comparison-note", `${comparison.interpretation} The lexical-only comparison is intentionally weaker and exists only to make the identity rule visible.`),
  );
}

function renderJoinOrder(comparison) {
  const orders = element("div", "literal-pair");
  const fixedOrder = element("div", "literal-value");
  fixedOrder.append(
    element("strong", "", "Original order"),
    element("code", "", comparison.fixed_relation_order.join(" → ")),
  );
  const plannedOrder = element("div", "literal-value");
  plannedOrder.append(
    element("strong", "", "Estimated order"),
    element("code", "", comparison.estimated_relation_order.join(" → ")),
  );
  const perturbedOrder = element("div", "literal-value");
  perturbedOrder.append(
    element("strong", "", "Inflated gamma hint"),
    element("code", "", comparison.perturbed_relation_order.join(" → ")),
  );
  orders.append(fixedOrder, plannedOrder, perturbedOrder);

  const metrics = element("div", "comparison-results");
  for (const [label, result, className] of [
    ["Fixed plan", comparison.fixed_order, "lexical"],
    ["Reordered plan", comparison.estimated_order, "typed"],
    ["Perturbed hint", comparison.perturbed_order, "lexical"],
  ]) {
    const panel = element("div", `result-panel ${className}`);
    panel.append(
      element("strong", "", label),
      element("p", "", `${result.peak_intermediate_rows} peak intermediate rows · ${result.final_row_count} final rows · ${result.adapter_query_count} adapter queries · emitted ${result.emitted_ids.join(", ") || "none"}`),
    );
    metrics.append(panel);
  }
  const estimates = Object.entries(comparison.estimated_rows_by_relation)
    .map(([relation, rows]) => `${relation}: ${rows}`)
    .join(" · ");
  const perturbedEstimates = Object.entries(comparison.perturbed_rows_by_relation)
    .map(([relation, rows]) => `${relation}: ${rows}`)
    .join(" · ");
  const bindingSteps = comparison.shared_variables_by_step
    .map((step) => `${step.relation_id} on ${step.shared_variables.join(", ") || "seed"}`)
    .join(" → ");
  joinOrderRoot.append(
    orders,
    metrics,
    element("p", "comparison-note", `Exact fixture counts: ${estimates}. Perturbed counts: ${perturbedEstimates}. Binding steps: ${bindingSteps}. Typed results match across runs: ${comparison.same_typed_result_rows && comparison.perturbed_typed_result_rows_match ? "yes" : "no"}. ${comparison.interpretation}`),
  );
}

function renderRepeatedPredicate(comparison) {
  const orderLabel = (keys) => keys.map((key) => comparison.atom_labels[key] ?? key.slice(0, 12)).join(" → ");
  const panels = element("div", "comparison-results");
  for (const [label, order, queryRows, probes, className] of [
    ["Relation-ID hint", comparison.relation_only_atom_order, comparison.relation_only_query_row_counts, comparison.relation_only_hash_key_probes, "lexical"],
    ["Atom-specific hints", comparison.atom_specific_atom_order, comparison.atom_specific_query_row_counts, comparison.atom_specific_hash_key_probes, "typed"],
  ]) {
    const panel = element("div", `result-panel ${className}`);
    panel.append(
      element("strong", "", label),
      element("p", "", `${orderLabel(order)} · query rows ${queryRows.join(" → ")} · left-key probes ${probes}`),
    );
    panels.append(panel);
  }
  repeatedPredicateRoot.append(
    panels,
    element("p", "comparison-note", `Both atoms use ${comparison.relation_id}, but the forward variable scan has ${comparison.row_count_hints_by_atom[comparison.broad_atom_key]} rows and the reverse constant filter has ${comparison.row_count_hints_by_atom[comparison.selective_atom_key]}. The atom-specific plan places the narrower atom first. Both executions use ${comparison.relation_only_adapter_queries} adapter calls and produce the same typed rows and answers.`),
    element("p", "comparison-note", `Typed frequency summaries also remain separate by atom fingerprint: ${comparison.frequency_value_counts_by_atom[comparison.broad_atom_key]} values for the forward scan and ${comparison.frequency_value_counts_by_atom[comparison.selective_atom_key]} for the reverse filter. The trace estimates ${comparison.frequency_estimated_join_rows} joined rows in ${comparison.frequency_estimate_mode} mode; summary digests retain provenance without key values.`),
    element("p", "comparison-note", "This fixture demonstrates estimate identity and execution order. It does not claim fewer backend scans, lower wall-clock time, or latency savings."),
  );
}

function renderFanout(comparison) {
  const orders = element("div", "literal-pair");
  const cardinalityOrder = element("div", "literal-value");
  cardinalityOrder.append(
    element("strong", "", "Row-count-only order"),
    element("code", "", comparison.cardinality_only_order.join(" → ")),
  );
  const distinctOrder = element("div", "literal-value");
  distinctOrder.append(
    element("strong", "", "Distinct-count order"),
    element("code", "", comparison.distinct_count_order.join(" → ")),
  );
  orders.append(cardinalityOrder, distinctOrder);

  const metrics = element("div", "comparison-results");
  for (const [label, result, className] of [
    ["Row-count-only", comparison.cardinality_only, "lexical"],
    ["With distinct counts", comparison.distinct_count, "typed"],
  ]) {
    const panel = element("div", `result-panel ${className}`);
    panel.append(
      element("strong", "", label),
      element("p", "", `${result.peak_intermediate_rows} peak intermediate rows · ${result.final_row_count} final rows · ${result.adapter_query_count} adapter queries · emitted ${result.emitted_ids.join(", ") || "none"}`),
    );
    metrics.append(panel);
  }
  const rowCounts = Object.entries(comparison.row_counts)
    .map(([relation, count]) => `${relation}: ${count}`)
    .join(" · ");
  const distinctCounts = Object.entries(comparison.distinct_counts_by_relation_variable)
    .map(([relation, values]) => `${relation}: ${Object.entries(values).map(([variable, count]) => `${variable}=${count}`).join(", ")}`)
    .join(" · ");
  const estimatedSteps = comparison.distinct_count_estimated_intermediate_rows
    .map((step) => `${step.relation_id}: ${step.estimated_rows}`)
    .join(" → ");
  fanoutRoot.append(
    orders,
    metrics,
    element("p", "comparison-note", `Each relation has these rows: ${rowCounts}. Variable distinct counts: ${distinctCounts}. Estimated intermediate rows: ${estimatedSteps}. Typed result rows match: ${comparison.same_typed_result_rows ? "yes" : "no"}. This triangle view compares row and distinct-count ordering; its NDV estimate assumes uniform independent values.`),
    element("p", "comparison-note", `Disjoint-domain check: NDV estimate ${comparison.disjoint_domain_check.ndv_only_estimated_join_rows} · typed-frequency estimate ${comparison.disjoint_domain_check.frequency_estimated_join_rows} · observed ${comparison.disjoint_domain_check.observed_join_rows}. Complete per-variable summaries capture this single-key overlap exactly in the fixture; execution is complete and emits no IDs.`),
  );
}

function renderDistinctCountConsistency(comparison) {
  const stats = element("div", "stat-row");
  stats.append(
    stat(comparison.distinct_counts_never_exceed_estimated_rows ? "yes" : "no", "NDV bounds hold at every step"),
    stat(comparison.fixed_plan.peak_merge_rows, "original peak merge rows"),
    stat(comparison.planned.peak_merge_rows, "planned peak merge rows"),
    stat(comparison.planned.adapter_query_count, "planned adapter queries"),
  );
  const steps = comparison.estimated_steps.map((step) => {
    const counts = Object.entries(step.distinct_counts)
      .map(([variable, count]) => `${variable}=${count}`)
      .join(", ");
    return `${step.relation_id}: estimated rows ${step.estimated_rows}; distinct counts ${counts}`;
  }).join(" → ");
  distinctCountConsistencyRoot.append(
    stats,
    element("p", "comparison-note", `Planned order: ${comparison.relation_order.join(" → ")}. Per-step estimates: ${steps}. After rel.cap_b, x has an estimated distinct count of ${comparison.after_cap_b_x_distinct_count}.`),
    element("p", "comparison-note", `Original and planned typed binding rows match: ${comparison.same_typed_result_rows ? "yes" : "no"}; both return ${comparison.planned.final_row_count} rows using ${comparison.planned.adapter_query_count} adapter queries. ${comparison.claim_boundary}.`),
  );
}

function renderSkewEstimate(comparison) {
  const panels = element("div", "comparison-results");
  for (const item of comparison.cases) {
    const panel = element("div", "result-panel lexical");
    const ndv = Object.values(item.scan_distinct_counts).map((counts) => counts.y);
    panel.append(
      element("strong", "", item.id.replaceAll("_", " ")),
      element("p", "", `NDV estimate ${item.ndv_only_estimated_join_rows} · frequency estimate ${item.frequency_estimated_join_rows} · observed ${item.observed_join_rows} · shared-key NDV ${ndv.join(" / ")}`),
    );
    panels.append(panel);
  }
  skewEstimateRoot.append(
    panels,
    element("p", "comparison-note", `All three cases have identical per-atom row and distinct counts: ${comparison.same_scan_statistics ? "yes" : "no"}. Complete typed summaries capped at 64 values per variable match these three observed joins; missing or larger summaries fall back to NDV, and multi-variable joint frequencies are unsupported. This does not establish general or production accuracy. ${comparison.claim_boundary}.`),
  );
}

function renderFrequencyFallback(comparison) {
  const panels = element("div", "comparison-results");
  for (const item of comparison.cases) {
    const panel = element("div", "result-panel lexical");
    panel.append(
      element("strong", "", item.id.replaceAll("_", " ")),
      element("p", "", `${item.estimate_mode}: NDV estimate ${item.ndv_only_estimated_join_rows} · frequency estimate ${item.frequency_estimated_join_rows} · observed ${item.observed_join_rows}`),
      element("p", "comparison-note", item.summary_boundary),
    );
    panels.append(panel);
  }
  const overCap = comparison.cases.find((item) => item.id === "over_cap_skew");
  frequencyFallbackRoot.append(
    panels,
    element("p", "comparison-note", `${comparison.claim_boundary}. The over-cap case misses by ${Math.abs(overCap.frequency_estimated_join_rows - overCap.observed_join_rows)} row (${overCap.frequency_estimated_join_rows} estimated, ${overCap.observed_join_rows} observed); multi-variable marginals do not reveal the absent joint key pairs.`),
  );
}

function renderCartesianFrequencyComparison(comparison) {
  const panels = element("div", "comparison-results");
  for (const item of comparison.cases) {
    const panel = element("div", "result-panel typed");
    panel.append(
      element("strong", "", item.id.replaceAll("_", " ")),
      element("p", "", `Modes: ${item.estimate_modes.join(" → ")}`),
      element("p", "", `Estimated rows: ${item.estimated_rows_by_step.join(" → ")} · observed final rows ${item.observed_final_rows} · typed rows match original ${item.typed_binding_rows_match_original ? "yes" : "no"}`),
    );
    panels.append(panel);
  }
  cartesianFrequencyRoot.append(
    panels,
    element("p", "comparison-note", `Known marginals are scaled across a cartesian product in the nonempty fixture. An empty intermediate clears carried histograms, so later joins remain in zero-input mode. ${comparison.claim_boundary}.`),
  );
}

function renderJoinAlgorithm(comparison) {
  const metrics = element("div", "comparison-results");
  for (const [label, value, className] of [
    ["Nested-loop candidate comparisons", comparison.reference_nested_loop_candidate_checks, "lexical"],
    ["Indexed left-key probes", comparison.hash_left_key_probes, "typed"],
    ["Same-key output pairs", comparison.hash_bucket_pairs, "typed"],
    ["Pairwise rejection records", comparison.pairwise_rejection_records, "lexical"],
  ]) {
    const panel = element("div", `result-panel ${className}`);
    panel.append(element("strong", "", label), element("p", "", String(value)));
    metrics.append(panel);
  }
  joinAlgorithmRoot.append(
    metrics,
    element("p", "comparison-note", `The nested-loop reference checks ${comparison.reference_nested_loop_candidate_checks.toLocaleString()} left/right pairs. The indexed executor probes ${comparison.hash_left_key_probes} left keys, visits ${comparison.hash_bucket_pairs} same-key pairs, and records ${comparison.candidate_pairs_eliminated.toLocaleString()} rejected pairs through ${comparison.partition_count} exact key partitions. The nested reference and indexed executor produce the same pair sequence: ${comparison.same_pair_sequence ? "yes" : "no"}.`),
    element("p", "comparison-note", "This is a deterministic operation-count fixture, not a wall-clock or production benchmark. Inspect the join_hash_disjoint scenario for complete input rows and cwq50.trace.v1 evidence."),
  );
}

try {
  const response = await fetch("./relational-demo.json", { cache: "no-store" });
  if (!response.ok) throw new Error(`Demo data returned HTTP ${response.status}`);
  const demo = await response.json();
  if (demo.schema !== "relational-demo.v1" || demo.synthetic !== true) {
    throw new Error("Demo data is missing its synthetic schema marker");
  }
  renderComparison(demo.controlled_comparison);
  renderJoinOrder(demo.join_order_comparison);
  renderRepeatedPredicate(demo.repeated_predicate_comparison);
  renderFanout(demo.fanout_comparison);
  renderDistinctCountConsistency(demo.distinct_count_consistency);
  renderSkewEstimate(demo.skew_estimate_comparison);
  renderFrequencyFallback(demo.frequency_fallback_comparison);
  renderCartesianFrequencyComparison(demo.cartesian_frequency_comparison);
  renderJoinAlgorithm(demo.join_algorithm_comparison);
  for (const scenario of demo.scenarios) renderScenario(scenario);
  status.textContent = `${demo.scenarios.length} synthetic scenarios loaded · ${demo.trace_schema_version}`;
} catch (cause) {
  status.textContent = "Synthetic demo data could not be loaded.";
  error.hidden = false;
  error.textContent = cause instanceof Error ? cause.message : String(cause);
}
