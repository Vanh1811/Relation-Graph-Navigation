const requiredRequestKeys = ["openai", "graph", "sparql"];

export function summarizeIntegration(record) {
  if (!record || record.schema !== "cor-relational-integration.v2") {
    throw new TypeError("Unsupported CoR integration record");
  }
  const before = record.path_candidates?.count;
  const after = record.constrained_execution?.count;
  if (!Number.isInteger(before) || !Number.isInteger(after) || before < after || after < 0) {
    throw new TypeError("Candidate counts do not describe a valid constraint subset");
  }
  const pathIds = record.path_candidates.ids;
  const constrainedIds = record.constrained_execution.ids;
  const corIds = (record.cor_answer?.results ?? []).map((item) => item.id).filter(Boolean);
  if (
    !Array.isArray(pathIds) || pathIds.length !== before ||
    !Array.isArray(constrainedIds) || constrainedIds.length !== after ||
    JSON.stringify(corIds) !== JSON.stringify(constrainedIds) ||
    constrainedIds.some((entityId) => !pathIds.includes(entityId))
  ) {
    throw new TypeError("CoR output must match the complete constrained executor subset");
  }
  if (!Array.isArray(record.trace) || !record.trace.length || record.trace_validation_errors?.length) {
    throw new TypeError("A complete validated execution trace is required");
  }
  const mockSparql = record.mock_sparql_adapter_integration;
  if (mockSparql) {
    const noSnapshot = mockSparql.no_snapshot_control;
    const multiHop = mockSparql.multi_hop_controls;
    const twoHop = multiHop?.two_hop;
    const threeHop = multiHop?.three_hop;
    const completeness = mockSparql.completeness_controls;
    const truncatedPath = completeness?.truncated_path;
    const truncatedConstraints = completeness?.truncated_terminal_constraints;
    const valuesFilteredConstraints = completeness?.values_filtered_terminal_constraints;
    const mockAnswerIds = (mockSparql.cor_answer_results ?? []).map((item) => item.id).filter(Boolean);
    const validTraceHistory = (history, counts, terminalIndex = counts.length - 1, terminalSeedReused = true) =>
      Array.isArray(history) && history.length === counts.length && history.every((item, index) =>
        item.query_count === counts[index] &&
        item.terminal_constraints_applied === (index === terminalIndex) &&
        item.path_seed_reused === (index === terminalIndex && terminalSeedReused) &&
        Array.isArray(item.trace) &&
        item.trace.filter((event) => event.event_type === "query_completed").length === counts[index] &&
        Array.isArray(item.trace_validation_errors) && item.trace_validation_errors.length === 0
      );
    if (
      mockSparql.execution_source !== "injected_sparql_json_transport" ||
      mockSparql.snapshot_token_source !== "typed synthetic graph content hash" ||
      JSON.stringify(mockSparql.path_candidate_ids) !== JSON.stringify(["m.alice", "m.blair", "m.cara"]) ||
      JSON.stringify(mockSparql.constraint_approved_ids) !== JSON.stringify(["m.alice"]) ||
      mockSparql.cor_answer_action !== "Stop" ||
      JSON.stringify(mockAnswerIds) !== JSON.stringify(mockSparql.constraint_approved_ids) ||
      mockSparql.adapter_query_count !== 3 ||
      JSON.stringify(mockSparql.query_calls_by_cor_execution) !== JSON.stringify([1, 2]) ||
      mockSparql.path_seed_reused !== true || mockSparql.snapshot_consistent !== true ||
      !Array.isArray(mockSparql.trace_validation_errors) ||
      mockSparql.trace_validation_errors.some((errors) => !Array.isArray(errors) || errors.length) ||
      !validTraceHistory(mockSparql.execution_history, [1, 2]) ||
      JSON.stringify(noSnapshot.path_candidate_ids) !== JSON.stringify(["m.alice", "m.blair", "m.cara"]) ||
      noSnapshot.constraint_state !== "failed" ||
      noSnapshot.cor_answer_action !== "INCOMPLETE_EXECUTION" ||
      (noSnapshot.cor_answer_results ?? []).length !== 0 ||
      noSnapshot.adapter_query_count !== 1 ||
      JSON.stringify(noSnapshot.query_calls_by_cor_execution) !== JSON.stringify([1, 0]) ||
      noSnapshot.path_seed_reused !== false || noSnapshot.snapshot_consistent !== false ||
      noSnapshot.terminal_query_event_count !== 0 ||
      !Array.isArray(noSnapshot.trace_validation_errors) ||
      noSnapshot.trace_validation_errors.some((errors) => !Array.isArray(errors) || errors.length) ||
      !validTraceHistory(noSnapshot.execution_history, [1, 0], 1, false) ||
      JSON.stringify(twoHop?.constraint_approved_ids) !== JSON.stringify(["m.manager1"]) ||
      JSON.stringify((twoHop?.cor_answer_results ?? []).map((item) => item.id)) !== JSON.stringify(["m.manager1"]) ||
      JSON.stringify(twoHop?.query_calls_by_cor_execution) !== JSON.stringify([1, 2, 2]) ||
      twoHop?.adapter_query_count !== 5 ||
      !twoHop?.directions?.includes("rel.employer:reverse") ||
      !twoHop?.directions?.includes("rel.manager:forward") ||
      !validTraceHistory(twoHop?.execution_history, [1, 2, 2]) ||
      JSON.stringify(threeHop?.constraint_approved_ids) !== JSON.stringify(["m.city1"]) ||
      JSON.stringify((threeHop?.cor_answer_results ?? []).map((item) => item.id)) !== JSON.stringify(["m.city1"]) ||
      JSON.stringify(threeHop?.query_calls_by_cor_execution) !== JSON.stringify([1, 2, 3, 2]) ||
      threeHop?.adapter_query_count !== 8 ||
      !threeHop?.directions?.includes("rel.employer:reverse") ||
      !threeHop?.directions?.includes("rel.manager:forward") ||
      !threeHop?.directions?.includes("rel.located_in:forward") ||
      !validTraceHistory(threeHop?.execution_history, [1, 2, 3, 2]) ||
      truncatedPath?.execution_state !== "truncated" ||
      truncatedPath?.cor_answer_action !== "INCOMPLETE_EXECUTION" ||
      (truncatedPath?.cor_answer_results ?? []).length !== 0 ||
      truncatedPath?.reasoning_calls !== 0 ||
      truncatedPath?.direct_generation_fallback_calls !== 0 ||
      JSON.stringify(truncatedPath?.query_calls_by_cor_execution) !== JSON.stringify([1]) ||
      !validTraceHistory(truncatedPath?.execution_history, [1], -1, false) ||
      truncatedConstraints?.path_state !== "complete" ||
      truncatedConstraints?.binding_pushdown_enabled !== false ||
      truncatedConstraints?.execution_state !== "truncated" ||
      truncatedConstraints?.cor_answer_action !== "INCOMPLETE_EXECUTION" ||
      (truncatedConstraints?.cor_answer_results ?? []).length !== 0 ||
      truncatedConstraints?.reasoning_calls !== 1 ||
      truncatedConstraints?.direct_generation_fallback_calls !== 0 ||
      JSON.stringify(truncatedConstraints?.query_calls_by_cor_execution) !== JSON.stringify([1, 1]) ||
      !validTraceHistory(truncatedConstraints?.execution_history, [1, 1]) ||
      valuesFilteredConstraints?.path_state !== "complete" ||
      valuesFilteredConstraints?.binding_pushdown_enabled !== true ||
      valuesFilteredConstraints?.execution_state !== "complete" ||
      valuesFilteredConstraints?.cor_answer_action !== "Stop" ||
      JSON.stringify((valuesFilteredConstraints?.cor_answer_results ?? []).map((item) => item.id)) !== JSON.stringify(["m.alice"]) ||
      valuesFilteredConstraints?.direct_generation_fallback_calls !== 0 ||
      JSON.stringify(valuesFilteredConstraints?.query_calls_by_cor_execution) !== JSON.stringify([1, 1]) ||
      truncatedConstraints.transport_response_row_count <= valuesFilteredConstraints.transport_response_row_count ||
      valuesFilteredConstraints?.binding_pushdown_events?.length !== 1 ||
      valuesFilteredConstraints.binding_pushdown_events[0]?.applied !== true ||
      !validTraceHistory(valuesFilteredConstraints?.execution_history, [1, 1])
    ) {
      throw new TypeError("Mock SPARQL CoR execution or missing-snapshot suppression evidence is inconsistent");
    }
  }
  const history = record.execution_history;
  if (
    !Array.isArray(history) || history.length !== 2 ||
    history[0]?.terminal_constraints_applied !== false ||
    history[1]?.terminal_constraints_applied !== true ||
    history.some((item) => !Array.isArray(item.trace) || !item.trace.length) ||
    history.some((item) => !Array.isArray(item.trace_validation_errors) || item.trace_validation_errors.length) ||
    record.adapter_query_count !== 3 ||
    history[1]?.path_seed_reused !== true
  ) {
    throw new TypeError("The CoR path and terminal-constraint execution history is incomplete");
  }
  const singleHop = record.two_hop_query_cost_comparison?.single_hop;
  const queryComparison = record.two_hop_query_cost_comparison;
  const deferredQueries = queryComparison?.deferred_terminal_only;
  const eagerQueries = queryComparison?.eager_constraints_on_each_prefix;
  if (
    !singleHop || singleHop.terminal_only_query_calls_total !== 3 ||
    singleHop.eager_query_calls_total !== 4 || singleHop.query_calls_avoided !== 1 ||
    !Array.isArray(deferredQueries?.query_calls_by_cor_execution) ||
    deferredQueries.query_calls_by_cor_execution.join(",") !== "1,2,2" ||
    deferredQueries.query_calls_total !== 5 || deferredQueries.terminal_constraint_executions !== 1 ||
    !Array.isArray(eagerQueries?.query_calls_by_prefix) || eagerQueries.query_calls_by_prefix.join(",") !== "4,6" ||
    eagerQueries.query_calls_total !== 10 ||
    JSON.stringify(deferredQueries.answer_ids) !== JSON.stringify(eagerQueries.answer_ids) ||
    queryComparison.query_calls_avoided !== 5
  ) {
    throw new TypeError("Synthetic query-count comparison is inconsistent or changes the answer IDs");
  }
  const snapshot = record.snapshot_mismatch_control;
  const mainSnapshot = record.snapshot_consistency;
  if (
    mainSnapshot?.status !== "consistent" ||
    JSON.stringify(mainSnapshot.reasoner_path_ids) !== JSON.stringify(mainSnapshot.terminal_path_ids)
  ) {
    throw new TypeError("The main terminal execution must confirm the path IDs seen by the reasoner");
  }
  if (
    !snapshot || snapshot.execution_state !== "inconsistent_snapshot" ||
    snapshot.cor_answer_action !== "INCOMPLETE_EXECUTION" ||
    !Array.isArray(snapshot.reasoner_path_ids) || !snapshot.reasoner_path_ids.length ||
    !Array.isArray(snapshot.terminal_seed_path_ids) ||
    JSON.stringify(snapshot.terminal_seed_path_ids) !== JSON.stringify(snapshot.reasoner_path_ids) ||
    !Array.isArray(snapshot.terminal_query_calls_by_execution) ||
    snapshot.terminal_query_calls_by_execution.join(",") !== "1,0" ||
    JSON.stringify(snapshot.path_seed_reused_by_execution) !== JSON.stringify([false, false]) ||
    !Array.isArray(snapshot.cor_answer_results) || snapshot.cor_answer_results.length ||
    snapshot.direct_generation_fallback_calls !== 0 ||
    !Array.isArray(snapshot.trace_validation_errors) ||
    snapshot.trace_validation_errors.some((errors) => !Array.isArray(errors) || errors.length) ||
    snapshot.snapshot_consistency?.status !== "mismatch" ||
    JSON.stringify(snapshot.snapshot_consistency.reasoner_path_ids) !== JSON.stringify(snapshot.reasoner_path_ids) ||
    JSON.stringify(snapshot.snapshot_consistency.terminal_path_ids) !== JSON.stringify(snapshot.terminal_seed_path_ids) ||
    snapshot.snapshot_consistency.path_seed_snapshot_sha256 === snapshot.snapshot_consistency.terminal_snapshot_sha256
  ) {
    throw new TypeError("A changed terminal path snapshot must suppress the CoR answer");
  }
  const threeHop = record.three_hop_query_cost_comparison;
  const threeHopDeferred = threeHop?.terminal_only;
  const threeHopEager = threeHop?.eager_constraints_at_each_prefix;
  if (
    !Array.isArray(threeHopDeferred?.query_calls_by_cor_execution) ||
    threeHopDeferred.query_calls_by_cor_execution.join(",") !== "1,2,3,2" ||
    threeHopDeferred.query_calls_total !== 8 ||
    !Array.isArray(threeHopEager?.query_calls_by_prefix) || threeHopEager.query_calls_by_prefix.join(",") !== "4,6,8" ||
    threeHopEager.query_calls_total !== 18 || threeHop.query_calls_avoided !== 10 ||
    JSON.stringify(threeHopDeferred.answer_ids) !== JSON.stringify(threeHopEager.answer_ids) ||
    threeHopDeferred.answer_ids.join(",") !== "m.city1" ||
    !Array.isArray(threeHop.execution_history) || threeHop.execution_history.length !== 4 ||
    threeHop.execution_history.some((item, index) =>
      item.terminal_constraints_applied !== (index === 3) ||
      item.path_seed_reused !== (index === 3) ||
      !Array.isArray(item.trace_validation_errors) || item.trace_validation_errors.length ||
      item.trace.filter((event) => event.event_type === "query_completed").length !== [1, 2, 3, 2][index]
    )
  ) {
    throw new TypeError("Three-hop query comparison or per-prefix execution evidence is inconsistent");
  }
  const incomplete = record.incomplete_control;
  if (
    incomplete?.execution_state !== "truncated" ||
    !Array.isArray(incomplete.observed_candidate_ids) ||
    !Array.isArray(incomplete.emitted_ids) || incomplete.emitted_ids.length !== 0 ||
    !Array.isArray(incomplete.cor_answer_results) || incomplete.cor_answer_results.length !== 0 ||
    incomplete.cor_answer_action !== "INCOMPLETE_EXECUTION" ||
    incomplete.direct_generation_fallback_calls !== 0 ||
    !Array.isArray(incomplete.trace) || !incomplete.trace.length ||
    incomplete.trace_validation_errors?.length
  ) {
    throw new TypeError("Truncated execution must retain observations while emitting no answers");
  }
  const terminalConstraint = record.terminal_constraint_incomplete_control;
  if (
    terminalConstraint?.path_state !== "complete" ||
    terminalConstraint?.execution_state !== "truncated" ||
    !Array.isArray(terminalConstraint.observed_candidate_ids) ||
    !Array.isArray(terminalConstraint.emitted_ids) || terminalConstraint.emitted_ids.length !== 0 ||
    terminalConstraint.cor_answer_action !== "INCOMPLETE_EXECUTION" ||
    !Array.isArray(terminalConstraint.cor_answer_results) || terminalConstraint.cor_answer_results.length !== 0 ||
    !Number.isInteger(terminalConstraint.reasoning_calls) || terminalConstraint.reasoning_calls < 1 ||
    terminalConstraint.direct_generation_fallback_calls !== 0 ||
    !Array.isArray(terminalConstraint.trace) || !terminalConstraint.trace.length ||
    terminalConstraint.trace_validation_errors?.length
  ) {
    throw new TypeError("Incomplete terminal constraints must suppress CoR answers after a complete path");
  }
  const selection = record.reasoner_selection_control;
  const selectionResultIds = (selection?.cor_answer_results ?? []).map((item) => item.id).filter(Boolean);
  if (
    selection?.cor_answer_action !== "Stop" ||
    !Array.isArray(selection.selected_names) ||
    !Array.isArray(selection.path_candidate_ids) ||
    !Array.isArray(selection.constraint_approved_ids) ||
    !Array.isArray(selection.cor_answer_results) ||
    !selectionResultIds.length ||
    JSON.stringify(selectionResultIds) !== JSON.stringify(selection.constraint_approved_ids) ||
    selectionResultIds.some((entityId) => !selection.path_candidate_ids.includes(entityId)) ||
    selection.trace_validation_errors?.length
  ) {
    throw new TypeError("CoR answer selections must remain within complete executor-approved bindings");
  }
  const emptyControl = record.empty_constraint_control;
  if (
    emptyControl?.path_state !== "complete" ||
    emptyControl?.execution_state !== "complete" ||
    !Array.isArray(emptyControl.path_candidate_ids) || !emptyControl.path_candidate_ids.length ||
    !Array.isArray(emptyControl.emitted_ids) || emptyControl.emitted_ids.length !== 0 ||
    emptyControl.cor_answer_action !== "NO_RELATIONAL_ANSWER" ||
    !Array.isArray(emptyControl.cor_answer_results) || emptyControl.cor_answer_results.length !== 0 ||
    emptyControl.direct_generation_fallback_calls !== 0 ||
    emptyControl.trace_validation_errors?.length
  ) {
    throw new TypeError("A complete empty constrained result must stop without direct generation");
  }
  const duplicateNames = record.duplicate_name_control;
  const duplicateResultIds = (duplicateNames?.cor_answer_results ?? []).map((item) => item.id).filter(Boolean);
  const duplicateDisplayNames = new Set((duplicateNames?.cor_answer_results ?? []).map((item) => item.name));
  if (
    duplicateNames?.cor_answer_action !== "Stop" ||
    !Array.isArray(duplicateNames.selected_names) ||
    !Array.isArray(duplicateNames.constraint_approved_ids) ||
    !Array.isArray(duplicateNames.cor_answer_results) ||
    duplicateResultIds.length < 2 ||
    JSON.stringify(duplicateResultIds) !== JSON.stringify(duplicateNames.constraint_approved_ids) ||
    duplicateDisplayNames.size !== 1 ||
    duplicateNames.trace_validation_errors?.length
  ) {
    throw new TypeError("Same-name executor bindings must preserve each approved URI ID");
  }
  const requests = record.external_request_counts;
  if (!requests || requiredRequestKeys.some((key) => requests[key] !== 0)) {
    throw new TypeError("This demonstration must remain fully offline");
  }
  return {
    before,
    after,
    removed: before - after,
    fractionRemoved: before === 0 ? null : (before - after) / before,
    relationOrder: record.constrained_execution.planned_relation_order,
    intermediateRows: record.constrained_execution.estimated_intermediate_rows,
    traceEventCount: record.trace.length,
    incompleteTraceEventCount: incomplete.trace.length,
    incompleteObservedCount: incomplete.observed_candidate_ids.length,
    incompleteEmittedCount: incomplete.emitted_ids.length,
    terminalConstraintTraceEventCount: terminalConstraint.trace.length,
    terminalConstraintObservedCount: terminalConstraint.observed_candidate_ids.length,
    terminalConstraintEmittedCount: terminalConstraint.emitted_ids.length,
    reasonerSelectionCount: selection.selected_names.length,
    approvedSelectionResultCount: selectionResultIds.length,
    emptyConstraintInputCount: emptyControl.path_candidate_ids.length,
    emptyConstraintOutputCount: emptyControl.emitted_ids.length,
    duplicateDisplayNameBindingCount: duplicateResultIds.length,
    singleHopDeferredQueries: singleHop.terminal_only_query_calls_total,
    singleHopEagerQueries: singleHop.eager_query_calls_total,
    twoHopDeferredQueries: deferredQueries.query_calls_total,
    twoHopEagerQueries: eagerQueries.query_calls_total,
    twoHopQueryReductionFraction: queryComparison.query_call_reduction_fraction,
    twoHopAnswerIds: deferredQueries.answer_ids,
    threeHopDeferredQueries: threeHopDeferred.query_calls_total,
    threeHopEagerQueries: threeHopEager.query_calls_total,
    threeHopQueryReductionFraction: threeHop.query_call_reduction_fraction,
    threeHopAnswerIds: threeHopDeferred.answer_ids,
    snapshotPathCandidateCount: snapshot.reasoner_path_ids.length,
    snapshotTerminalCandidateCount: snapshot.terminal_seed_path_ids.length,
    mockSparqlQueryCount: mockSparql?.adapter_query_count ?? null,
    mockSparqlAnswerIds: mockSparql?.constraint_approved_ids ?? [],
    mockSparqlNoTokenQueryCount: mockSparql?.no_snapshot_control?.adapter_query_count ?? null,
    mockSparqlTwoHopQueryCount: mockSparql?.multi_hop_controls?.two_hop?.adapter_query_count ?? null,
    mockSparqlTwoHopAnswerIds: mockSparql?.multi_hop_controls?.two_hop?.constraint_approved_ids ?? [],
    mockSparqlThreeHopQueryCount: mockSparql?.multi_hop_controls?.three_hop?.adapter_query_count ?? null,
    mockSparqlThreeHopAnswerIds: mockSparql?.multi_hop_controls?.three_hop?.constraint_approved_ids ?? [],
    mockSparqlTruncatedPathState: mockSparql?.completeness_controls?.truncated_path?.execution_state ?? null,
    mockSparqlTruncatedConstraintState: mockSparql?.completeness_controls?.truncated_terminal_constraints?.execution_state ?? null,
    mockSparqlValuesFilterRowsSaved: (mockSparql?.completeness_controls?.truncated_terminal_constraints?.transport_response_row_count ?? 0) -
      (mockSparql?.completeness_controls?.values_filtered_terminal_constraints?.transport_response_row_count ?? 0),
    state: record.constrained_execution.state,
  };
}

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = String(text);
  return item;
}

