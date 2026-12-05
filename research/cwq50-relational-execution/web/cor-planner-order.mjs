const CANDIDATES = [128, 256, 257, 384, 512];
const DECOYS = [0, 512];
const SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts";
const SOURCE_ORDER = ["rel.nationality", "rel.profession"];
const STATISTICS_ORDER = ["rel.profession", "rel.nationality"];

export function summarizeCorPlannerOrderAblation(record) {
  if (
    record?.schema !== "cor-relational-planner-order-ablation.v1" ||
    record.dataset_scope !== SCOPE ||
    Object.keys(record.external_requests ?? {}).sort().join() !== "graph,openai,sparql" ||
    Object.values(record.external_requests ?? {}).some((count) => count !== 0)
  ) {
    throw new TypeError("Planner ablation evidence must be synthetic and offline");
  }
  if (
    JSON.stringify(record.fixture?.candidate_counts) !== JSON.stringify(CANDIDATES) ||
    JSON.stringify(record.fixture?.decoy_rows_per_predicate) !== JSON.stringify(DECOYS) ||
    record.fixture?.values_row_limit !== 256 ||
    record.fixture?.values_chunk_limit !== 2 ||
    record.fixture?.shared_request_cap !== 5 ||
    JSON.stringify(record.fixture?.source_constraint_order) !== JSON.stringify(SOURCE_ORDER) ||
    JSON.stringify(record.fixture?.statistics_selected_order) !== JSON.stringify(STATISTICS_ORDER) ||
    record.trace_artifact !== "cor-planner-order-traces.v1.json" ||
    record.grid?.length !== CANDIDATES.length * DECOYS.length
  ) {
    throw new TypeError("Unexpected planner ablation grid, plan, or execution limits");
  }
  const budgetControl = record.budget_control;
  const cap4Source = budgetControl?.source_order;
  const cap4Planned = budgetControl?.statistics_order;
  const cap4Reference = record.grid.find(
    (point) => point.candidate_count === 512 && point.decoy_rows_per_predicate === 512,
  )?.chunked_statistics_order;
  if (
    budgetControl?.attempt_limit !== 4 ||
    budgetControl?.candidate_count !== 512 ||
    budgetControl?.decoy_rows_per_predicate !== 512 ||
    cap4Source?.constraint_state !== "failed" ||
    cap4Source?.terminal_action !== "INCOMPLETE_EXECUTION" ||
    cap4Source?.answer_count !== 0 ||
    cap4Source?.transport_dispatches !== 4 ||
    cap4Source?.denied_before_dispatch !== 1 ||
    cap4Source?.trace_validation_error_count !== 0 ||
    cap4Source?.direct_fallback_calls !== 0 ||
    cap4Planned?.constraint_state !== "complete" ||
    cap4Planned?.terminal_action !== "Stop" ||
    cap4Planned?.attempt_limit !== 4 ||
    cap4Planned?.transport_dispatches !== 4 ||
    cap4Planned?.denied_before_dispatch !== 0 ||
    cap4Planned?.trace_validation_error_count !== 0 ||
    cap4Planned?.direct_fallback_calls !== 0 ||
    cap4Planned?.answer_ids_sha256 !== cap4Reference?.answer_ids_sha256 ||
    budgetControl.source_order_final_attempt?.outcome !== "denied_before_dispatch" ||
    budgetControl.source_order_final_attempt?.reservation_made !== false ||
    budgetControl.statistics_answers_match_five_call_reference !== true
  ) {
    throw new TypeError("Four-call budget control failed its completion or fail-closed contract");
  }

  const seen = new Set();
  for (const point of record.grid) {
    const key = `${point.candidate_count}:${point.decoy_rows_per_predicate}`;
    if (!CANDIDATES.includes(point.candidate_count) || !DECOYS.includes(point.decoy_rows_per_predicate) || seen.has(key)) {
      throw new TypeError("Planner ablation matrix has an unexpected or duplicate point");
    }
    seen.add(key);
    const { unbound_reference: unbound, chunked_source_order: source, chunked_statistics_order: planned, comparison } = point;
    for (const [scenario, shouldHaveStats, expectedOrder] of [
      [unbound, false, SOURCE_ORDER],
      [source, false, SOURCE_ORDER],
      [planned, true, STATISTICS_ORDER],
    ]) {
      if (
        scenario.path_candidate_count !== point.candidate_count ||
        scenario.reasoner_candidate_count !== point.candidate_count ||
        scenario.constraint_state !== "complete" ||
        scenario.terminal_action !== "Stop" ||
        scenario.direct_fallback_calls !== 0 ||
        scenario.trace_validation_error_count !== 0 ||
        !scenario.all_answer_rows_retain_path_lineage ||
        !scenario.all_requests_completed ||
        scenario.denied_before_dispatch !== 0 ||
        scenario.transport_dispatches !== scenario.reserved_sparql_attempts ||
        scenario.transport_dispatches > record.fixture.shared_request_cap ||
        JSON.stringify(scenario.planner_relation_order) !== JSON.stringify(expectedOrder) ||
        (shouldHaveStats ? !scenario.planner_hint_source.includes("statistics_for") : scenario.planner_hint_source !== "none") ||
        scenario.trace_event_counts?.length !== 2 ||
        scenario.trace_event_counts.some((count) => !Number.isInteger(count) || count < 2)
      ) {
        throw new TypeError(`Missing CoR, planner, trace, or budget evidence at ${key}`);
      }
    }
    const rowSavings = source.terminal_returned_rows - planned.terminal_returned_rows;
    const callSavings = source.transport_dispatches - planned.transport_dispatches;
    if (
      !comparison.same_answer_ids ||
      !comparison.same_answer_row_multiplicity ||
      !comparison.same_lineage_shape ||
      unbound.answer_ids_sha256 !== source.answer_ids_sha256 ||
      source.answer_ids_sha256 !== planned.answer_ids_sha256 ||
      unbound.answer_multiplicity_sha256 !== planned.answer_multiplicity_sha256 ||
      unbound.lineage_shape_sha256 !== planned.lineage_shape_sha256 ||
      unbound.answer_row_count !== planned.answer_row_count ||
      comparison.statistics_order_rows_saved_vs_source_order !== rowSavings ||
      comparison.statistics_order_calls_saved_vs_source_order !== callSavings ||
      rowSavings < 0 || callSavings < 0
    ) {
      throw new TypeError(`Statistics order changed answers or has inconsistent metrics at ${key}`);
    }
  }
  if (seen.size !== CANDIDATES.length * DECOYS.length) throw new TypeError("Planner ablation grid is incomplete");
  return record;
}

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = String(text);
  return item;
}

