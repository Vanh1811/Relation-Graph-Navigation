import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { summarizeCorPlannerOrderAblation } from "./cor-planner-order.mjs";

const web = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("cor-planner-order.v1.json", web), "utf8"));
const fullTrace = JSON.parse(await readFile(new URL("cor-planner-order-traces.v1.json", web), "utf8"));
const html = await readFile(new URL("cor-planner-order.html", web), "utf8");

test("planner page identifies exact fixture statistics and the offline boundary", () => {
  assert.match(html, /Fixture-derived statistics only/);
  assert.match(html, /same five-call cap/i);
  assert.match(html, /Can the plan finish in four calls\?/);
  assert.match(html, /denies its fifth planned call/);
  assert.match(html, /fetched only when requested/);
  assert.deepEqual(record.external_requests, { graph: 0, openai: 0, sparql: 0 });
});

test("all ten grid points validate with identical answers, multiplicity, and lineage", () => {
  const summary = summarizeCorPlannerOrderAblation(record);
  assert.equal(summary.grid.length, 10);
  for (const point of summary.grid) {
    assert.equal(point.comparison.same_answer_ids, true);
    assert.equal(point.comparison.same_answer_row_multiplicity, true);
    assert.equal(point.comparison.same_lineage_shape, true);
    assert.deepEqual(point.chunked_source_order.planner_relation_order, ["rel.nationality", "rel.profession"]);
    assert.deepEqual(point.chunked_statistics_order.planner_relation_order, ["rel.profession", "rel.nationality"]);
  }
});

test("selective order saves local rows everywhere and a physical call at larger candidate sizes", () => {
  const points = summarizeCorPlannerOrderAblation(record).grid;
  for (const point of points) {
    assert.ok(point.comparison.statistics_order_rows_saved_vs_source_order > 0);
    assert.equal(
      point.comparison.statistics_order_calls_saved_vs_source_order,
      point.candidate_count >= 384 ? 1 : 0,
    );
  }
});

test("largest dense fixture reduces 655 rows to 512 and five calls to four", () => {
  const point = summarizeCorPlannerOrderAblation(record).grid.find(
    (item) => item.candidate_count === 512 && item.decoy_rows_per_predicate === 512,
  );
  assert.equal(point.unbound_reference.terminal_returned_rows, 1679);
  assert.equal(point.chunked_source_order.terminal_returned_rows, 655);
  assert.equal(point.chunked_statistics_order.terminal_returned_rows, 512);
  assert.equal(point.chunked_source_order.transport_dispatches, 5);
  assert.equal(point.chunked_statistics_order.transport_dispatches, 4);
  assert.equal(point.chunked_statistics_order.answer_count, 256);
});

test("four-call cap control fails closed in source order and completes with statistics order", () => {
  const control = summarizeCorPlannerOrderAblation(record).budget_control;
  assert.equal(control.source_order.terminal_action, "INCOMPLETE_EXECUTION");
  assert.equal(control.source_order.answer_count, 0);
  assert.equal(control.source_order.denied_before_dispatch, 1);
  assert.equal(control.source_order.direct_fallback_calls, 0);
  assert.equal(control.source_order_final_attempt.outcome, "denied_before_dispatch");
  assert.equal(control.source_order_final_attempt.reservation_made, false);
  assert.equal(control.statistics_order.terminal_action, "Stop");
  assert.equal(control.statistics_order.transport_dispatches, 4);
  assert.equal(control.statistics_order.answer_count, 256);
  assert.equal(control.statistics_answers_match_five_call_reference, true);
});

test("full trace shows the selected order and reconciled local request attempts", () => {
  assert.equal(fullTrace.schema, "cor-relational-planner-order-traces.v1");
  assert.equal(fullTrace.scenarios.length, 1);
  const scenario = fullTrace.scenarios[0];
  assert.match(scenario.scenario_id, /cap4/);
  assert.deepEqual(scenario.planner_relation_order, ["rel.profession", "rel.nationality"]);
  assert.deepEqual(scenario.trace_validation_errors, [[], []]);
  assert.equal(scenario.execution_traces.length, 2);
  const decision = scenario.execution_traces[1].find((event) => event.event_type === "plan_decision");
  assert.deepEqual(decision.relation_order, ["rel.profession", "rel.nationality"]);
  assert.match(decision.hint_source, /statistics_for/);
  assert.equal(scenario.transport_dispatches, 4);
  assert.equal(scenario.request_attempts.length, 4);
  assert.ok(scenario.request_attempts.every((attempt) => attempt.outcome === "completed"));
});

test("validator rejects external requests and answer-digest mismatch", () => {
  assert.throws(
    () => summarizeCorPlannerOrderAblation({ ...record, external_requests: { graph: 0, openai: 0, sparql: 1 } }),
    /synthetic and offline/,
  );
  const changed = structuredClone(record);
  changed.grid[0].chunked_statistics_order.answer_ids_sha256 = "changed";
  assert.throws(() => summarizeCorPlannerOrderAblation(changed), /changed answers/);
});
