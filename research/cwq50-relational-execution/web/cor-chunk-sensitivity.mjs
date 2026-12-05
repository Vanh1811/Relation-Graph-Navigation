const EXPECTED_CANDIDATES = [128, 256, 257, 384, 512];
const EXPECTED_DECOYS = [0, 128, 512];
const DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts";

export function summarizeCorChunkSensitivity(record) {
  if (
    record?.schema !== "cor-relational-chunk-sensitivity.v1" ||
    record.dataset_scope !== DATASET_SCOPE ||
    Object.keys(record.external_requests ?? {}).sort().join() !== "graph,openai,sparql" ||
    Object.values(record.external_requests).some((count) => count !== 0)
  ) {
    throw new TypeError("Sensitivity evidence must be synthetic and offline");
  }
  if (
    JSON.stringify(record.fixture?.candidate_counts) !== JSON.stringify(EXPECTED_CANDIDATES) ||
    JSON.stringify(record.fixture?.decoy_rows_per_predicate) !== JSON.stringify(EXPECTED_DECOYS) ||
    record.fixture?.values_row_limit !== 256 ||
    record.fixture?.values_chunk_limit !== 2 ||
    record.fixture?.shared_request_cap !== 5 ||
    record.grid?.length !== EXPECTED_CANDIDATES.length * EXPECTED_DECOYS.length
  ) {
    throw new TypeError("Unexpected sensitivity grid or execution limits");
  }

  const seen = new Set();
  for (const item of record.grid) {
    const key = `${item.candidate_count}:${item.decoy_rows_per_predicate}`;
    if (
      !EXPECTED_CANDIDATES.includes(item.candidate_count) ||
      !EXPECTED_DECOYS.includes(item.decoy_rows_per_predicate) ||
      seen.has(key)
    ) {
      throw new TypeError("Sensitivity grid contains an unexpected or duplicate point");
    }
    seen.add(key);
    const { unbound, chunked_values: chunked, comparison } = item;
    const reduction = unbound.terminal_returned_rows - chunked.terminal_returned_rows;
    const dispatchDelta = chunked.transport_dispatches - unbound.transport_dispatches;
    const expectedReduction = Number((reduction / unbound.terminal_returned_rows).toFixed(6));
    const expectedDispatchIncrease = Number((dispatchDelta / unbound.transport_dispatches).toFixed(6));
    for (const strategy of [unbound, chunked]) {
      if (
        strategy.path_candidate_count !== item.candidate_count ||
        strategy.reasoner_candidate_count !== item.candidate_count ||
        strategy.constraint_state !== "complete" ||
        strategy.terminal_action !== "Stop" ||
        strategy.direct_fallback_calls !== 0 ||
        strategy.trace_validation_error_count !== 0 ||
        !strategy.all_requests_completed ||
        !strategy.all_answer_rows_retain_path_lineage ||
        strategy.denied_before_dispatch !== 0 ||
        strategy.transport_dispatches !== strategy.reserved_sparql_attempts ||
        strategy.transport_dispatches > record.fixture.shared_request_cap ||
        strategy.trace_event_counts?.length !== 2 ||
        strategy.trace_event_counts.some((count) => !Number.isInteger(count) || count < 2)
      ) {
        throw new TypeError(`Incomplete execution or trace evidence at ${key}`);
      }
    }
    if (
      !comparison.same_answer_ids ||
      !comparison.same_answer_row_multiplicity ||
      !comparison.same_lineage_shape ||
      unbound.answer_ids_sha256 !== chunked.answer_ids_sha256 ||
      unbound.answer_count !== chunked.answer_count ||
      unbound.answer_row_count !== chunked.answer_row_count ||
      unbound.lineage_shape_sha256 !== chunked.lineage_shape_sha256 ||
      comparison.row_reduction !== reduction ||
      comparison.row_reduction_fraction !== expectedReduction ||
      comparison.additional_dispatches !== dispatchDelta ||
      comparison.dispatch_increase_fraction !== expectedDispatchIncrease
    ) {
      throw new TypeError(`Answer, provenance, or metric parity failed at ${key}`);
    }
  }
  if (seen.size !== EXPECTED_CANDIDATES.length * EXPECTED_DECOYS.length) {
    throw new TypeError("Sensitivity grid is incomplete");
  }
  return record;
}

function element(tag, className, text) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  if (text !== undefined) result.textContent = String(text);
  return result;
}

function render(record) {
  const data = summarizeCorChunkSensitivity(record);
  const status = document.querySelector("#sensitivity-status");
  const summary = document.querySelector("#sensitivity-summary");
  const rows = document.querySelector("#sensitivity-results");
  const freeRows = data.grid.filter((item) => item.decoy_rows_per_predicate === 0);
  const aboveBoundFree = freeRows.filter((item) => item.candidate_count > data.fixture.values_row_limit);
  const decoySweep = data.grid.filter((item) => item.decoy_rows_per_predicate === 512);
  const maxReduction = Math.max(...decoySweep.map((item) => item.comparison.row_reduction_fraction));
  const minReduction = Math.min(...decoySweep.map((item) => item.comparison.row_reduction_fraction));

  summary.replaceChildren(
    element(
      "p",
      "question",
      `All ${data.grid.length} points preserved identical answer IDs, row multiplicity, path-lineage shape, and complete trace validation. With 512 decoy rows per predicate, returned local rows fell by ${(minReduction * 100).toFixed(1)}% to ${(maxReduction * 100).toFixed(1)}%, depending on candidate count.`,
    ),
    element(
      "p",
      "caveat",
      `With zero decoys, chunking removed no rows. Above the ${data.fixture.values_row_limit}-row boundary it added ${Math.min(...aboveBoundFree.map((item) => item.comparison.additional_dispatches))}–${Math.max(...aboveBoundFree.map((item) => item.comparison.additional_dispatches))} local calls. The sweep measures fixture JSON rows and calls only; it does not measure endpoint scans, network transfer, latency, billing, or answer accuracy.`,
    ),
  );

  rows.replaceChildren();
  for (const item of data.grid) {
    const row = element("tr");
    const values = [
      item.candidate_count,
      item.decoy_rows_per_predicate,
      item.unbound.terminal_returned_rows,
      item.chunked_values.terminal_returned_rows,
      `${(item.comparison.row_reduction_fraction * 100).toFixed(2)}%`,
      `${item.unbound.transport_dispatches} → ${item.chunked_values.transport_dispatches}`,
      item.comparison.additional_dispatches,
      item.unbound.answer_count,
      "Complete · parity verified",
    ];
    for (const value of values) row.append(element("td", "", value));
    rows.append(row);
  }
  status.textContent = "15 synthetic CoR comparisons loaded; answer, lineage, budget, and trace checks passed.";
}

if (typeof document !== "undefined") {
  fetch("./cor-chunk-sensitivity.v1.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    })
    .then(render)
    .catch((error) => {
      const status = document.querySelector("#sensitivity-status");
      const panel = document.querySelector("#sensitivity-error");
      status.textContent = "Sensitivity evidence did not load.";
      panel.hidden = false;
      panel.textContent = error instanceof Error ? error.message : String(error);
    });
}