function metric(label, value, note) {
  const card = node("section", "card metric");
  card.append(node("span", "metric-label", label));
  card.append(node("strong", "metric-value", value));
  if (note) card.append(node("p", "metric-note", note));
  return card;
}

export function renderIntegration(container, record) {
  const summary = summarizeIntegration(record);
  container.replaceChildren();

  const metrics = node("div", "summary-grid");
  metrics.append(metric("CoR path candidates", summary.before, "Complete unconstrained path result"));
  metrics.append(metric("After typed constraints", summary.after, "Complete relational executor result"));
  metrics.append(metric("Removed by constraints", summary.removed, "Synthetic candidate-set reduction"));
  metrics.append(metric("Execution state", summary.state, "Only complete execution emits IDs"));
  metrics.append(metric(
    "Two-hop adapter queries",
    `${summary.twoHopDeferredQueries} vs ${summary.twoHopEagerQueries}`,
    `Reusing terminal path bindings avoids 5 of 10 fixture queries (${(summary.twoHopQueryReductionFraction * 100).toFixed(0)}%).`,
  ));
  metrics.append(metric(
    "One-hop query reuse",
    `${summary.singleHopDeferredQueries} vs ${summary.singleHopEagerQueries}`,
    "The terminal constraint plan reuses the path row, reducing this fixture from 4 queries to 3.",
  ));
  metrics.append(metric(
    "Three-hop adapter queries",
    `${summary.threeHopDeferredQueries} vs ${summary.threeHopEagerQueries}`,
    `Reusing three-hop path rows avoids 10 of 18 fixture queries (${(summary.threeHopQueryReductionFraction * 100).toFixed(0)}%) with the same answer ID.`,
  ));
  container.append(metrics);

  const history = node("details", "card");
  history.append(node("summary", "", "Complete CoR execution history (path discovery and terminal constraints)"));
  history.append(node("pre", "", JSON.stringify(record.execution_history, null, 2)));
  container.append(history);
  const deepHistory = node("details", "card");
  deepHistory.append(node("summary", "", "Three-hop CoR prefix and terminal traces"));
  deepHistory.append(node("pre", "", JSON.stringify(record.three_hop_query_cost_comparison.execution_history, null, 2)));
  container.append(deepHistory);

  const flowCard = node("section", "card card-content");
  flowCard.append(node("h2", "", "End-to-end execution"));
  flowCard.append(node("p", "question", record.question));
  const flow = node("div", "flow");
  const steps = [
    ["CoR relation path", record.relation_chain.map((item) => `${item.relation_id} (${item.compiled_direction})`).join(" → "), record.path_candidates.ids],
    ["Shared-answer constraints", record.constraints.map((item) => `${item.relation_id} = ${item.constant}`).join(" AND "), null],
    ["CoR final answer", `Planner rows ${summary.intermediateRows.map((item) => item.rows).join(" → ")}`, record.constrained_execution.ids],
  ];
  steps.forEach(([heading, description, ids], index) => {
    const step = node("article", "flow-step");
    step.append(node("span", "step-number", `Step ${index + 1}`));
    step.append(node("h3", "", heading));
    step.append(node("p", "", description));
    if (Array.isArray(ids)) {
      const list = node("ul", "id-list");
      ids.forEach((id) => list.append(node("li", "", id)));
      step.append(list);
    }
    flow.append(step);
  });
  flowCard.append(flow);

  const order = node("ol", "order-list");
  summary.relationOrder.forEach((relationId) => order.append(node("li", "", relationId)));
  const orderLabel = node("h2", "", "Planner's selected relation order");
  flowCard.append(orderLabel, order);
  flowCard.append(node("p", "caveat", record.candidate_reduction.interpreted_as));
  flowCard.append(node(
    "p",
    "caveat",
    `Both schedules return ${summary.twoHopAnswerIds.join(", ")}. The terminal constraint plan joins the already observed typed answer rows; counts include fixed in-memory adapter atom queries and do not estimate remote latency or API spend.`,
  ));
  flowCard.append(node(
    "p",
    "caveat",
    `At three hops, the same synthetic answer ${summary.threeHopAnswerIds.join(", ")} uses ${summary.threeHopDeferredQueries} queries with seed reuse versus ${summary.threeHopEagerQueries} eager-prefix queries.`,
  ));
  container.append(flowCard);

  const mockSparql = record.mock_sparql_adapter_integration;
  if (mockSparql) {
    const sparqlCard = node("section", "card card-content");
    sparqlCard.append(node("h2", "", "Real CoR loop through mock SPARQL JSON"));
    sparqlCard.append(node(
      "p",
      "question",
      `The typed adapter executes the real CoR path with ${summary.mockSparqlQueryCount} injected mock queries: one path atom and two terminal constraints. CoR returns ${summary.mockSparqlAnswerIds.join(", ")}.`,
    ));
    sparqlCard.append(node(
      "p",
      "caveat",
      `A path row cap still stops before reasoning. For terminal constraints, the unbound reference returns ${mockSparql.completeness_controls.truncated_terminal_constraints.transport_response_row_count} rows and truncates; typed VALUES returns ${mockSparql.completeness_controls.values_filtered_terminal_constraints.transport_response_row_count} rows, filters the unrelated result, and completes with the same approved answer.`,
    ));
    sparqlCard.append(node(
      "p",
      "question",
      `Mixed-direction controls preserve the same typed behavior at depth two (${summary.mockSparqlTwoHopQueryCount} atom calls → ${summary.mockSparqlTwoHopAnswerIds.join(", ")}) and depth three (${summary.mockSparqlThreeHopQueryCount} atom calls → ${summary.mockSparqlThreeHopAnswerIds.join(", ")}).`,
    ));
    sparqlCard.append(node(
      "p",
      "caveat",
      `Without a snapshot token, CoR keeps the same path candidates for reasoning, then fails closed after ${summary.mockSparqlNoTokenQueryCount} total mock query. The terminal pass makes no query and emits no answer. The positive token is synthetic fixture metadata; the current KGBackend does not supply one.`,
    ));
    const sparqlTrace = node("details", "card");
    sparqlTrace.append(node("summary", "", "Mock adapter and no-snapshot control evidence"));
    sparqlTrace.append(node("pre", "", JSON.stringify(mockSparql, null, 2)));
    sparqlCard.append(sparqlTrace);
    container.append(sparqlCard);
  }

  const selection = node("section", "card card-content");
  selection.append(node("h2", "", "Reasoner selection gate"));
  selection.append(node(
    "p",
    "question",
    `The reasoner selects ${summary.reasonerSelectionCount} names, including a candidate that fails the typed constraints and an unapproved name. CoR returns ${summary.approvedSelectionResultCount} executor-approved result(s).`,
  ));
  selection.append(node("p", "caveat", `Final IDs: ${record.reasoner_selection_control.cor_answer_results.map((item) => item.id).join(", ") || "none"}`));
  container.append(selection);

  const emptyResult = node("section", "card card-content");
  emptyResult.append(node("h2", "", "Complete empty constraint result"));
  emptyResult.append(node(
    "p",
    "question",
    `A complete path has ${summary.emptyConstraintInputCount} candidate(s), and the complete typed constraint result has ${summary.emptyConstraintOutputCount}. CoR returns NO_RELATIONAL_ANSWER.`,
  ));
  emptyResult.append(node("p", "caveat", "The adapter does not send this case to direct generation, so unsupported free-form answers cannot replace the empty relational result."));
  container.append(emptyResult);

  const duplicateResult = node("section", "card card-content");
  duplicateResult.append(node("h2", "", "Duplicate display names preserve IDs"));
  duplicateResult.append(node(
    "p",
    "question",
    `One selected display name resolves to ${summary.duplicateDisplayNameBindingCount} distinct executor-approved URI IDs.`,
  ));
  duplicateResult.append(node("p", "caveat", `IDs: ${record.duplicate_name_control.cor_answer_results.map((item) => item.id).join(", ")}`));
  container.append(duplicateResult);

  const incomplete = node("section", "card card-content");
  incomplete.append(node("h2", "", "Incomplete path control"));
  incomplete.append(node(
    "p",
    "question",
    `With a two-row cap, the executor observes ${summary.incompleteObservedCount} matching candidate(s) but emits ${summary.incompleteEmittedCount}. CoR returns ${record.incomplete_control.cor_answer_results.length} result(s).`,
  ));
  incomplete.append(node("p", "caveat", "The path query itself is truncated, so the configured CoR adapter stops before reasoning and returns no answer."));
  const incompleteTrace = node("details", "card");
  incompleteTrace.append(node("summary", "", `Truncated execution trace (${summary.incompleteTraceEventCount} events)`));
  incompleteTrace.append(node("pre", "", JSON.stringify(record.incomplete_control.trace, null, 2)));
  incomplete.append(incompleteTrace);
  container.append(incomplete);

  const constraintIncomplete = node("section", "card card-content");
  constraintIncomplete.append(node("h2", "", "Incomplete terminal constraints"));
  constraintIncomplete.append(node(
    "p",
    "question",
    `The path is complete, but the constraint scan observes ${summary.terminalConstraintObservedCount} candidate(s) and emits ${summary.terminalConstraintEmittedCount}. CoR returns INCOMPLETE_EXECUTION with no final result.`,
  ));
  constraintIncomplete.append(node("p", "caveat", "CoR first lets the reasoning path reach its Stop decision, then applies the answer constraints. If that terminal execution is incomplete, the answer is suppressed and direct generation is bypassed."));
  const constraintTrace = node("details", "card");
  constraintTrace.append(node("summary", "", `Terminal constraint trace (${summary.terminalConstraintTraceEventCount} events)`));
  constraintTrace.append(node("pre", "", JSON.stringify(record.terminal_constraint_incomplete_control.trace, null, 2)));
  constraintIncomplete.append(constraintTrace);
  container.append(constraintIncomplete);

  const snapshot = node("section", "card card-content");
  snapshot.append(node("h2", "", "Graph snapshot changes before terminal constraints"));
  snapshot.append(node(
    "p",
    "question",
    `The terminal call reuses the same ${summary.snapshotTerminalCandidateCount} path IDs, but the graph hash changed. CoR detects the mismatch, runs no terminal atom queries, and returns INCOMPLETE_EXECUTION.`,
  ));
  snapshot.append(node("p", "caveat", "A path seed is valid only for its source plan and graph snapshot. The changed-snapshot control fails closed before filtering."));
  container.append(snapshot);

  const trace = node("details", "card");
  trace.append(node("summary", "", `Validated cwq50.trace.v1 evidence (${summary.traceEventCount} events)`));
  trace.append(node("pre", "", JSON.stringify(record.trace, null, 2)));
  container.append(trace);

  const limits = node("section", "card card-content");
  limits.append(node("h2", "", "Evidence limits"));
  const list = node("ul", "");
  record.limitations.forEach((item) => list.append(node("li", "", item)));
  limits.append(list);
  container.append(limits);
}

async function load() {
  const root = document.querySelector("#report-root");
  try {
    const response = await fetch("./cor-relational-integration.v6.json", { cache: "no-store" });
    if (!response.ok) throw new Error(`Integration data returned HTTP ${response.status}`);
    renderIntegration(root, await response.json());
  } catch (error) {
    root.replaceChildren(node("p", "error", `${error.message}. Build the JSON using the command in the page footer.`));
  }
}

if (typeof document !== "undefined") load();
