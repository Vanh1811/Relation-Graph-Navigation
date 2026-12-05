import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { summarizeCorChunkStress } from "./cor-chunk-stress.mjs";

const web = new URL("./", import.meta.url);
const summaryRecord = JSON.parse(await readFile(new URL("cor-chunk-stress-summary.v1.json", web), "utf8"));
const fullRecord = JSON.parse(await readFile(new URL("cor-chunk-stress.v1.json", web), "utf8"));
const html = await readFile(new URL("cor-chunk-stress.html", web), "utf8");

test("the above-bound CoR page and evidence remain synthetic and offline", () => {
  assert.deepEqual(summaryRecord.external_requests, { graph: 0, openai: 0, sparql: 0 });
  assert.match(html, /Local fixture measurements only/);
  assert.match(html, /Load full trace evidence/);
});

test("chunked execution preserves the same 128 typed answer IDs under the same cap", () => {
  const summary = summarizeCorChunkStress(summaryRecord);
  assert.deepEqual(
    summary.scenarios[1].answer_ids,
    summary.scenarios[0].answer_ids,
  );
  assert.equal(summary.comparison.same_request_cap, 5);
  assert.equal(summary.scenarios[0].reasoner_candidate_count, 257);
  assert.equal(summary.scenarios[1].reasoner_candidate_count, 257);
});

test("row reduction and added local dispatches are reported separately", () => {
  const summary = summarizeCorChunkStress(summaryRecord);
  assert.equal(summary.comparison.unbound_terminal_returned_rows, 1352);
  assert.equal(summary.comparison.chunked_terminal_returned_rows, 328);
  assert.equal(summary.comparison.terminal_returned_row_reduction_fraction, 0.757396);
  assert.equal(summary.comparison.unbound_transport_dispatches, 3);
  assert.equal(summary.comparison.chunked_transport_dispatches, 4);
});

test("budget denial suppresses answers after partial terminal execution", () => {
  const denied = summarizeCorChunkStress(summaryRecord).scenarios[2];
  assert.equal(denied.reserved_sparql_attempts, 3);
  assert.equal(denied.transport_dispatches, 3);
  assert.equal(denied.denied_before_dispatch, 1);
  assert.equal(denied.answer_ids.length, 0);
  assert.equal(denied.direct_fallback_calls, 0);
  assert.equal(denied.terminal_action, "INCOMPLETE_EXECUTION");
});

test("complete trace artifact contains validated path and terminal executions", () => {
  const summary = summarizeCorChunkStress(summaryRecord);
  assert.equal(fullRecord.schema, summaryRecord.source_schema);
  assert.equal(fullRecord.scenarios.length, summary.scenarios.length);
  for (const [index, scenario] of fullRecord.scenarios.entries()) {
    assert.equal(scenario.scenario_id, summary.scenarios[index].scenario_id);
    assert.deepEqual(scenario.trace_validation_errors, [[], []]);
    assert.equal(scenario.execution_traces.length, 2);
  }
});

test("dataset and budget guards reject invalid summaries", () => {
  assert.throws(
    () => summarizeCorChunkStress({ ...summaryRecord, dataset_scope: "CWQ" }),
    /synthetic and offline/,
  );
  assert.throws(
    () => summarizeCorChunkStress({ ...summaryRecord, external_requests: { graph: 0, openai: 0, sparql: 1 } }),
    /synthetic and offline/,
  );
  assert.throws(
    () => summarizeCorChunkStress({ ...summaryRecord, comparison: { ...summaryRecord.comparison, same_request_cap: 4 } }),
    /fixture or trace artifact/,
  );
});
