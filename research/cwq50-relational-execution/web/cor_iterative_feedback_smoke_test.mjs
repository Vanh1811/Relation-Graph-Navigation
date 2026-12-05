import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { validateCorIterativeFeedback } from "./cor-iterative-feedback.mjs";

const web = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("cor-iterative-feedback.v1.json", web), "utf8"));
const traces = JSON.parse(await readFile(new URL("cor-iterative-feedback-traces.v1.json", web), "utf8"));
const html = await readFile(new URL("cor-iterative-feedback.html", web), "utf8");

test("feedback page describes the three-filter offline experiment and full traces", () => {
  assert.match(html, /Same path candidates, same five-call budget/);
  assert.match(html, /Load complete execution traces/);
  assert.match(html, /Read the experiment, limitations, and reproduction commands/);
  assert.deepEqual(record.external_requests, { graph: 0, openai: 0, sparql: 0 });
});

test("iterative feedback changes order after observing the first join", () => {
  const data = validateCorIterativeFeedback(record);
  assert.deepEqual(data.scenarios.path_conditioned.executed_relation_order, [
    "rel.department", "rel.nationality", "rel.profession",
  ]);
  assert.deepEqual(data.scenarios.iterative_feedback.executed_relation_order, [
    "rel.department", "rel.profession", "rel.nationality",
  ]);
  assert.deepEqual(data.scenarios.iterative_feedback.adaptive_replan_by_step.map((step) => step.input_row_count), [512, 50, 1]);
  assert.deepEqual(data.scenarios.iterative_feedback.adaptive_replan_by_step.map((step) => step.output_row_count), [50, 1, 1]);
});

test("four complete plans preserve the synthetic answer and reduce local rows", () => {
  const data = validateCorIterativeFeedback(record);
  for (const name of ["static", "stale_global", "path_conditioned", "iterative_feedback"]) {
    assert.equal(data.scenarios[name].answer_count, 1);
    assert.equal(data.scenarios[name].transport_dispatches, 5);
    assert.equal(data.scenarios[name].constraint_state, "complete");
  }
  assert.equal(data.scenarios.path_conditioned.terminal_returned_rows, 96);
  assert.equal(data.scenarios.iterative_feedback.terminal_returned_rows, 52);
  assert.equal(data.comparison.iterative_terminal_row_reduction_vs_path_conditioned, 0.458333);
});

test("cap-four feedback denies the final attempt and emits no answer", () => {
  const denied = validateCorIterativeFeedback(record).scenarios.iterative_feedback_cap4;
  assert.equal(denied.transport_dispatches, 4);
  assert.equal(denied.denied_before_dispatch, 1);
  assert.equal(denied.terminal_action, "INCOMPLETE_EXECUTION");
  assert.equal(denied.answer_count, 0);
  assert.equal(denied.request_attempts.at(-1).reservation_made, false);
});

test("full traces contain typed joins, terminal evidence, and adaptive replans", () => {
  assert.equal(traces.schema, "cor-iterative-feedback-traces.v1");
  assert.deepEqual(traces.external_requests, { graph: 0, openai: 0, sparql: 0 });
  for (const name of Object.keys(record.scenarios)) {
    const executions = traces.scenarios[name];
    assert.equal(executions.length, 2);
    const terminal = executions[1];
    assert.ok(terminal.some((event) => event.event_type === "branch_merge"));
    assert.ok(terminal.some((event) => event.event_type === "terminal_selection"));
    const plan = terminal.find((event) => event.event_type === "plan_decision");
    if (name.startsWith("iterative_feedback")) assert.ok(plan.adaptive_replan_by_step.length >= 1);
  }
});

test("browser validator rejects a changed terminal-row claim or external request", () => {
  const changedRows = structuredClone(record);
  changedRows.scenarios.iterative_feedback.terminal_returned_rows += 1;
  assert.throws(() => validateCorIterativeFeedback(changedRows), /Observed-binding feedback result/);
  assert.throws(
    () => validateCorIterativeFeedback({ ...record, external_requests: { graph: 0, openai: 0, sparql: 1 } }),
    /synthetic and offline/,
  );
});
