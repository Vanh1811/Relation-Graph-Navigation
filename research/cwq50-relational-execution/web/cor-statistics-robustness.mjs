const SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts";
const EXACT_ORDER = ["rel.profession", "rel.nationality"];
const STALE_ORDER = ["rel.nationality", "rel.profession"];

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

export function validateCorStatisticsRobustness(record) {
  if (
    record?.schema !== "cor-relational-statistics-robustness.v1" ||
    record.dataset_scope !== SCOPE ||
    Object.keys(record.external_requests ?? {}).sort().join() !== "graph,openai,sparql" ||
    Object.values(record.external_requests ?? {}).some((count) => count !== 0)
  ) {
    throw new TypeError("Statistics robustness evidence must be synthetic and offline");
  }
  const fixture = record.fixture;
  const scenarios = record.scenarios;
  if (
    fixture?.candidate_count !== 512 ||
    fixture?.decoys_per_terminal_predicate !== 512 ||
    JSON.stringify(fixture?.request_caps) !== JSON.stringify([4, 5]) ||
    JSON.stringify(fixture?.terminal_constraints) !== JSON.stringify(STALE_ORDER) ||
    JSON.stringify(fixture?.exact_statistics_order) !== JSON.stringify(EXACT_ORDER) ||
    !scenarios?.exact_cap5 || !scenarios?.stale_cap5 || !scenarios?.exact_cap4 || !scenarios?.stale_cap4
  ) {
    throw new TypeError("Statistics robustness fixture or scenarios are incomplete");
  }
  const exact5 = scenarios.exact_cap5;
  const stale5 = scenarios.stale_cap5;
  const exact4 = scenarios.exact_cap4;
  const stale4 = scenarios.stale_cap4;
  for (const scenario of [exact5, exact4]) {
    if (
      scenario.misleading_fixture_statistics !== false ||
      scenario.constraint_state !== "complete" ||
      scenario.terminal_action !== "Stop" ||
      scenario.direct_fallback_calls !== 0 ||
      scenario.trace_validation_error_count !== 0
    ) throw new TypeError("Exact-statistics control is incomplete or invalid");
  }
  for (const scenario of [stale5, stale4]) {
    if (
      scenario.misleading_fixture_statistics !== true ||
      JSON.stringify(scenario.planner_relation_order) !== JSON.stringify(STALE_ORDER) ||
      scenario.direct_fallback_calls !== 0 ||
      scenario.trace_validation_error_count !== 0
    ) throw new TypeError("Predicate-swapped statistics evidence is invalid");
  }
  if (
    JSON.stringify(exact5.planner_relation_order) !== JSON.stringify(EXACT_ORDER) ||
    exact5.attempt_limit !== 5 || stale5.attempt_limit !== 5 ||
    exact5.transport_dispatches !== 4 || stale5.transport_dispatches !== 5 ||
    exact5.answer_count !== 256 || stale5.answer_count !== 256 ||
    exact5.constraint_state !== "complete" || stale5.constraint_state !== "complete" ||
    exact4.attempt_limit !== 4 || exact4.transport_dispatches !== 4 ||
    exact4.answer_count !== 256 || exact4.constraint_state !== "complete" ||
    stale4.attempt_limit !== 4 || stale4.transport_dispatches !== 4 ||
    stale4.denied_before_dispatch !== 1 || stale4.answer_count !== 0 ||
    stale4.constraint_state !== "failed" || stale4.terminal_action !== "INCOMPLETE_EXECUTION"
  ) throw new TypeError("Statistics robustness budget or completion control failed");
  for (const field of ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"]) {
    if (exact5[field] !== stale5[field] || exact5[field] !== exact4[field]) {
      throw new TypeError("Complete plans changed answers, multiplicity, or lineage");
    }
  }
  if (Object.values(record.comparison ?? {}).some((value) => value !== true)) {
    throw new TypeError("Statistics robustness comparison did not validate");
  }
  return record;
}

function traceCard(scenario) {
  const card = node("article", "scenario-card");
  card.append(
    node("h3", "", scenario.statistics_profile === "exact_fixture" ? "Exact-statistics control" : "Predicate-swapped statistics"),
    node(
      "p",
      "",
      `${scenario.planner_relation_order.join(" → ")} · ${scenario.transport_dispatches} transports · ${scenario.request_attempts.length} attempts · ${scenario.constraint_state}`,
    ),
  );
  const pre = node("pre");
  const planEvents = scenario.execution_traces.flatMap((events, executionIndex) =>
    events.filter((event) => event.event_type === "plan_decision").map((event) => ({
      execution_index: executionIndex,
      relation_order: event.relation_order,
      hint_source: event.hint_source,
    })),
  );
  pre.textContent = JSON.stringify({
    plan_events: planEvents,
    request_attempts: scenario.request_attempts.map((attempt, index) => ({
      attempt: index + 1,
      outcome: attempt.outcome,
      reservation_made: attempt.reservation_made,
      request_sha256: attempt.request_sha256,
    })),
    trace_validation_errors: scenario.trace_validation_errors,
  }, null, 2);
  card.append(pre);
  return card;
}

