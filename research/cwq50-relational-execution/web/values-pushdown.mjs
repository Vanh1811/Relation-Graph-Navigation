export function summarizeValuesPushdown(record) {
  if (!record || record.schema !== "relational-values-pushdown.v1") {
    throw new TypeError("Unsupported typed VALUES pushdown record");
  }
  if (
    record.dataset_scope !== "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts" ||
    Object.values(record.external_requests ?? {}).some((count) => count !== 0)
  ) {
    throw new TypeError("VALUES pushdown evidence must remain offline and synthetic");
  }
  if (!Array.isArray(record.cases) || record.cases.length !== 3) {
    throw new TypeError("Expected exactly three synthetic path depths");
  }

  const cases = record.cases.map((item, index) => {
    const depth = index + 1;
    const reference = item.reference;
    const pushed = item.values_pushdown;
    const refsComplete = reference?.terminal_state === "complete" && pushed?.terminal_state === "complete";
    const completeTraces = (result) =>
      result?.trace_validation_errors?.path?.length === 0 &&
      result?.trace_validation_errors?.terminal?.length === 0;
    const bindingQueries = pushed?.binding_queries;
    if (
      item.depth !== depth ||
      !refsComplete ||
      item.answer_ids_equal !== true ||
      item.answer_query_provenance_equal !== true ||
      item.path_candidates_equal !== true ||
      JSON.stringify(reference?.answer_ids) !== JSON.stringify(pushed?.answer_ids) ||
      JSON.stringify(reference?.answer_query_ids) !== JSON.stringify(pushed?.answer_query_ids) ||
      JSON.stringify(reference?.path_candidate_ids) !== JSON.stringify(pushed?.path_candidate_ids) ||
      reference?.adapter_query_count !== pushed?.adapter_query_count ||
      reference?.transport_call_count !== pushed?.transport_call_count ||
      reference?.synthetic_response_row_count <= pushed?.synthetic_response_row_count ||
      !Array.isArray(bindingQueries) || bindingQueries.length === 0 ||
      bindingQueries.some((query) =>
        query.has_values_clause !== true ||
        !query.query_text.includes("VALUES (") ||
        query.binding_row_count < 1
      ) ||
      !completeTraces(reference) ||
      !completeTraces(pushed)
    ) {
      throw new TypeError(`Invalid answer, provenance, completeness, or query evidence at depth ${depth}`);
    }

    const expectedSaved = reference.synthetic_response_row_count - pushed.synthetic_response_row_count;
    if (
      item.synthetic_response_rows_avoided !== expectedSaved ||
      item.synthetic_response_row_reduction_fraction !== expectedSaved / reference.synthetic_response_row_count
    ) {
      throw new TypeError(`Synthetic response row reduction does not reconcile at depth ${depth}`);
    }

    const fullTracePresent =
      Array.isArray(pushed.path_trace) && pushed.path_trace.length > 0 &&
      Array.isArray(pushed.terminal_trace) && pushed.terminal_trace.length > 0;
    if (depth === 3 && !fullTracePresent) {
      throw new TypeError("A complete three-hop pushdown trace is required for review");
    }
    if (depth < 3 && (pushed.path_trace !== null || pushed.terminal_trace !== null)) {
      throw new TypeError("Only the designated three-hop case should embed full traces");
    }

    return {
      depth,
      referenceRows: reference.synthetic_response_row_count,
      valuesRows: pushed.synthetic_response_row_count,
      rowsAvoided: expectedSaved,
      reductionFraction: item.synthetic_response_row_reduction_fraction,
      transportCalls: pushed.transport_call_count,
      answerIds: pushed.answer_ids,
      bindingQueries: bindingQueries.length,
      queryRecords: pushed.queries,
      referenceTraceEvents: reference.trace_event_counts,
      pushedTraceEvents: pushed.trace_event_counts,
      fullTrace: depth === 3
        ? { path: pushed.path_trace, terminal: pushed.terminal_trace }
        : null,
    };
  });
  return {
    cases,
    interpretation: record.interpretation,
    fixtureParameters: record.fixture_parameters,
  };
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

function render(record) {
  const summary = summarizeValuesPushdown(record);
  const status = document.querySelector("#pushdown-status");
  const summaryElement = document.querySelector("#pushdown-summary");
  const rows = document.querySelector("#pushdown-results");
  const details = document.querySelector("#pushdown-details");

  summaryElement.replaceChildren(node("p", "question", summary.interpretation));
  summaryElement.append(node(
    "p",
    "caveat",
    "All values are rows returned by the local SPARQL JSON mock. The mock scans a fixed in-memory graph; these counts do not estimate remote index work, network latency, or Freebase behavior.",
  ));
  summaryElement.append(node(
    "p",
    "question",
    `Fixture: branching factor ${summary.fixtureParameters.branching_factor_per_path_step}, ${summary.fixtureParameters.unrelated_positive_filter_rows} unrelated positive filter rows, maximum ${summary.fixtureParameters.max_values_rows} VALUES rows.`,
  ));

  rows.replaceChildren();
  details.replaceChildren();
  for (const item of summary.cases) {
    const row = node("tr");
    for (const value of [
      item.depth,
      item.referenceRows,
      item.valuesRows,
      `${item.rowsAvoided} (${(item.reductionFraction * 100).toFixed(1)}%)`,
      `${item.transportCalls} / ${item.transportCalls}`,
      item.answerIds.join(", "),
    ]) {
      row.append(node("td", "", value));
    }
    rows.append(row);

    const section = node("section", "card scenario");
    const queryDetails = node("details", "card");
    queryDetails.append(node("summary", "", `Depth ${item.depth}: ${item.bindingQueries} VALUES atom query(s)`));
    for (const query of item.queryRecords.filter((entry) => entry.has_values_clause)) {
      queryDetails.append(node("h3", "", `${query.relation_id}: ${query.binding_row_count} typed input row(s), ${query.response_row_count} result row(s)`));
      queryDetails.append(node("pre", "", query.query_text));
    }
    queryDetails.append(node("pre", "", JSON.stringify({
      answer_ids: item.answerIds,
      query_ids: item.queryRecords.map((query) => query.query_id),
      reference_trace_event_counts: item.referenceTraceEvents,
      values_trace_event_counts: item.pushedTraceEvents,
      query_results: item.queryRecords.map((query) => ({
        relation_id: query.relation_id,
        binding_variables: query.binding_variables,
        binding_row_count: query.binding_row_count,
        response_row_count: query.response_row_count,
        has_values_clause: query.has_values_clause,
      })),
    }, null, 2)));
    if (item.fullTrace) {
      const traceDetails = node("details", "card");
      traceDetails.append(node("summary", "", "Full validated three-hop pushdown trace"));
      traceDetails.append(node("pre", "", JSON.stringify(item.fullTrace, null, 2)));
      queryDetails.append(traceDetails);
    }
    section.append(queryDetails);
    details.append(section);
  }
  status.textContent = "Synthetic comparison loaded; typed answers, provenance, and complete states match.";
}

if (typeof document !== "undefined") {
  fetch("./values-pushdown.v1.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    })
    .then(render)
    .catch((error) => {
      const message = error instanceof Error ? error.message : String(error);
      const status = document.querySelector("#pushdown-status");
      const panel = document.querySelector("#pushdown-error");
      status.textContent = "Synthetic comparison did not load.";
      panel.hidden = false;
      panel.textContent = message;
    });
}
