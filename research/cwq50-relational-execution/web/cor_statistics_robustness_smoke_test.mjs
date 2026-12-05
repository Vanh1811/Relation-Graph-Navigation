import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { validateCorStatisticsRobustness } from "./cor-statistics-robustness.mjs";

const web = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("cor-statistics-robustness.v1.json", web), "utf8"));
const traces = JSON.parse(await readFile(new URL("cor-statistics-robustness-traces.v1.json", web), "utf8"));
const html = await readFile(new URL("cor-statistics-robustness.html", web), "utf8");

test("robustness page states the synthetic boundary and exposes complete traces", () => {
  assert.match(html, /Stale global statistics, observed path candidates/);
  assert.match(html, /Inspect the three four-call runs/);
  assert.match(html, /complete JSON trace stays available as a downloadable artifact/);
  assert.equal(record.external_requests.graph + record.external_requests.openai + record.external_requests.sparql, 0);
});

test("complete stale-statistics execution preserves answers and lineage at cap five", () => {
  const data = validateCorStatisticsRobustness(record);
  const exact = data.scenarios.exact_cap5;
  const stale = data.scenarios.stale_cap5;
  assert.equal(exact.transport_dispatches, 4);
  assert.equal(stale.transport_dispatches, 5);
  assert.equal(stale.planner_relation_order[0], "rel.nationality");
  assert.equal(stale.answer_count, 256);
  assert.equal(exact.terminal_returned_rows, 512);
  assert.equal(stale.terminal_returned_rows, 655);
  for (const key of ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"]) {
    assert.equal(stale[key], exact[key]);
  }
});

test("the four-call cap completes with exact stats and suppresses stale partial answers", () => {
  const data = validateCorStatisticsRobustness(record);
  assert.equal(data.scenarios.exact_cap4.constraint_state, "complete");
  assert.equal(data.scenarios.exact_cap4.answer_count, 256);
  assert.equal(data.scenarios.stale_cap4.transport_dispatches, 4);
  assert.equal(data.scenarios.stale_cap4.denied_before_dispatch, 1);
  assert.equal(data.scenarios.stale_cap4.terminal_action, "INCOMPLETE_EXECUTION");
  assert.equal(data.scenarios.stale_cap4.answer_count, 0);
});

test("path-bound candidate statistics recover the exact plan under the four-call cap", () => {
  const data = validateCorStatisticsRobustness(record);
  const exact = data.scenarios.exact_cap4;
  const recovered = data.scenarios.path_bound_statistics_cap4;
  assert.deepEqual(recovered.planner_relation_order, ["rel.profession", "rel.nationality"]);
  assert.match(recovered.planner_hint_source, /statistics_for_bound/);
  assert.equal(recovered.transport_dispatches, 4);
  assert.equal(recovered.terminal_returned_rows, exact.terminal_returned_rows);
  assert.equal(recovered.answer_count, 256);
  assert.equal(recovered.constraint_state, "complete");
  assert.equal(recovered.denied_before_dispatch, 0);
  assert.equal(recovered.answer_ids_sha256, exact.answer_ids_sha256);
});

test("full cap-four traces account for every dispatch and the denied fifth attempt", () => {
  assert.equal(traces.schema, "cor-relational-statistics-robustness-traces.v1");
  assert.deepEqual(traces.external_requests, { graph: 0, openai: 0, sparql: 0 });
  assert.equal(traces.scenarios.length, 3);
  assert.deepEqual(traces.scenarios[0].trace_validation_errors, [[], []]);
  assert.deepEqual(traces.scenarios[1].trace_validation_errors, [[], []]);
  assert.equal(traces.scenarios[0].request_attempts.length, 4);
  assert.ok(traces.scenarios[0].request_attempts.every((attempt) => attempt.outcome === "completed"));
  assert.equal(traces.scenarios[1].request_attempts.length, 5);
  assert.equal(traces.scenarios[1].request_attempts[4].outcome, "denied_before_dispatch");
  assert.equal(traces.scenarios[1].request_attempts[4].reservation_made, false);
  assert.equal(traces.scenarios[2].statistics_profile, "path_bound_fixture");
  assert.equal(traces.scenarios[2].request_attempts.length, 4);
  const decision = traces.scenarios[2].execution_traces[1].find((event) => event.event_type === "plan_decision");
  assert.match(decision.hint_source, /statistics_for_bound/);
});

test("validator rejects external calls and a changed complete-answer digest", () => {
  assert.throws(
    () => validateCorStatisticsRobustness({ ...record, external_requests: { graph: 0, openai: 0, sparql: 1 } }),
    /synthetic and offline/,
  );
  const changed = structuredClone(record);
  changed.scenarios.stale_cap5.answer_ids_sha256 = "changed";
  assert.throws(() => validateCorStatisticsRobustness(changed), /changed answers/);
});