function render(record) {
  const data = validateCorStatisticsRobustness(record);
  const status = document.querySelector("#robustness-status");
  const summary = document.querySelector("#robustness-summary");
  const rows = document.querySelector("#robustness-results");
  const button = document.querySelector("#load-robustness-trace");
  const panel = document.querySelector("#robustness-trace");
  const exact = data.scenarios.exact_cap5;
  const stale = data.scenarios.stale_cap5;
  summary.replaceChildren(
    node(
      "p",
      "question",
      `With five calls, stale statistics reverse the order and add one dispatch, yet preserve all ${stale.answer_count} answers, multiplicity, and lineage.`,
    ),
    node(
      "p",
      "caveat",
      `At the four-call cap, exact statistics complete with ${data.scenarios.exact_cap4.answer_count} answers. The stale order uses the same four transports, is denied before a fifth, and emits no partial answer. This establishes fail-closed behavior on this synthetic fixture; it does not establish live statistics freshness or recovery performance.`,
    ),
  );
  rows.replaceChildren();
  for (const [label, scenario] of [
    ["Exact fixture", data.scenarios.exact_cap5],
    ["Predicate-swapped", data.scenarios.stale_cap5],
    ["Exact fixture", data.scenarios.exact_cap4],
    ["Predicate-swapped", data.scenarios.stale_cap4],
  ]) {
    const row = node("tr");
    for (const value of [
      label,
      scenario.attempt_limit,
      scenario.planner_relation_order.join(" → "),
      `${scenario.transport_dispatches} / ${scenario.denied_before_dispatch}`,
      scenario.terminal_returned_rows,
      scenario.constraint_state,
      scenario.answer_count,
    ]) row.append(node("td", "", value));
    rows.append(row);
  }
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = "Loading and validating traces…";
    try {
      const response = await fetch("./cor-statistics-robustness-traces.v1.json", { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const full = await response.json();
      if (
        full.schema !== "cor-relational-statistics-robustness-traces.v1" ||
        full.dataset_scope !== SCOPE ||
        JSON.stringify(full.external_requests) !== JSON.stringify({ graph: 0, openai: 0, sparql: 0 }) ||
        full.scenarios?.length !== 2
      ) throw new TypeError("Full robustness trace has an invalid scope or schema");
      for (const [scenario, expected, terminalState] of [
        [full.scenarios[0], data.scenarios.exact_cap4, "complete"],
        [full.scenarios[1], data.scenarios.stale_cap4, "failed"],
      ]) {
        const planEvent = scenario.execution_traces?.[1]?.find((event) => event.event_type === "plan_decision");
        const attempts = scenario.request_attempts ?? [];
        if (
          scenario.scenario_id !== expected.scenario_id ||
          scenario.attempt_limit !== 4 ||
          scenario.constraint_state !== terminalState ||
          JSON.stringify(scenario.trace_validation_errors) !== JSON.stringify([[], []]) ||
          scenario.execution_traces?.length !== 2 ||
          JSON.stringify(scenario.planner_relation_order) !== JSON.stringify(expected.planner_relation_order) ||
          JSON.stringify(planEvent?.relation_order) !== JSON.stringify(expected.planner_relation_order) ||
          attempts.length !== (terminalState === "complete" ? 4 : 5) ||
          attempts.slice(0, 4).some((attempt) => attempt.outcome !== "completed" || attempt.reservation_made !== true) ||
          (terminalState === "failed" && (attempts[4].outcome !== "denied_before_dispatch" || attempts[4].reservation_made !== false))
        ) throw new TypeError("Cap-four trace does not match its summary and budget contract");
      }
      const download = node("a", "", "Download complete trace JSON");
      download.href = "./cor-statistics-robustness-traces.v1.json";
      download.download = "cor-statistics-robustness-traces.v1.json";
      panel.hidden = false;
      panel.replaceChildren(traceCard(full.scenarios[0]), traceCard(full.scenarios[1]), download);
      button.textContent = "Validated cap-four traces loaded";
    } catch (error) {
      status.textContent = "The complete robustness traces could not be validated.";
      status.classList.add("error");
      button.disabled = false;
      button.textContent = "Retry loading cap-four traces";
    }
  });
  status.textContent = "Four offline executions loaded; answer, lineage, budget, and trace checks passed.";
}

if (typeof document !== "undefined") {
  fetch("./cor-statistics-robustness.v1.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    })
    .then(render)
    .catch((error) => {
      const status = document.querySelector("#robustness-status");
      const panel = document.querySelector("#robustness-error");
      status.textContent = "Statistics robustness evidence did not load.";
      panel.hidden = false;
      panel.textContent = error instanceof Error ? error.message : String(error);
    });
}
