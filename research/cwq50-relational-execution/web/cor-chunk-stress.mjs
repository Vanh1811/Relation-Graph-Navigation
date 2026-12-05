export function summarizeCorChunkStress(record) {
  if (record?.schema !== "cor-relational-chunk-stress-summary.v1") {
    throw new TypeError("Unsupported CoR chunk-stress summary");
  }
  if (
    record.source_schema !== "cor-relational-chunk-stress.v1" ||
    record.dataset_scope !== "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts" ||
    Object.values(record.external_requests ?? {}).length !== 3 ||
    Object.values(record.external_requests).some((count) => count !== 0)
  ) {
    throw new TypeError("CoR chunk-stress evidence must remain synthetic and offline");
  }
  if (
    record.fixture?.path_candidates !== 257 ||
    record.fixture?.values_row_limit !== 256 ||
    record.fixture?.values_chunk_limit !== 2 ||
    record.comparison?.same_request_cap !== 5 ||
    record.trace_artifact !== "cor-chunk-stress.v1.json" ||
    !Array.isArray(record.scenarios) || record.scenarios.length !== 3
  ) {
    throw new TypeError("Unexpected CoR chunk-stress fixture or trace artifact");
  }

  const expectedIds = [
    "unbound_reference_cap5",
    "chunked_values_cap5",
    "chunked_values_denied_at_cap3",
  ];
  const scenarios = record.scenarios.map((scenario, index) => {
    if (
      scenario.scenario_id !== expectedIds[index] ||
      scenario.request_budget_enabled !== true ||
      scenario.trace_validation_errors?.length !== 2 ||
      scenario.trace_validation_errors.some((errors) => errors.length !== 0) ||
      scenario.trace_event_counts?.length !== 2 ||
      scenario.trace_event_counts.some((count) => !Number.isInteger(count) || count < 2)
    ) {
      throw new TypeError(`Missing complete path/terminal trace evidence for ${expectedIds[index]}`);
    }
    const attempts = scenario.request_attempts;
    const reservations = attempts.filter((attempt) => attempt.reservation_made === true).length;
    const completed = attempts.filter((attempt) => attempt.outcome === "completed").length;
    const denied = attempts.filter((attempt) => attempt.outcome === "denied_before_dispatch").length;
    if (
      reservations !== scenario.reserved_sparql_attempts ||
      completed !== scenario.transport_dispatches ||
      denied !== scenario.denied_before_dispatch ||
      attempts.length !== completed + denied
    ) {
      throw new TypeError(`Request reservations and dispatches do not reconcile for ${expectedIds[index]}`);
    }
    return scenario;
  });

  const [unbound, chunked, denied] = scenarios;
  const comparison = record.comparison;
  if (
    unbound.binding_pushdown !== false || chunked.binding_pushdown !== true ||
    unbound.attempt_limit !== comparison.same_request_cap ||
    chunked.attempt_limit !== comparison.same_request_cap ||
    unbound.answer_ids.join() !== chunked.answer_ids.join() ||
    unbound.answer_ids.length !== 128 ||
    unbound.answer_row_count !== chunked.answer_row_count ||
    JSON.stringify(unbound.answer_multiplicity_by_id) !== JSON.stringify(chunked.answer_multiplicity_by_id) ||
    unbound.path_candidate_count !== 257 || chunked.path_candidate_count !== 257 ||
    unbound.reasoner_candidate_count !== 257 || chunked.reasoner_candidate_count !== 257 ||
    unbound.constraint_state !== "complete" || chunked.constraint_state !== "complete" ||
    comparison.unbound_terminal_returned_rows !== unbound.terminal_returned_rows ||
    comparison.chunked_terminal_returned_rows !== chunked.terminal_returned_rows ||
    comparison.terminal_returned_row_reduction_fraction <= 0 ||
    comparison.chunked_transport_dispatches <= comparison.unbound_transport_dispatches ||
    denied.attempt_limit !== 3 || denied.constraint_state !== "failed" ||
    denied.terminal_action !== "INCOMPLETE_EXECUTION" || denied.answer_ids.length !== 0 ||
    denied.direct_fallback_calls !== 0 || denied.denied_before_dispatch !== 1
  ) {
    throw new TypeError("CoR chunk-stress comparison failed answer, row, budget, or fail-closed checks");
  }
  return { fixture: record.fixture, comparison, scenarios, traceArtifact: record.trace_artifact };
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

function traceDisclosure(label, events) {
  const details = node("details", "card");
  details.append(node("summary", "", label));
  const trace = node("pre", "");
  details.append(trace);
  details.addEventListener("toggle", () => {
    if (details.open && trace.textContent === "") {
      trace.textContent = JSON.stringify(events, null, 2);
    }
  });
  return details;
}

function scenarioTraceDisclosure(scenario) {
  const card = node("section", "card scenario");
  const details = node("details", "card");
  details.append(node(
    "summary",
    "",
    `${scenario.scenario_id}: ${scenario.transport_dispatches} dispatches, ${scenario.answer_ids.length} answers`,
  ));
  for (const [index, events] of scenario.execution_traces.entries()) {
    details.append(traceDisclosure(
      index === 0 ? "CoR path execution" : "Terminal constraint execution",
      events,
    ));
  }
  card.append(details);
  return card;
}

function render(record) {
  const summary = summarizeCorChunkStress(record);
  const status = document.querySelector("#stress-status");
  const summaryElement = document.querySelector("#stress-summary");
  const rows = document.querySelector("#stress-results");
  const traceButton = document.querySelector("#load-stress-traces");
  const tracePanel = document.querySelector("#stress-traces");

  summaryElement.replaceChildren(node(
    "p",
    "question",
    `At the same cap of ${summary.comparison.same_request_cap}, chunked VALUES returned ${summary.comparison.chunked_terminal_returned_rows} terminal rows versus ${summary.comparison.unbound_terminal_returned_rows} unbound rows (${(summary.comparison.terminal_returned_row_reduction_fraction * 100).toFixed(2)}% fewer), using ${summary.comparison.chunked_transport_dispatches} local calls versus ${summary.comparison.unbound_transport_dispatches}. Both complete runs approved the same ${summary.scenarios[0].answer_ids.length} answer IDs.`,
  ));
  summaryElement.append(node(
    "p",
    "caveat",
    "Counts are rows returned by a synthetic in-process JSON transport; extra calls and row reductions are not endpoint scan or remote cost measurements.",
  ));
  rows.replaceChildren();
  for (const scenario of summary.scenarios) {
    const row = node("tr");
    for (const value of [
      scenario.scenario_id,
      scenario.attempt_limit,
      scenario.reserved_sparql_attempts,
      scenario.transport_dispatches,
      scenario.denied_before_dispatch,
      scenario.terminal_returned_rows,
      scenario.answer_row_count,
      scenario.terminal_action,
    ]) {
      row.append(node("td", "", value));
    }
    rows.append(row);
  }

  traceButton.addEventListener("click", async () => {
    traceButton.disabled = true;
    traceButton.textContent = "Loading full traces…";
    try {
      const response = await fetch(`./${summary.traceArtifact}`, { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const fullRecord = await response.json();
      if (
        fullRecord.schema !== "cor-relational-chunk-stress.v1" ||
        fullRecord.scenarios.length !== summary.scenarios.length ||
        fullRecord.scenarios.some((scenario, index) =>
          scenario.scenario_id !== summary.scenarios[index].scenario_id ||
          scenario.trace_validation_errors.some((errors) => errors.length !== 0)
        )
      ) {
        throw new TypeError("Full trace artifact does not match the validated summary");
      }
      tracePanel.hidden = false;
      tracePanel.replaceChildren(...fullRecord.scenarios.map(scenarioTraceDisclosure));
      traceButton.textContent = "Full trace evidence loaded";
    } catch (error) {
      status.textContent = "Full traces could not be loaded.";
      status.classList.add("error");
      traceButton.disabled = false;
      traceButton.textContent = "Retry loading full traces";
    }
  });
  status.textContent = "Three offline CoR scenarios loaded; full traces are available on demand.";
}

if (typeof document !== "undefined") {
  fetch("./cor-chunk-stress-summary.v1.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    })
    .then(render)
    .catch((error) => {
      const status = document.querySelector("#stress-status");
      const panel = document.querySelector("#stress-error");
      status.textContent = "CoR chunk-stress summary did not load.";
      panel.hidden = false;
      panel.textContent = error instanceof Error ? error.message : String(error);
    });
}