function traceDisclosure(label, events) {
  const details = node("details", "card");
  details.append(node("summary", "", label));
  const pre = node("pre", "");
  details.append(pre);
  details.addEventListener("toggle", () => {
    if (details.open && pre.textContent === "") pre.textContent = JSON.stringify(events, null, 2);
  });
  return details;
}

function render(record) {
  const data = summarizeCorPlannerOrderAblation(record);
  const status = document.querySelector("#planner-status");
  const summary = document.querySelector("#planner-summary");
  const rows = document.querySelector("#planner-results");
  const budgetRows = document.querySelector("#budget-results");
  const traceButton = document.querySelector("#load-planner-trace");
  const tracePanel = document.querySelector("#planner-trace");
  const largest = data.grid.find((point) => point.candidate_count === 512 && point.decoy_rows_per_predicate === 512);
  const rowSavings = data.grid.map((point) => point.comparison.statistics_order_rows_saved_vs_source_order);
  const minSaved = Math.min(...rowSavings);
  const maxSaved = Math.max(...rowSavings);
  summary.replaceChildren(
    node(
      "p",
      "question",
      `At 512 candidates with 512 decoys per predicate, exact fixture statistics changed the order to profession → nationality, reducing returned terminal rows from ${largest.chunked_source_order.terminal_returned_rows} to ${largest.chunked_statistics_order.terminal_returned_rows} and calls from ${largest.chunked_source_order.transport_dispatches} to ${largest.chunked_statistics_order.transport_dispatches}, with the same ${largest.chunked_statistics_order.answer_count} answers.`,
    ),
    node(
      "p",
      "caveat",
      `Across the grid, statistics-guided order saves ${minSaved}–${maxSaved} local terminal rows; it saves one call at 384 and 512 candidates. Under a four-call cap at 512 candidates, source order is denied before its last chunk and emits no answer; statistics order completes and preserves all ${data.budget_control.statistics_order.answer_count} reference answers. These exact statistics come from the full synthetic graph. A live endpoint estimator may be unavailable, stale, or approximate, and these measurements do not establish remote cost or benchmark accuracy.`,
    ),
  );
  rows.replaceChildren();
  for (const point of data.grid) {
    const row = node("tr");
    const values = [
      point.candidate_count,
      point.decoy_rows_per_predicate,
      point.unbound_reference.terminal_returned_rows,
      point.chunked_source_order.terminal_returned_rows,
      point.chunked_statistics_order.terminal_returned_rows,
      `${point.unbound_reference.transport_dispatches} / ${point.chunked_source_order.transport_dispatches} / ${point.chunked_statistics_order.transport_dispatches}`,
      point.comparison.statistics_order_rows_saved_vs_source_order,
      point.comparison.statistics_order_calls_saved_vs_source_order,
      point.chunked_statistics_order.answer_count,
    ];
    for (const value of values) row.append(node("td", "", value));
    rows.append(row);
  }
  budgetRows.replaceChildren();
  for (const [label, scenario] of [
    ["Chunked source order", data.budget_control.source_order],
    ["Chunked statistics order", data.budget_control.statistics_order],
  ]) {
    const row = node("tr");
    for (const value of [
      label,
      scenario.planner_relation_order.join(" → "),
      scenario.attempt_limit,
      scenario.transport_dispatches,
      scenario.denied_before_dispatch,
      scenario.answer_count,
      scenario.terminal_action,
    ]) row.append(node("td", "", value));
    budgetRows.append(row);
  }

  traceButton.addEventListener("click", async () => {
    traceButton.disabled = true;
    traceButton.textContent = "Loading validated trace…";
    try {
      const response = await fetch(`./${data.trace_artifact}`, { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const full = await response.json();
      const [scenario] = full.scenarios ?? [];
      const terminalTrace = scenario?.execution_traces?.[1];
      const planEvent = terminalTrace?.find((event) => event.event_type === "plan_decision");
      if (
        full.schema !== "cor-relational-planner-order-traces.v1" ||
        full.dataset_scope !== SCOPE ||
        JSON.stringify(full.external_requests) !== JSON.stringify({ graph: 0, openai: 0, sparql: 0 }) ||
        full.fixture_point?.candidate_count !== 512 ||
        full.fixture_point?.decoy_rows_per_predicate !== 512 ||
        full.scenarios.length !== 1 ||
        scenario.scenario_id !== data.budget_control.statistics_order.scenario_id ||
        JSON.stringify(scenario.planner_relation_order) !== JSON.stringify(STATISTICS_ORDER) ||
        JSON.stringify(scenario.trace_validation_errors) !== JSON.stringify([[], []]) ||
        scenario.execution_traces.length !== 2 ||
        JSON.stringify(planEvent?.relation_order) !== JSON.stringify(STATISTICS_ORDER) ||
        !String(planEvent?.hint_source).includes("statistics_for") ||
        scenario.request_attempts.length !== scenario.transport_dispatches ||
        scenario.request_attempts.some((attempt) => attempt.outcome !== "completed")
      ) {
        throw new TypeError("Full planner trace does not match the validated summary");
      }
      tracePanel.hidden = false;
      tracePanel.replaceChildren(
        traceDisclosure("CoR path execution", scenario.execution_traces[0]),
        traceDisclosure("Statistics-ordered terminal execution", terminalTrace),
      );
      traceButton.textContent = "Validated execution trace loaded";
    } catch (error) {
      status.textContent = "The full planner trace could not be validated.";
      status.classList.add("error");
      traceButton.disabled = false;
      traceButton.textContent = "Retry loading full trace";
    }
  });
  status.textContent = "Ten offline CoR comparisons loaded; answer, lineage, budget, and planner checks passed.";
}

if (typeof document !== "undefined") {
  fetch("./cor-planner-order.v1.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    })
    .then(render)
    .catch((error) => {
      const status = document.querySelector("#planner-status");
      const panel = document.querySelector("#planner-error");
      status.textContent = "Planner ablation evidence did not load.";
      panel.hidden = false;
      panel.textContent = error instanceof Error ? error.message : String(error);
    });
}
