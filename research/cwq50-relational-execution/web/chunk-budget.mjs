export function summarizeChunkBudget(record) {
  if (!record || record.schema !== "relational-chunk-request-budget.v1") {
    throw new TypeError("Unsupported chunk request-budget record");
  }
  if (
    record.dataset_scope !== "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts" ||
    Object.values(record.external_requests ?? {}).some((count) => count !== 0)
  ) {
    throw new TypeError("Chunk request-budget evidence must remain synthetic and offline");
  }
  if (
    record.fixture?.candidate_count !== 5 ||
    record.fixture?.max_values_rows_per_chunk !== 2 ||
    record.fixture?.planned_chunk_count !== 3 ||
    !Array.isArray(record.scenarios) || record.scenarios.length !== 3
  ) {
    throw new TypeError("Unexpected chunk request-budget fixture or scenario count");
  }

  const expectedIds = [
    "denied_before_first_send",
    "denied_during_chunking",
    "budget_covers_all_chunks",
  ];
  const scenarios = record.scenarios.map((scenario, index) => {
    const attempts = scenario.request_attempts;
    if (
      scenario.scenario_id !== expectedIds[index] ||
      !Array.isArray(attempts) ||
      !Array.isArray(scenario.trace_events) ||
      scenario.trace_validation_errors?.length !== 0 ||
      scenario.reserved_sparql_attempts !== scenario.transport_dispatches ||
      attempts.length !== scenario.transport_dispatches + scenario.denied_dispatches
    ) {
      throw new TypeError(`Invalid request accounting or trace for ${expectedIds[index]}`);
    }
    const completed = attempts.filter((attempt) => attempt.outcome === "completed").length;
    const denied = attempts.filter((attempt) => attempt.outcome === "denied_before_dispatch").length;
    if (completed !== scenario.transport_dispatches || denied !== scenario.denied_dispatches) {
      throw new TypeError(`Request-attempt outcomes do not reconcile for ${expectedIds[index]}`);
    }
    if (scenario.trace_events[0]?.event_type !== "case_start" || scenario.trace_events.at(-1)?.event_type !== "case_end") {
      throw new TypeError(`Full case trace is missing for ${expectedIds[index]}`);
    }
    return scenario;
  });

  const beforeFirst = scenarios[0];
  const exhausted = scenarios[1];
  const sufficient = scenarios[2];
  const deniedPathQuery = beforeFirst.trace_events.find(
    (event) => event.event_type === "query_completed" &&
      event.relation_ids?.[0]?.relation_id === "rel.candidate",
  );
  const terminalEvidence = exhausted.terminal_trace_event?.binding_pushdown;
  const deniedChild = terminalEvidence?.subqueries?.find(
    (subquery) => subquery.dispatch_outcome === "denied_before_dispatch",
  );
  if (
    beforeFirst.attempt_limit !== 0 || beforeFirst.transport_dispatches !== 0 ||
    beforeFirst.answer_ids.length !== 0 ||
    deniedPathQuery?.dispatch_evidence?.outcome !== "denied_before_dispatch" ||
    exhausted.attempt_limit !== 2 || exhausted.terminal_state !== "failed" ||
    exhausted.answer_ids.length !== 0 || exhausted.reserved_sparql_attempts !== 2 ||
    terminalEvidence?.planned_chunk_count !== 3 ||
    terminalEvidence?.attempted_chunk_count !== 2 ||
    terminalEvidence?.executed_chunk_count !== 1 ||
    deniedChild?.failure_code !== "REQUEST_BUDGET_DENIED" ||
    exhausted.request_attempts.at(-1)?.query_sha256 !== deniedChild?.query_sha256 ||
    sufficient.attempt_limit !== 4 || sufficient.terminal_state !== "complete" ||
    sufficient.answer_ids.length !== 5 || sufficient.terminal_query?.binding_pushdown?.executed_chunk_count !== 3
  ) {
    throw new TypeError("Budget controls do not demonstrate pre-dispatch denial and fail-closed execution");
  }

  return {
    scenarios,
    fixture: record.fixture,
    interpretation: record.interpretation,
  };
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

function render(record) {
  const summary = summarizeChunkBudget(record);
  const status = document.querySelector("#budget-status");
  const summaryElement = document.querySelector("#budget-summary");
  const rows = document.querySelector("#budget-results");
  const details = document.querySelector("#budget-details");

  summaryElement.replaceChildren(node("p", "question", summary.interpretation));
  summaryElement.append(node(
    "p",
    "caveat",
    `The fixture creates ${summary.fixture.candidate_count} typed values in ${summary.fixture.planned_chunk_count} batches. Every admitted call consumes one shared reservation; no denied call reaches the local transport.`,
  ));

  rows.replaceChildren();
  details.replaceChildren();
  for (const scenario of summary.scenarios) {
    const row = node("tr");
    const answerLabel = scenario.answer_ids.length
      ? scenario.answer_ids.join(", ")
      : "none (suppressed)";
    for (const value of [
      scenario.attempt_limit,
      scenario.reserved_sparql_attempts,
      scenario.transport_dispatches,
      scenario.denied_dispatches,
      scenario.terminal_state,
      answerLabel,
    ]) {
      row.append(node("td", "", value));
    }
    rows.append(row);

    const card = node("section", "card scenario");
    const detailsElement = node("details", "card");
    detailsElement.append(node("summary", "", `${scenario.scenario_id}: cap ${scenario.attempt_limit}`));
    detailsElement.append(node("pre", "", JSON.stringify({
      request_attempts: scenario.request_attempts,
      terminal_query: scenario.terminal_query,
      terminal_trace_event: scenario.terminal_trace_event,
      trace_validation_errors: scenario.trace_validation_errors,
    }, null, 2)));
    const fullTrace = node("details", "card");
    fullTrace.append(node("summary", "", "Full validated cwq50.trace.v1 record"));
    fullTrace.append(node("pre", "", JSON.stringify(scenario.trace_events, null, 2)));
    detailsElement.append(fullTrace);
    card.append(detailsElement);
    details.append(card);
  }
  status.textContent = "Three offline budget controls loaded; every trace validates.";
}

if (typeof document !== "undefined") {
  fetch("./chunk-budget.v1.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    })
    .then(render)
    .catch((error) => {
      const message = error instanceof Error ? error.message : String(error);
      const status = document.querySelector("#budget-status");
      const panel = document.querySelector("#budget-error");
      status.textContent = "Budget evidence did not load.";
      panel.hidden = false;
      panel.textContent = message;
    });
}
