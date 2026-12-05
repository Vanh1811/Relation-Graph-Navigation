const SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts";
const PATTERNS = ["feedback_gain", "feedback_neutral", "feedback_tie"];
const STRATEGIES = ["static", "path_conditioned", "iterative_feedback"];

function same(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

export function validateFeedbackSweep(record) {
  const requiredScenarios = [
    ...PATTERNS.flatMap((pattern) => STRATEGIES.map((strategy) => `${pattern}_${strategy}`)),
    "feedback_neutral_biased_feedback",
  ];
  if (
    record?.schema !== "cor-iterative-feedback-sweep.v1" ||
    record.dataset_scope !== SCOPE ||
    !same(record.external_requests, { graph: 0, openai: 0, sparql: 0 })
  ) throw new TypeError("Sweep evidence must be synthetic and offline");
  if (
    record.fixture?.path_candidates !== 512 ||
    record.fixture?.triple_count !== 2048 ||
    record.fixture?.request_cap !== 5 ||
    record.fixture?.constraints?.length !== 3 ||
    !requiredScenarios.every((key) => record.scenarios?.[key]) ||
    !/^[0-9a-f]{64}$/.test(record.trace_record_sha256 ?? "")
  ) throw new TypeError("Sweep fixture, scenario set, or trace digest is incomplete");

  for (const pattern of PATTERNS) {
    const items = STRATEGIES.map((strategy) => record.scenarios[`${pattern}_${strategy}`]);
    for (const item of items) {
      if (
        item.transport_dispatches !== 5 ||
        item.attempt_limit !== 5 ||
        item.denied_before_dispatch !== 0 ||
        item.trace_validation_errors.some((errors) => errors.length !== 0) ||
        item.direct_fallback_calls !== 0 ||
        item.external_requests?.graph !== 0 ||
        item.external_requests?.openai !== 0 ||
        item.external_requests?.sparql !== 0
      ) throw new TypeError(`Scenario ${item.scenario_id} is incomplete or not offline`);
    }
    for (const field of ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"]) {
      if (new Set(items.map((item) => item[field])).size !== 1) {
        throw new TypeError(`${pattern} strategies differ in ${field}`);
      }
    }
  }

  if (
    record.scenarios.feedback_gain_path_conditioned.terminal_returned_rows !== 96 ||
    record.scenarios.feedback_gain_iterative_feedback.terminal_returned_rows !== 52 ||
    record.scenarios.feedback_neutral_path_conditioned.terminal_returned_rows !== 52 ||
    record.scenarios.feedback_neutral_iterative_feedback.terminal_returned_rows !== 52 ||
    record.scenarios.feedback_tie_path_conditioned.terminal_returned_rows !== 80 ||
    record.scenarios.feedback_tie_iterative_feedback.terminal_returned_rows !== 80 ||
    !record.comparison?.initial_bound_statistics_are_reused ||
    !record.comparison?.iterative_feedback_skips_single_candidate_estimation ||
    !record.comparison?.iterative_feedback_uses_one_additional_batch_pass ||
    !record.comparison?.all_traces_validate
  ) throw new TypeError("Recorded overlap or estimator-work comparison did not pass");

  const exact = record.scenarios.feedback_neutral_path_conditioned;
  const biased = record.scenarios.feedback_neutral_biased_feedback;
  if (
    exact.terminal_returned_rows !== 52 ||
    biased.terminal_returned_rows !== 96 ||
    ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"].some(
      (field) => exact[field] !== biased[field],
    )
  ) throw new TypeError("Biased feedback control is inconsistent with the exact run");
  return record;
}

function renderSummary(record) {
  const tbody = document.querySelector("#sweep-results");
  tbody.replaceChildren();
  for (const pattern of PATTERNS) {
    const staticRun = record.scenarios[`${pattern}_static`];
    const path = record.scenarios[`${pattern}_path_conditioned`];
    const iterative = record.scenarios[`${pattern}_iterative_feedback`];
    const row = node("tr");
    for (const value of [
      pattern.replace("feedback_", ""),
      `${staticRun.overlap_counts.profession_in_department} / ${staticRun.overlap_counts.nationality_in_department}`,
      staticRun.terminal_returned_rows,
      path.terminal_returned_rows,
      iterative.terminal_returned_rows,
      `${path.estimator_graph_passes} → ${iterative.estimator_graph_passes}`,
      "5 / 5",
    ]) row.append(node("td", "", value));
    tbody.append(row);
  }

  const gain = record.scenarios.feedback_gain_path_conditioned.terminal_returned_rows;
  const improved = record.scenarios.feedback_gain_iterative_feedback.terminal_returned_rows;
  document.querySelector("#sweep-callout").textContent =
    `On the gain pattern, feedback saves ${gain - improved} returned rows (${((gain - improved) / gain * 100).toFixed(2)}%). Neutral and tie patterns save zero rows. The estimator uses one additional batched graph pass, so the feedback option remains opt-in pending production cost evidence.`;

  const exact = record.scenarios.feedback_neutral_path_conditioned;
  const biased = record.scenarios.feedback_neutral_biased_feedback;
  document.querySelector("#biased-result").textContent =
    `Neutral overlap with exact estimates: ${exact.terminal_returned_rows} terminal rows. Deliberately biased feedback: ${biased.terminal_returned_rows} rows. Both preserve answer ID, multiplicity, and lineage-shape digests; the biased estimate adds ${biased.terminal_returned_rows - exact.terminal_returned_rows} local rows.`;
}

