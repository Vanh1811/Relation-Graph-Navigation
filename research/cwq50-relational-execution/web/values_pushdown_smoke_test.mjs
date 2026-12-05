import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { summarizeValuesPushdown } from "./values-pushdown.mjs";

const webPath = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("values-pushdown.v1.json", webPath), "utf8"));
const html = await readFile(new URL("values-pushdown.html", webPath), "utf8");

test("the artifact is synthetic and sends no live requests", () => {
  assert.equal(record.schema, "relational-values-pushdown.v1");
  assert.equal(record.dataset_scope, "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts");
  assert.deepEqual(record.external_requests, { graph: 0, openai: 0, sparql: 0 });
  assert.match(html, /No benchmark or live endpoint evidence/);
});

test("one, two, and three-hop runs preserve answer and query provenance", () => {
  const summary = summarizeValuesPushdown(record);
  assert.deepEqual(summary.cases.map((item) => item.depth), [1, 2, 3]);
  assert.ok(summary.cases.every((item) => item.answerIds.join() === "m.answer"));
  assert.ok(summary.cases.every((item) => item.referenceRows > item.valuesRows));
  assert.ok(summary.cases.every((item) => item.transportCalls === item.depth + 1));
  assert.ok(summary.cases.every((item) => item.bindingQueries > 0));
});

test("the bound SPARQL queries contain rendered VALUES rows", () => {
  const summary = summarizeValuesPushdown(record);
  for (const item of summary.cases) {
    const queries = item.queryRecords.filter((query) => query.has_values_clause);
    assert.ok(queries.length > 0);
    assert.ok(queries.every((query) => query.query_text.includes("VALUES (") && query.values_clause));
  }
});

test("full three-hop traces are present and validate", () => {
  const summary = summarizeValuesPushdown(record);
  const depthThree = summary.cases[2];
  assert.ok(depthThree.fullTrace.path.length > 0);
  assert.ok(depthThree.fullTrace.terminal.length > 0);
  const pathEvents = depthThree.fullTrace.path;
  const terminalEvents = depthThree.fullTrace.terminal;
  for (const events of [pathEvents, terminalEvents]) {
    assert.equal(events[0].event_type, "case_start");
    assert.equal(events.at(-1).event_type, "case_end");
  }
  assert.deepEqual(
    pathEvents.filter((event) => event.event_type === "query_completed").map((event) => event.binding_pushdown?.applied),
    [false, true, true],
  );
  assert.deepEqual(
    terminalEvents.filter((event) => event.event_type === "query_completed").map((event) => event.binding_pushdown?.applied),
    [true],
  );
});

test("presentation reports row transfer and query counts without making remote claims", () => {
  const summary = summarizeValuesPushdown(record);
  assert.match(summary.interpretation, /does not measure remote scan work/);
  assert.match(html, /SPARQL transport calls/);
  assert.match(html, /uses no CWQ, Fresh50, gold answers, or holdouts/);
});
