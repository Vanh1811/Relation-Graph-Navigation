import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { summarizeCorBudget } from "./cor-budget.mjs";

const webPath = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("cor-budget.v1.json", webPath), "utf8"));
const html = await readFile(new URL("cor-budget.html", webPath), "utf8");

test("the actual CoR demo is synthetic and makes no external requests", () => {
  assert.equal(record.schema, "cor-relational-request-budget.v1");
  assert.deepEqual(record.external_requests, { graph: 0, openai: 0, sparql: 0 });
  assert.match(html, /actual CoRAgent answer loop/);
});

test("complete path candidates reach reasoning under both budgets", () => {
  const summary = summarizeCorBudget(record);
  for (const scenario of summary.scenarios) {
    assert.deepEqual(scenario.path_candidate_ids, ["m.alice", "m.blair", "m.cara"]);
    assert.deepEqual(scenario.reasoning_candidates, ["Alice Example", "Blair Example", "Cara Example"]);
  }
});

test("budget denial in a terminal chunk suppresses answers and direct fallback", () => {
  const scenario = summarizeCorBudget(record).scenarios[1];
  assert.equal(scenario.terminal_action, "INCOMPLETE_EXECUTION");
  assert.deepEqual(scenario.answer_ids, []);
  assert.equal(scenario.direct_fallback_calls, 0);
  assert.equal(scenario.denied_dispatches, 1);
});

test("a sufficient budget matches the unlimited approved URI IDs", () => {
  const summary = summarizeCorBudget(record);
  assert.deepEqual(summary.scenarios[2].answer_ids, summary.scenarios[0].answer_ids);
  assert.equal(summary.scenarios[2].terminal_action, "Stop");
});

test("trace and dataset safeguards reject invalid records", () => {
  assert.throws(
    () => summarizeCorBudget({ ...record, external_requests: { ...record.external_requests, sparql: 1 } }),
    /synthetic and offline/,
  );
  assert.throws(
    () => summarizeCorBudget({ ...record, dataset_scope: "mixed" }),
    /synthetic and offline/,
  );
});
