const SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts";
const COMPLETE_SCENARIOS = ["static", "stale_global", "path_conditioned", "iterative_feedback"];
const ALL_SCENARIOS = [...COMPLETE_SCENARIOS, "iterative_feedback_cap4"];

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

function same(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}

export function validateCorIterativeFeedback(record) {
  if (
    record?.schema !== "cor-iterative-feedback.v1" ||
    record.dataset_scope !== SCOPE ||
    !same(record.external_requests, { graph: 0, openai: 0, sparql: 0 })
  ) throw new TypeError("Iterative feedback evidence must be synthetic and offline");

  const fixture = record.fixture;
  const scenarios = record.scenarios;
  if (
    fixture?.path_candidates !== 512 ||
    fixture?.shared_request_cap !== 5 ||
    fixture?.answer_constraints?.length !== 3 ||
    !ALL_SCENARIOS.every((key) => scenarios?.[key])
  ) throw new TypeError("Iterative feedback fixture or scenario set is incomplete");

  const reference = scenarios.path_conditioned;
  for (const key of COMPLETE_SCENARIOS) {
    const item = scenarios[key];
    if (
      item.attempt_limit !== 5 ||
      item.transport_dispatches !== 5 ||
      item.denied_before_dispatch !== 0 ||
      item.constraint_state !== "complete" ||
      item.answer_count !== 1 ||
      item.direct_fallback_calls !== 0 ||
      !same(item.trace_validation_errors, [[], []])
    ) throw new TypeError(`Complete scenario ${key} is incomplete or invalid`);
    for (const field of ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"]) {
      if (item[field] !== reference[field]) throw new TypeError("Complete plans changed answers or provenance shape");
    }
  }

  const iterative = scenarios.iterative_feedback;
  const pathConditioned = scenarios.path_conditioned;
  if (
    !same(pathConditioned.executed_relation_order, ["rel.department", "rel.nationality", "rel.profession"]) ||
    !same(iterative.executed_relation_order, ["rel.department", "rel.profession", "rel.nationality"]) ||
    pathConditioned.terminal_returned_rows !== 96 ||
    iterative.terminal_returned_rows !== 52 ||
    record.comparison?.iterative_terminal_row_reduction_vs_path_conditioned !== 0.458333 ||
    !same(iterative.adaptive_replan_by_step.map((step) => step.input_row_count), [512, 50, 1]) ||
    !same(iterative.adaptive_replan_by_step.map((step) => step.output_row_count), [50, 1, 1])
  ) throw new TypeError("Observed-binding feedback result does not match the recorded estimates");

  const denied = scenarios.iterative_feedback_cap4;
  if (
    denied.attempt_limit !== 4 || denied.transport_dispatches !== 4 ||
    denied.denied_before_dispatch !== 1 || denied.constraint_state === "complete" ||
    denied.terminal_action !== "INCOMPLETE_EXECUTION" || denied.answer_count !== 0 ||
    denied.direct_fallback_calls !== 0 || !same(denied.trace_validation_errors, [[], []]) ||
    denied.request_attempts.at(-1)?.outcome !== "denied_before_dispatch" ||
    denied.request_attempts.at(-1)?.reservation_made !== false
  ) throw new TypeError("The cap-four scenario did not fail closed before dispatch");

  if (
    record.comparison?.all_complete_answer_ids_match !== true ||
    record.comparison?.all_complete_answer_multiplicities_match !== true ||
    record.comparison?.all_complete_lineage_shapes_match !== true ||
    record.comparison?.cap_four_fails_closed !== true
  ) throw new TypeError("The recorded comparison checks did not pass");
  return record;
}

function renderSummary(data) {
  const summary = document.querySelector("#feedback-summary");
  const tbody = document.querySelector("#feedback-results");
  summary.replaceChildren(
    node("p", "question", `Iterative feedback returns 52 local terminal rows versus 96 for one-shot path-conditioned planning (${(data.comparison.iterative_terminal_row_reduction_vs_path_conditioned * 100).toFixed(2)}% fewer) with the same five calls and answer.`),
    node("p", "caveat", "The statistics are exact in-memory fixture counts. Returned rows are local adapter evidence, not remote endpoint scan, transfer, latency, cost, or CWQ accuracy."),
  );
  tbody.replaceChildren();
  for (const key of COMPLETE_SCENARIOS) {
    const item = data.scenarios[key];
    const row = node("tr");
    for (const value of [
      key.replaceAll("_", " "),
      item.planner_relation_order.join(" → "),
      item.executed_relation_order.join(" → "),
      item.terminal_returned_rows,
      `${item.transport_dispatches} / ${item.attempt_limit}`,
      item.constraint_state,
      item.answer_count,
    ]) row.append(node("td", "", value));
    tbody.append(row);
  }
  const denied = data.scenarios.iterative_feedback_cap4;
  const row = node("tr", "incomplete-row");
  for (const value of [
    "iterative feedback cap 4",
    denied.planner_relation_order.join(" → "),
    denied.executed_relation_order.join(" → "),
    denied.terminal_returned_rows,
    `${denied.transport_dispatches} / ${denied.attempt_limit} · ${denied.denied_before_dispatch} denied`,
    denied.terminal_action,
    denied.answer_count,
  ]) row.append(node("td", "", value));
  tbody.append(row);
}

