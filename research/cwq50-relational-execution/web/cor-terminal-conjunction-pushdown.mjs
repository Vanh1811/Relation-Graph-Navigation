const byId = (id) => document.getElementById(id);

function cell(value) {
  const td = document.createElement("td");
  td.textContent = value;
  return td;
}

function format(value, digits = 2) {
  return Number(value).toLocaleString(undefined, { maximumFractionDigits: digits });
}

function zeroExternalRequests(value) {
  return value?.model === 0 && value?.graph === 0 && value?.sparql === 0;
}

function appendStrategyRow(label, capTwo, capFive) {
  const tr = document.createElement("tr");
  tr.append(
    cell(label),
    cell(`${capTwo.complete_runs}/${capTwo.runs}`),
    cell(format(capFive.mean_dispatched_calls)),
    cell(format(capFive.mean_returned_data_rows)),
    cell(format(capFive.mean_query_bytes)),
    cell(`${format(capFive.median_elapsed_ms, 3)} ms`),
    cell(format(capFive.mean_triple_visits)),
  );
  byId("execution-results").append(tr);
}

function validateSummary(summary) {
  if (
    summary.schema !== "cor-terminal-conjunction-pushdown.v1" ||
    summary.fixture_design.fixture_count !== 12 ||
    summary.fixture_design.total_end_to_end_runs !== 48 ||
    !zeroExternalRequests(summary.fixture_design.external_requests) ||
    !summary.parity.same_answers_and_reconstructed_atom_provenance_at_cap_five ||
    !summary.parity.fused_plan_completes_at_two_while_atom_control_fails_closed ||
    !summary.parity.all_complete_traces_validate ||
    !summary.parity.no_external_requests
  ) {
    throw new Error("Summary has an unexpected scope, result, or schema");
  }
}

async function loadSummary() {
  const response = await fetch(new URL("./cor-terminal-conjunction-pushdown.v1.json", import.meta.url));
  if (!response.ok) throw new Error(`Summary request returned ${response.status}`);
  const summary = await response.json();
  validateSummary(summary);

  const capTwoControl = summary.strategy_summary.per_atom_cap_2;
  const capTwoFused = summary.strategy_summary.conjunction_cap_2;
  const capFiveControl = summary.strategy_summary.per_atom_cap_5;
  const capFiveFused = summary.strategy_summary.conjunction_cap_5;
  const requestReduction = 1 - capFiveFused.mean_dispatched_calls / capFiveControl.mean_dispatched_calls;
  const provenance = summary.fixtures[0].conditions.conjunction_cap_5.lineage[0];

  byId("run-count").textContent = String(summary.fixture_design.total_end_to_end_runs);
  byId("request-reduction").textContent = `${format(requestReduction * 100, 1)}%`;
  byId("cap-completion").textContent = `${capTwoFused.complete_runs}/12 · ${capTwoControl.complete_runs}/12`;
  byId("provenance-shape").textContent = `${provenance.observed_query_row_count} observed · ${provenance.logical_atom_source_count} reconstructed`;
  appendStrategyRow("Per-atom control", capTwoControl, capFiveControl);
  appendStrategyRow("Conjunction pushdown", capTwoFused, capFiveFused);
  byId("summary-status").textContent = "Loaded 48 fixed-seed synthetic CoR runs. No model, graph, or live SPARQL requests were made.";
  return summary;
}

function hex(bytes) {
  return [...new Uint8Array(bytes)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function verifyTraces(summary) {
  const button = byId("verify-traces");
  const status = byId("trace-status");
  button.disabled = true;
  status.textContent = "Loading representative traces and checking SHA-256…";
  try {
    const response = await fetch(new URL("./cor-terminal-conjunction-pushdown-traces.v1.json", import.meta.url));
    if (!response.ok) throw new Error(`Trace request returned ${response.status}`);
    const bytes = await response.arrayBuffer();
    const digest = hex(await crypto.subtle.digest("SHA-256", bytes));
    if (digest !== summary.representative_trace_record_sha256) {
      throw new Error("Trace archive digest does not match the summary");
    }
    const record = JSON.parse(new TextDecoder().decode(bytes));
    const expected = ["per_atom_cap_5", "conjunction_cap_5", "per_atom_cap_2", "conjunction_cap_2"];
    if (
      record.schema !== "cor-terminal-conjunction-pushdown-traces.v1" ||
      JSON.stringify(Object.keys(record.scenarios).sort()) !== JSON.stringify([...expected].sort()) ||
      !zeroExternalRequests(record.external_requests)
    ) {
      throw new Error("Representative trace record has an unexpected scope or schema");
    }
    for (const [name, traces] of Object.entries(record.scenarios)) {
      if (!Array.isArray(traces) || traces.length === 0) throw new Error(`Missing executions: ${name}`);
      for (const events of traces) {
        if (
          events[0]?.event_type !== "case_start" ||
          events.at(-1)?.event_type !== "case_end" ||
          events.some((event, index) => event.sequence_no !== index + 1)
        ) {
          throw new Error(`Malformed event sequence: ${name}`);
        }
      }
    }
    const fused = record.scenarios.conjunction_cap_5.flat();
    const conjunctionEvents = fused.filter(
      (event) => event.event_type === "query_completed" && (event.relation_ids ?? []).length === 4,
    );
    if (conjunctionEvents.length !== 1) throw new Error("Fused trace does not contain one four-atom query");
    const atomIds = new Set(conjunctionEvents[0].relation_ids.map((item) => item.relation_id));
    if (JSON.stringify([...atomIds].sort()) !== JSON.stringify(["rel.a", "rel.b", "rel.c", "rel.d"])) {
      throw new Error("Fused query is missing a terminal atom");
    }
    status.textContent = `Verified ${Object.values(record.scenarios).flat().length} complete trace executions; SHA-256 matches.`;
  } catch (error) {
    status.textContent = error instanceof Error ? error.message : String(error);
  } finally {
    button.disabled = false;
  }
}

try {
  const summary = await loadSummary();
  byId("verify-traces").addEventListener("click", () => verifyTraces(summary));
} catch (error) {
  byId("summary-status").textContent = "Could not load the conjunction-pushdown summary.";
  byId("summary-status").setAttribute("aria-label", error instanceof Error ? error.message : String(error));
}