async function decompressGzip(bytes) {
  if (typeof DecompressionStream !== "function") {
    throw new Error("This browser does not support gzip stream decompression.");
  }
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

function hex(bytes) {
  return [...new Uint8Array(bytes)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function validateTraceArchive(bytes, summary) {
  if (!globalThis.crypto?.subtle) throw new Error("Web Crypto is unavailable; serve this page from localhost or HTTPS.");
  const uncompressed = await decompressGzip(bytes);
  const digest = hex(await crypto.subtle.digest("SHA-256", uncompressed));
  if (digest !== summary.trace_record_sha256) throw new TypeError("Trace archive SHA-256 does not match the summary");
  const traces = JSON.parse(new TextDecoder().decode(uncompressed));
  if (
    traces.schema !== "cor-iterative-feedback-sweep-traces.v1" ||
    traces.dataset_scope !== SCOPE ||
    !same(traces.external_requests, { graph: 0, openai: 0, sparql: 0 })
  ) throw new TypeError("Trace archive has an invalid schema, scope, or external-request record");

  const cards = document.querySelector("#trace-cards");
  cards.replaceChildren();
  let eventCount = 0;
  for (const [key, item] of Object.entries(summary.scenarios)) {
    const executions = traces.scenarios?.[key];
    if (!Array.isArray(executions) || executions.length !== 2 || item.trace_validation_errors.some((errors) => errors.length)) {
      throw new TypeError(`Trace execution evidence is missing for ${key}`);
    }
    const count = executions.reduce((sum, events) => sum + events.length, 0);
    eventCount += count;
    const terminal = executions[1];
    for (const type of ["query_completed", "branch_merge", "terminal_selection"]) {
      if (!terminal.some((event) => event.event_type === type)) {
        throw new TypeError(`${key} lacks terminal ${type} evidence`);
      }
    }
    const card = node("article");
    card.append(
      node("h3", "", key.replaceAll("_", " ")),
      node("p", "", `${count} trace events · ${item.trace_events_sha256}`),
    );
    cards.append(card);
  }
  const expectedCount = Object.values(summary.scenarios).reduce((sum, item) => sum + item.trace_event_count, 0);
  if (eventCount !== expectedCount) throw new TypeError("Trace event counts do not match the summary");
  return { digest, eventCount, scenarios: Object.keys(traces.scenarios).length };
}

async function loadPage() {
  const status = document.querySelector("#sweep-status");
  const error = document.querySelector("#sweep-error");
  const response = await fetch("./cor-feedback-sweep.v1.json", { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const record = validateFeedbackSweep(await response.json());
  renderSummary(record);
  status.textContent = "Three overlap patterns and the adverse-estimate control validated.";

  const button = document.querySelector("#verify-traces");
  button.addEventListener("click", async () => {
    const traceStatus = document.querySelector("#trace-status");
    button.disabled = true;
    traceStatus.textContent = "Decompressing and verifying the full execution archive…";
    try {
      const traceResponse = await fetch("./cor-feedback-sweep-traces.v1.json.gz", { cache: "no-store" });
      if (!traceResponse.ok) throw new Error(`HTTP ${traceResponse.status}`);
      const result = await validateTraceArchive(await traceResponse.arrayBuffer(), record);
      traceStatus.textContent = `Verified ${result.scenarios} scenarios, ${result.eventCount} trace events. SHA-256 ${result.digest}.`;
    } catch (verifyError) {
      traceStatus.textContent = verifyError instanceof Error ? verifyError.message : String(verifyError);
    } finally {
      button.disabled = false;
    }
  });
}

if (typeof document !== "undefined") {
  loadPage().catch((error) => {
    const status = document.querySelector("#sweep-status");
    const panel = document.querySelector("#sweep-error");
    status.textContent = "Sweep evidence did not load.";
    panel.hidden = false;
    panel.textContent = error instanceof Error ? error.message : String(error);
  });
}