function renderTraceCards(traceRecord, summary) {
  const panel = document.querySelector("#feedback-traces");
  panel.replaceChildren();
  for (const key of ALL_SCENARIOS) {
    const runs = traceRecord.scenarios[key];
    const item = summary.scenarios[key];
    const terminal = runs?.[1];
    const plan = terminal?.find((event) => event.event_type === "plan_decision");
    const queries = (terminal ?? [])
      .filter((event) => event.event_type === "query_completed")
      .map((event) => ({
        relations: event.relation_ids.map((relation) => relation.relation_id),
        returned_rows: event.returned_row_count,
        state: event.completeness.state,
      }));
    if (
      !Array.isArray(runs) || runs.length !== 2 ||
      item.trace_validation_errors.some((errors) => errors.length !== 0) ||
      !terminal.some((event) => event.event_type === "terminal_selection") ||
      queries.length === 0
    ) throw new TypeError(`Full trace for ${key} is missing execution evidence`);

    const card = node("article", "scenario-card");
    card.append(
      node("h3", "", key.replaceAll("_", " ")),
      node("p", "", `${item.executed_relation_order.join(" → ")} · ${queries.length} completed query events · ${item.constraint_state}`),
    );
    const evidence = {
      planner_order: plan?.relation_order,
      query_events: queries,
      adaptive_replan_by_step: plan?.adaptive_replan_by_step ?? [],
      answer_ids_sha256: item.answer_ids_sha256,
      answer_multiplicity_sha256: item.answer_multiplicity_sha256,
      lineage_shape_sha256: item.lineage_shape_sha256,
      trace_validation_errors: item.trace_validation_errors,
    };
    card.append(node("pre", "", JSON.stringify(evidence, null, 2)));
    panel.append(card);
  }
  const download = node("a", "", "Download complete trace JSON");
  download.href = "./cor-iterative-feedback-traces.v1.json";
  download.download = "cor-iterative-feedback-traces.v1.json";
  panel.append(download);
  panel.hidden = false;
}

async function loadPage() {
  const status = document.querySelector("#feedback-status");
  const error = document.querySelector("#feedback-error");
  const response = await fetch("./cor-iterative-feedback.v1.json", { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const data = validateCorIterativeFeedback(await response.json());
  renderSummary(data);
  status.textContent = "Four complete orders and one denied-request control validated.";
  document.querySelector("#load-feedback-traces").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = "Loading complete traces…";
    try {
      const traceResponse = await fetch("./cor-iterative-feedback-traces.v1.json", { cache: "no-store" });
      if (!traceResponse.ok) throw new Error(`HTTP ${traceResponse.status}`);
      const full = await traceResponse.json();
      if (
        full.schema !== "cor-iterative-feedback-traces.v1" ||
        full.dataset_scope !== SCOPE ||
        !same(full.external_requests, { graph: 0, openai: 0, sparql: 0 }) ||
        !ALL_SCENARIOS.every((key) => full.scenarios?.[key])
      ) throw new TypeError("Trace artifact has an invalid schema or scope");
      renderTraceCards(full, data);
      button.textContent = "Complete traces validated";
    } catch (loadError) {
      status.textContent = "Complete traces could not be validated.";
      error.hidden = false;
      error.textContent = loadError instanceof Error ? loadError.message : String(loadError);
      button.disabled = false;
      button.textContent = "Retry loading complete traces";
    }
  });
}

if (typeof document !== "undefined") {
  loadPage().catch((error) => {
    const status = document.querySelector("#feedback-status");
    const panel = document.querySelector("#feedback-error");
    status.textContent = "Iterative feedback evidence did not load.";
    panel.hidden = false;
    panel.textContent = error instanceof Error ? error.message : String(error);
  });
}
