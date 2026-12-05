const SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts";
const PROFILES = ["feedback_gain", "feedback_neutral", "feedback_tie"];
const STRATEGIES = ["static", "path_conditioned", "iterative_feedback"];
const ANSWER_FIELDS = ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"];

function same(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

function scenarioKey(profile, strategy) {
  return `${profile}_${strategy}_cap6`;
}

export function validateFourConstraintFeedback(record) {
  const expectedKeys = [
    ...PROFILES.flatMap((profile) => STRATEGIES.map((strategy) => scenarioKey(profile, strategy))),
    "feedback_gain_biased_feedback_cap6",
    "feedback_gain_iterative_cap5",
  ].sort();
  if (
    record?.schema !== "cor-four-constraint-feedback.v1" ||
    record.dataset_scope !== SCOPE ||
    !same(record.external_requests, { graph: 0, openai: 0, sparql: 0 })
  ) throw new TypeError("Evidence must be synthetic and offline");
  if (
    record.fixture?.path_candidates !== 512 ||
    record.fixture?.constraint_count !== 4 ||
    record.fixture?.triple_count !== 2560 ||
    record.fixture?.complete_call_cap !== 6 ||
    !same(Object.keys(record.scenarios ?? {}).sort(), expectedKeys) ||
    !/^[0-9a-f]{64}$/.test(record.trace_record_sha256 ?? "")
  ) throw new TypeError("Fixture, scenario set, or trace digest is incomplete");

  for (const profile of PROFILES) {
    const items = STRATEGIES.map((strategy) => record.scenarios[scenarioKey(profile, strategy)]);
    for (const item of items) {
      if (
        item.constraint_state !== "complete" ||
        item.transport_dispatches !== 6 ||
        item.attempt_limit !== 6 ||
        item.denied_before_dispatch !== 0 ||
        item.trace_validation_errors.some((errors) => errors.length !== 0) ||
        item.direct_fallback_calls !== 0 ||
        !same(item.external_requests, { graph: 0, openai: 0, sparql: 0 })
      ) throw new TypeError(`Scenario ${item.scenario_id} is incomplete or not offline`);
    }
    for (const field of ANSWER_FIELDS) {
      if (new Set(items.map((item) => item[field])).size !== 1) {
        throw new TypeError(`${profile} strategies differ in ${field}`);
      }
    }
  }

  const expectedRows = {
    feedback_gain: [122, 112, 72],
    feedback_neutral: [214, 64, 64],
    feedback_tie: [235, 95, 95],
  };
  const expectedOverlaps = {
    feedback_gain: [20, 40, 30],
    feedback_neutral: [35, 10, 20],
    feedback_tie: [15, 15, 15],
  };
  for (const [profile, expected] of Object.entries(expectedRows)) {
    const actual = STRATEGIES.map((strategy) => record.scenarios[scenarioKey(profile, strategy)].terminal_returned_rows);
    if (!same(actual, expected)) throw new TypeError(`${profile} returned-row comparison is inconsistent`);
    const profileSummary = record.profiles?.[profile];
    if (
      !profileSummary ||
      !same([
        profileSummary.profession_in_department,
        profileSummary.nationality_in_department,
        profileSummary.region_in_department,
      ], expectedOverlaps[profile]) ||
      profileSummary.path_conditioned_rows !== expected[1] ||
      profileSummary.iterative_rows !== expected[2]
    ) throw new TypeError(`${profile} overlap or profile summary is inconsistent`);
  }

  const gainPath = record.scenarios.feedback_gain_path_conditioned_cap6;
  const gainIterative = record.scenarios.feedback_gain_iterative_feedback_cap6;
  const biased = record.scenarios.feedback_gain_biased_feedback_cap6;
  const capped = record.scenarios.feedback_gain_iterative_cap5;
  if (
    gainPath.estimator_graph_passes !== 2 ||
    gainIterative.estimator_graph_passes !== 4 ||
    !same(gainIterative.executed_relation_order, ["rel.department", "rel.profession", "rel.region", "rel.nationality"]) ||
    !same(gainIterative.adaptive_replan_by_step.map((step) => step.input_row_count), [512, 50, 20, 1]) ||
    biased.terminal_returned_rows !== 91 ||
    ANSWER_FIELDS.some((field) => biased[field] !== gainIterative[field]) ||
    capped.transport_dispatches !== 5 ||
    capped.denied_before_dispatch !== 1 ||
    capped.constraint_state === "complete" ||
    capped.answer_count !== 0 ||
    capped.direct_fallback_calls !== 0 ||
    !record.comparison?.all_traces_validate ||
    !record.comparison?.cap_five_fails_closed
  ) throw new TypeError("Replanning, adverse-estimate, or cap-control comparison is inconsistent");
  return record;
}

export function buildFourConstraintTableRows(record) {
  return PROFILES.map((profile) => {
    const path = record.scenarios[scenarioKey(profile, "path_conditioned")];
    const iterative = record.scenarios[scenarioKey(profile, "iterative_feedback")];
    const overlap = record.profiles[profile];
    return [
      profile.replace("feedback_", ""),
      `${overlap.profession_in_department} / ${overlap.nationality_in_department} / ${overlap.region_in_department}`,
      path.terminal_returned_rows,
      iterative.terminal_returned_rows,
      iterative.terminal_returned_rows - path.terminal_returned_rows,
      `${path.estimator_graph_passes} → ${iterative.estimator_graph_passes}`,
      `${path.transport_dispatches} / ${iterative.transport_dispatches}`,
    ];
  });
}

function renderSummary(record) {
  const tbody = document.querySelector("#four-results");
  tbody.replaceChildren();
  for (const values of buildFourConstraintTableRows(record)) {
    const row = node("tr");
    for (const value of values) row.append(node("td", "", value));
    tbody.append(row);
  }

  const pathRows = record.scenarios.feedback_gain_path_conditioned_cap6.terminal_returned_rows;
  const iterRows = record.scenarios.feedback_gain_iterative_feedback_cap6.terminal_returned_rows;
  document.querySelector("#four-callout").textContent =
    `On the gain profile, two feedback decisions reduce local terminal rows by ${pathRows - iterRows} (${((pathRows - iterRows) / pathRows * 100).toFixed(2)}%) without adding transport calls. Neutral and tie profiles save no rows; iterative estimation adds two local graph passes.`;

  const biased = record.scenarios.feedback_gain_biased_feedback_cap6;
  const capped = record.scenarios.feedback_gain_iterative_cap5;
  document.querySelector("#four-controls").textContent =
    `Exact feedback returns ${iterRows} rows. The deliberately wrong second estimate returns ${biased.terminal_returned_rows} (+${biased.terminal_returned_rows - iterRows}) with the same answer and lineage digests. At a five-call cap, dispatch six is denied: ${capped.answer_count} answers, ${capped.terminal_returned_rows} partial rows, and no fallback.`;
}

async function decompressGzip(bytes) {
  if (typeof DecompressionStream !== "function") throw new Error("This browser does not support gzip stream decompression.");
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

function hex(bytes) {
  return [...new Uint8Array(bytes)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function validateFourConstraintTraceArchive(bytes, summary) {
  if (!globalThis.crypto?.subtle) throw new Error("Web Crypto is unavailable; serve this page from localhost or HTTPS.");
  const uncompressed = await decompressGzip(bytes);
  const digest = hex(await crypto.subtle.digest("SHA-256", uncompressed));
  if (digest !== summary.trace_record_sha256) throw new TypeError("Trace archive SHA-256 does not match the summary");
  const traces = JSON.parse(new TextDecoder().decode(uncompressed));
  if (
    traces.schema !== "cor-four-constraint-feedback-traces.v1" ||
    traces.dataset_scope !== SCOPE ||
    !same(traces.external_requests, { graph: 0, openai: 0, sparql: 0 }) ||
    !same(Object.keys(traces.scenarios ?? {}).sort(), Object.keys(summary.scenarios).sort())
  ) throw new TypeError("Trace archive has an invalid schema, scope, or scenario set");

  let eventCount = 0;
  for (const [key, item] of Object.entries(summary.scenarios)) {
    const runs = traces.scenarios[key];
    if (!Array.isArray(runs) || runs.length !== 2 || item.trace_validation_errors.some((errors) => errors.length)) {
      throw new TypeError(`Validated path and terminal traces are missing for ${key}`);
    }
    const count = runs.reduce((sum, events) => sum + events.length, 0);
    if (count !== item.trace_event_count) throw new TypeError(`${key} trace event count does not match the summary`);
    for (const events of runs) {
      if (!events.some((event) => event.event_type === "case_end")) throw new TypeError(`${key} trace has no terminal case event`);
    }
    if (!runs[1].some((event) => event.event_type === "terminal_selection")) {
      throw new TypeError(`${key} terminal trace lacks selection evidence`);
    }
    eventCount += count;
  }
  const cards = typeof document === "undefined" ? null : document.querySelector("#four-trace-cards");
  if (cards) {
    cards.replaceChildren();
    for (const [key, item] of Object.entries(summary.scenarios)) {
      const card = node("article");
      card.append(node("h3", "", key.replaceAll("_", " ")),
        node("p", "", `${item.trace_event_count} validated events · ${item.trace_events_sha256}`));
      cards.append(card);
    }
  }
  return { digest, eventCount, scenarios: Object.keys(traces.scenarios).length };
}

async function loadPage() {
  const status = document.querySelector("#four-status");
  const error = document.querySelector("#four-error");
  const response = await fetch("./cor-four-constraint-feedback.v1.json", { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const summary = validateFourConstraintFeedback(await response.json());
  renderSummary(summary);
  status.textContent = "Four-constraint row, answer, and lineage comparisons validated.";

  const button = document.querySelector("#verify-four-traces");
  button.addEventListener("click", async () => {
    const traceStatus = document.querySelector("#four-trace-status");
    button.disabled = true;
    traceStatus.textContent = "Decompressing and validating all eleven path and terminal trace pairs…";
    try {
      const traceResponse = await fetch("./cor-four-constraint-feedback-traces.v1.json.gz", { cache: "no-store" });
      if (!traceResponse.ok) throw new Error(`HTTP ${traceResponse.status}`);
      const result = await validateFourConstraintTraceArchive(await traceResponse.arrayBuffer(), summary);
      traceStatus.textContent = `Verified ${result.scenarios} scenarios and ${result.eventCount} trace events. SHA-256 ${result.digest}.`;
    } catch (caught) {
      traceStatus.textContent = `Trace verification failed: ${caught.message}`;
      button.disabled = false;
    }
  });
}

if (typeof document !== "undefined") {
  loadPage().catch((caught) => {
    document.querySelector("#four-status").textContent = "Four-constraint evidence could not be validated.";
    const error = document.querySelector("#four-error");
    error.textContent = caught.message;
    error.hidden = false;
  });
}
