import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { summarizeChunkBudget } from "./chunk-budget.mjs";

const webPath = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("chunk-budget.v1.json", webPath), "utf8"));
const html = await readFile(new URL("chunk-budget.html", webPath), "utf8");

test("the budget demo is synthetic and makes no external requests", () => {
  assert.equal(record.schema, "relational-chunk-request-budget.v1");
  assert.deepEqual(record.external_requests, { graph: 0, openai: 0, sparql: 0 });
  assert.match(html, /Local fixture only/);
});

test("zero budget denies the first query before transport and emits no answer", () => {
  const summary = summarizeChunkBudget(record);
  const scenario = summary.scenarios[0];
  assert.equal(scenario.transport_dispatches, 0);
  assert.equal(scenario.answer_ids.length, 0);
  assert.equal(scenario.request_attempts[0].outcome, "denied_before_dispatch");
});

test("exhaustion between chunks stops dispatch and suppresses partial answers", () => {
  const scenario = summarizeChunkBudget(record).scenarios[1];
  const evidence = scenario.terminal_query.binding_pushdown;
  assert.equal(scenario.reserved_sparql_attempts, 2);
  assert.equal(scenario.transport_dispatches, 2);
  assert.equal(evidence.planned_chunk_count, 3);
  assert.equal(evidence.attempted_chunk_count, 2);
  assert.equal(evidence.executed_chunk_count, 1);
  assert.equal(scenario.answer_ids.length, 0);
  assert.equal(scenario.request_attempts.at(-1).query_sha256, evidence.subqueries.at(-1).query_sha256);
});

test("a sufficient budget preserves all fixture answers", () => {
  const scenario = summarizeChunkBudget(record).scenarios[2];
  assert.equal(scenario.transport_dispatches, 4);
  assert.equal(scenario.answer_ids.length, 5);
  assert.equal(scenario.terminal_state, "complete");
});

test("trace and cohort safeguards reject invalid evidence", () => {
  assert.throws(
    () => summarizeChunkBudget({ ...record, external_requests: { ...record.external_requests, sparql: 1 } }),
    /synthetic and offline/,
  );
  assert.throws(
    () => summarizeChunkBudget({ ...record, dataset_scope: "mixed" }),
    /synthetic and offline/,
  );
});
