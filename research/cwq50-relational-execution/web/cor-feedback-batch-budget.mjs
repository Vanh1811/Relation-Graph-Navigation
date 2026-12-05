const $ = (selector) => document.querySelector(selector);

const modes = [
  ["independent", "Independent (20)"],
  ["nested", "Nested-positive (20)"],
  ["mixed", "Mixed (20)"],
];

function makeCell(text) {
  const cell = document.createElement("td");
  cell.textContent = text;
  return cell;
}

function formatDelta(value) {
  return `${value.wins} / ${value.ties} / ${value.regressions}; ${value.mean_rows_saved}`;
}

function appendResultRow(label, data) {
  const row = document.createElement("tr");
  row.append(
    makeCell(label),
    makeCell(formatDelta(data.rows_saved_cap0_vs_cap1)),
    makeCell(formatDelta(data.rows_saved_cap0_vs_cap2)),
    makeCell(formatDelta(data.incremental_rows_saved_by_second_batch)),
  );
  $("#batch-results").append(row);
}

function hex(bytes) {
  return [...new Uint8Array(bytes)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function loadSummary() {
  const response = await fetch(new URL("./cor-feedback-batch-budget.v1.json", import.meta.url));
  if (!response.ok) throw new Error(`Summary request returned ${response.status}`);
  const summary = await response.json();
  if (
    summary.schema !== "cor-feedback-batch-budget.v1" ||
    summary.fixture.total_fixtures !== 60 ||
    summary.external_requests.graph !== 0 ||
    summary.external_requests.openai !== 0 ||
    summary.external_requests.sparql !== 0
  ) {
    throw new Error("Batch-budget summary has an unexpected scope or schema");
  }
  for (const [mode, label] of modes) {
    appendResultRow(label, summary.comparison.by_overlap_mode[mode]);
  }
  appendResultRow("All (60)", {
    rows_saved_cap0_vs_cap1: summary.comparison.rows_saved_cap0_vs_cap1_overall,
    rows_saved_cap0_vs_cap2: summary.comparison.rows_saved_cap0_vs_cap2_overall,
    incremental_rows_saved_by_second_batch: summary.comparison.incremental_rows_saved_by_second_batch_overall,
  });

  const second = summary.comparison.incremental_rows_saved_by_second_batch_overall;
  const callout = $("#batch-callout");
  callout.textContent = `The second batch saved rows in ${second.wins} of 60 fixtures, tied in ${second.ties}, and regressed in ${second.regressions}. Its mean incremental reduction was ${second.mean_rows_saved} row per fixture; the largest was ${second.max_rows_saved}. It costs one extra local estimator pass.`;
  $("#batch-status").textContent = "Loaded 60 reproducible synthetic cases. All three batch limits complete under six calls.";
  return summary;
}

async function verifyTraces(summary) {
  const status = $("#batch-trace-status");
  const button = $("#verify-batch-traces");
  button.disabled = true;
  status.textContent = "Loading and checking representative traces…";
  try {
    const response = await fetch(new URL("./cor-feedback-batch-budget-traces.v1.json.gz", import.meta.url));
    if (!response.ok) throw new Error(`Trace request returned ${response.status}`);
    const compressed = await response.arrayBuffer();
    const stream = new Blob([compressed]).stream().pipeThrough(new DecompressionStream("gzip"));
    const bytes = await new Response(stream).arrayBuffer();
    const digest = hex(await crypto.subtle.digest("SHA-256", bytes));
    if (digest !== summary.representative_trace_record_sha256) {
      throw new Error("The decompressed trace archive digest does not match the summary");
    }
    const traceRecord = JSON.parse(new TextDecoder().decode(bytes));
    const entries = Object.entries(traceRecord.scenarios);
    if (entries.length !== 9) throw new Error("Expected nine representative path/terminal trace pairs");
    for (const [name, pair] of entries) {
      if (!name.startsWith("batch_") || pair.length !== 2) throw new Error(`Malformed trace pair: ${name}`);
      const plan = pair[1].find((event) => event.event_type === "plan_decision");
      const limit = Number(name.slice(-1));
      if (
        !plan ||
        plan.adaptive_feedback_batch_limit !== limit ||
        plan.adaptive_feedback_batches_used !== limit
      ) {
        throw new Error(`Trace has incorrect batch accounting: ${name}`);
      }
    }
    status.textContent = `Verified all ${entries.length} full trace pairs; SHA-256 matches.`;
  } catch (error) {
    status.textContent = error instanceof Error ? error.message : String(error);
  } finally {
    button.disabled = false;
  }
}

try {
  const summary = await loadSummary();
  $("#verify-batch-traces").addEventListener("click", () => verifyTraces(summary));
} catch (error) {
  $("#batch-status").textContent = "Could not load the synthetic batch-budget summary.";
  const alert = $("#batch-error");
  alert.hidden = false;
  alert.textContent = error instanceof Error ? error.message : String(error);
}
