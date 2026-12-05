import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { gunzipSync } from "node:zlib";
import test from "node:test";
import { validateFeedbackSweep } from "./cor-feedback-sweep.mjs";

const web = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("cor-feedback-sweep.v1.json", web), "utf8"));
const traceBytes = await readFile(new URL("cor-feedback-sweep-traces.v1.json.gz", web));
const html = await readFile(new URL("cor-feedback-sweep.html", web), "utf8");

test("sweep page presents overlap, estimator work, and an auditable trace archive", () => {
  assert.match(html, /Rows saved depend on overlap/);
  assert.match(html, /Verify complete trace archive/);
  assert.match(html, /Download compressed traces/);
  assert.match(html, /No CWQ, Fresh50, gold labels, holdouts/);
});

test("three overlap patterns validate with row and estimator-pass evidence", () => {
  const data = validateFeedbackSweep(record);
  assert.deepEqual(
    ["feedback_gain", "feedback_neutral", "feedback_tie"].map((pattern) => [
      data.scenarios[`${pattern}_path_conditioned`].terminal_returned_rows,
      data.scenarios[`${pattern}_iterative_feedback`].terminal_returned_rows,
    ]),
    [[96, 52], [52, 52], [80, 80]],
  );
  for (const pattern of ["feedback_gain", "feedback_neutral", "feedback_tie"]) {
    assert.equal(data.scenarios[`${pattern}_path_conditioned`].estimator_graph_passes, 2);
    assert.equal(data.scenarios[`${pattern}_iterative_feedback`].estimator_graph_passes, 3);
  }
});

test("complete compressed traces match the summary digest and all scenario counts", () => {
  const raw = gunzipSync(traceBytes);
  const digest = createHash("sha256").update(raw).digest("hex");
  assert.equal(digest, record.trace_record_sha256);
  const traces = JSON.parse(raw.toString("utf8"));
  assert.deepEqual(traces.external_requests, { graph: 0, openai: 0, sparql: 0 });
  assert.equal(Object.keys(traces.scenarios).length, Object.keys(record.scenarios).length);
  for (const [key, executions] of Object.entries(traces.scenarios)) {
    assert.equal(executions.length, 2, key);
    assert.equal(
      executions.reduce((sum, events) => sum + events.length, 0),
      record.scenarios[key].trace_event_count,
      key,
    );
    assert.ok(executions[1].some((event) => event.event_type === "terminal_selection"), key);
  }
});

test("deliberately biased feedback worsens local rows without changing answer provenance", () => {
  const exact = record.scenarios.feedback_neutral_path_conditioned;
  const biased = record.scenarios.feedback_neutral_biased_feedback;
  assert.equal(exact.terminal_returned_rows, 52);
  assert.equal(biased.terminal_returned_rows, 96);
  for (const field of ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"]) {
    assert.equal(biased[field], exact[field]);
  }
});

test("browser validator rejects external requests and a changed row result", () => {
  const changed = structuredClone(record);
  changed.scenarios.feedback_gain_iterative_feedback.terminal_returned_rows += 1;
  assert.throws(() => validateFeedbackSweep(changed), /Recorded overlap or estimator-work/);
  assert.throws(
    () => validateFeedbackSweep({ ...record, external_requests: { graph: 0, openai: 0, sparql: 1 } }),
    /synthetic and offline/,
  );
});
