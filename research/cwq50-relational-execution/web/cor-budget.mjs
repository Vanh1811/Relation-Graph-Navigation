export function summarizeCorBudget(record) {
  if (!record || record.schema !== "cor-relational-request-budget.v1") {
    throw new TypeError("Unsupported CoR request-budget record");
  }
  if (
    record.dataset_scope !== "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts" ||
    Object.values(record.external_requests ?? {}).some((count) => count !== 0)
  ) {
    throw new TypeError("CoR request-budget evidence must remain synthetic and offline");
  }
  if (
    record.fixture?.path_candidates !== 3 ||
    record.fixture?.max_values_rows_per_chunk !== 1 ||
    record.fixture?.planned_chunks_for_first_terminal_atom !== 3 ||
    !Array.isArray(record.scenarios) || record.scenarios.length !== 3
  ) {
    throw new TypeError("Unexpected CoR budget fixture or scenario count");
  }

  const expected = [
    "unlimited_reference",
    "denied_during_terminal_chunking",
    "budget_covers_path_and_terminal_chunks",
  ];
  const scenarios = record.scenarios.map((scenario, index) => {
    const traces = scenario.execution_traces;
    const errors = scenario.trace_validation_errors;
    if (
      scenario.scenario_id !== expected[index] ||
      scenario.request_budget_enabled !== (index !== 0) ||
      (index === 0 && (scenario.attempt_limit !== null || scenario.reserved_sparql_attempts !== null)) ||
      !Array.isArray(traces) || traces.length !== 2 ||
      !Array.isArray(errors) || errors.length !== 2 || errors.some((items) => items.length !== 0) ||
      traces.some((events) => !Array.isArray(events) || events[0]?.event_type !== "case_start" || events.at(-1)?.event_type !== "case_end")
    ) {
      throw new TypeError(`Missing validated path/terminal traces for ${expected[index]}`);
    }
    const requestEvents = traces.flatMap((events) => events.filter((event) => event.event_type === "request_attempt"));
    const accounting = traces.flatMap((events) => events.filter((event) => event.event_type === "operational_accounting"));
    if (scenario.attempt_limit !== null) {
      const reserved = accounting.reduce((sum, event) => sum + event.sparql_attempts, 0);
      const completed = requestEvents.filter((event) => event.outcome === "completed").length;
      const denied = requestEvents.filter((event) => event.outcome === "denied_before_dispatch").length;
      if (
        reserved !== scenario.reserved_sparql_attempts ||
        requestEvents.length !== scenario.transport_dispatches + scenario.denied_dispatches ||
        completed !== scenario.transport_dispatches || denied !== scenario.denied_dispatches
      ) {
        throw new TypeError(`Run accounting does not reconcile for ${expected[index]}`);
      }
    }
    return { ...scenario, requestEvents };
  });

  const reference = scenarios[0];
  const denied = scenarios[1];
  const sufficient = scenarios[2];
  const deniedTerminal = denied.execution_traces[1];
  const deniedChild = deniedTerminal
    .filter((event) => event.event_type === "query_completed")
    .flatMap((event) => event.binding_pushdown?.subqueries ?? [])
    .find((child) => child.dispatch_outcome === "denied_before_dispatch");
  if (
    reference.answer_ids.join() !== "m.alice" ||
    denied.answer_ids.length !== 0 || denied.terminal_action !== "INCOMPLETE_EXECUTION" ||
    denied.direct_fallback_calls !== 0 || denied.path_state !== "complete" ||
    denied.path_candidate_ids.join() !== "m.alice,m.blair,m.cara" ||
    denied.reasoning_candidates.join() !== "Alice Example,Blair Example,Cara Example" ||
    denied.attempt_limit !== 2 || denied.reserved_sparql_attempts !== 2 ||
    denied.transport_dispatches !== 2 || denied.denied_dispatches !== 1 ||
    deniedChild?.failure_code !== "REQUEST_BUDGET_DENIED" ||
    denied.requestEvents.at(-1)?.query_sha256 !== deniedChild.query_sha256 ||
    sufficient.answer_ids.join() !== reference.answer_ids.join() ||
    sufficient.terminal_action !== "Stop" || sufficient.constraint_state !== "complete" ||
    sufficient.attempt_limit !== 6 || sufficient.reserved_sparql_attempts !== 6 ||
    sufficient.transport_dispatches !== 6 || sufficient.denied_dispatches !== 0 ||
    sufficient.direct_fallback_calls !== 0
  ) {
    throw new TypeError("CoR budget controls do not preserve candidates or fail closed on denial");
  }
  return { fixture: record.fixture, scenarios, interpretation: record.interpretation };
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

function render(record) {
  const summary = summarizeCorBudget(record);
  const status = document.querySelector("#cor-budget-status");
  const summaryElement = document.querySelector("#cor-budget-summary");
  const rows = document.querySelector("#cor-budget-results");
  const details = document.querySelector("#cor-budget-details");

  summaryElement.replaceChildren(node("p", "question", summary.interpretation));
  summaryElement.append(node(
    "p",
    "caveat",
    `CoR receives all ${summary.fixture.path_candidates} path candidates. The terminal planner uses ${summary.fixture.max_values_rows_per_chunk} input row per VALUES request; request counts are local fixture calls only.`,
  ));
  rows.replaceChildren();
  details.replaceChildren();
  for (const scenario of summary.scenarios) {
    const row = node("tr");
    for (const value of [
      scenario.attempt_limit ?? "unlimited reference",
      scenario.reserved_sparql_attempts ?? "—",
      scenario.transport_dispatches,
      scenario.denied_dispatches,
      scenario.reasoning_candidates.join(", "),
      scenario.terminal_action,
      scenario.answer_ids.join(", ") || "none (suppressed)",
      scenario.direct_fallback_calls,
    ]) {
      row.append(node("td", "", value));
    }
    rows.append(row);

    const card = node("section", "card scenario");
    const scenarioDetails = node("details", "card");
    scenarioDetails.append(node("summary", "", `${scenario.scenario_id}: ${scenario.transport_dispatches} transport call(s)`));
    for (const [index, trace] of scenario.execution_traces.entries()) {
      const traceDetails = node("details", "card");
      traceDetails.append(node("summary", "", `${index === 0 ? "Path prefix" : "Terminal constraints"} trace`));
      traceDetails.append(node("pre", "", JSON.stringify(trace, null, 2)));
      scenarioDetails.append(traceDetails);
    }
    card.append(scenarioDetails);
    details.append(card);
  }
  status.textContent = "CoR budget scenarios loaded; path and terminal traces validate.";
}

if (typeof document !== "undefined") {
  fetch("./cor-budget.v1.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    })
    .then(render)
    .catch((error) => {
      const message = error instanceof Error ? error.message : String(error);
      const status = document.querySelector("#cor-budget-status");
      const panel = document.querySelector("#cor-budget-error");
      status.textContent = "CoR budget evidence did not load.";
      panel.hidden = false;
      panel.textContent = message;
    });
}
