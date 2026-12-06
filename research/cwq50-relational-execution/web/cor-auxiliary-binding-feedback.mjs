const $ = (selector) => document.querySelector(selector);

function cell(text) {
  const element = document.createElement("td");
  element.textContent = text;
  return element;
}

function renderStrategy(label, result) {
  const row = document.createElement("tr");
  const secondBatch = result.statistics_inputs[1];
  const effectiveVariables = secondBatch.effective_binding_variables.join(" + ");
  row.append(
    cell(label),
    cell(effectiveVariables),
    cell(`${result.feedback_estimates["rel.b"]} / ${result.feedback_estimates["rel.c"]}`),
    cell(result.executed_relation_order.join(" → ")),
    cell(String(result.intermediate_rows_after_each_join[1])),
    cell(result.statistics_triple_visits.toLocaleString()),
    cell(String(result.terminal_row_count)),
  );
  $("#aux-results").append(row);
}

function hex(bytes) {
  return [...new Uint8Array(bytes)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function loadSummary() {
  const response = await fetch(new URL("./cor-auxiliary-binding-feedback.v1.json", import.meta.url));
  if (!response.ok) throw new Error(`Summary request returned ${response.status}`);
  const summary = await response.json();
  if (
    summary.schema !== "cor-auxiliary-binding-feedback.v1" ||
    summary.fixture.triples !== 171 ||
    summary.fixture.constraint_count !== 3 ||
    summary.fixture.external_requests.graph !== 0 ||
    summary.fixture.external_requests.openai !== 0 ||
    summary.fixture.external_requests.sparql !== 0
  ) {
    throw new Error("Shared-binding summary has an unexpected scope or schema");
  }
  const answerOnly = summary.strategies.answer_only_estimates;
  const shared = summary.strategies.shared_variable_estimates;
  renderStrategy("Answer-only estimates", answerOnly);
  renderStrategy("Shared-variable estimates", shared);
  const comparison = summary.comparison;
  if (
    !comparison.terminal_rows_equal ||
    !comparison.terminal_answers_and_multiplicity_equal ||
    !comparison.terminal_bindings_equal ||
    comparison.second_join_rows_saved !== 5
  ) {
    throw new Error("Shared-binding summary failed its terminal-parity checks");
  }
  $("#aux-callout").textContent = `Conditioning on answer + organization changes the second estimates from B/C ${comparison.answer_only_second_feedback_estimates["rel.b"]}/${comparison.answer_only_second_feedback_estimates["rel.c"]} to ${comparison.shared_variable_second_feedback_estimates["rel.b"]}/${comparison.shared_variable_second_feedback_estimates["rel.c"]}. The second join returns ${comparison.shared_variable_second_join_rows} rows instead of ${comparison.answer_only_second_join_rows}; both runs finish with the same ${shared.terminal_row_count} bindings and emitted answer. Estimator visits and adapter query calls are equal.`;
  $("#aux-status").textContent = "Loaded the reproducible synthetic comparison; no external requests were made.";
  return summary;
}

async function verifyTraces(summary) {
  const button = $("#verify-aux-traces");
  const status = $("#aux-trace-status");
  button.disabled = true;
  status.textContent = "Loading and verifying complete trace records…";
  try {
    const response = await fetch(new URL("./cor-auxiliary-binding-feedback-traces.v1.json.gz", import.meta.url));
    if (!response.ok) throw new Error(`Trace request returned ${response.status}`);
    const compressed = await response.arrayBuffer();
    const stream = new Blob([compressed]).stream().pipeThrough(new DecompressionStream("gzip"));
    const bytes = await new Response(stream).arrayBuffer();
    const digest = hex(await crypto.subtle.digest("SHA-256", bytes));
    if (digest !== summary.trace_record_sha256 || bytes.byteLength !== summary.trace_record_bytes) {
      throw new Error("Trace archive digest or byte count does not match the summary");
    }
    const record = JSON.parse(new TextDecoder().decode(bytes));
    if (
      record.schema !== "cor-auxiliary-binding-feedback-traces.v1" ||
      Object.keys(record.scenarios).sort().join(",") !== "answer_only_estimates,shared_variable_estimates"
    ) {
      throw new Error("Trace archive has an unexpected schema or scenario set");
    }
    for (const [name, events] of Object.entries(record.scenarios)) {
      const plan = events.find((event) => event.event_type === "plan_decision");
      if (!plan || plan.adaptive_replan_by_step.length !== 3) throw new Error(`Malformed trace: ${name}`);
      const candidates = plan.adaptive_replan_by_step[1].candidates;
      if (candidates.some((candidate) => candidate.bound_statistics_input_variables.join(",") !== "answer,organization")) {
        throw new Error(`Missing requested binding variables in trace: ${name}`);
      }
    }
    status.textContent = `Verified both complete trace records; SHA-256 ${digest} matches.`;
  } catch (error) {
    status.textContent = error instanceof Error ? error.message : String(error);
  } finally {
    button.disabled = false;
  }
}

try {
  const summary = await loadSummary();
  $("#verify-aux-traces").addEventListener("click", () => verifyTraces(summary));
} catch (error) {
  $("#aux-status").textContent = "Could not load the synthetic shared-binding summary.";
  const alert = $("#aux-error");
  alert.hidden = false;
  alert.textContent = error instanceof Error ? error.message : String(error);
}
