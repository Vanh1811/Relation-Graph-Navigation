import assert from "node:assert/strict";
import { createHash, webcrypto } from "node:crypto";
import { readFile } from "node:fs/promises";
import { gunzipSync } from "node:zlib";
import test from "node:test";
import {
  buildFourConstraintTableRows,
  validateFourConstraintFeedback,
  validateFourConstraintTraceArchive,
} from "./cor-four-constraint-feedback.mjs";

globalThis.crypto ??= webcrypto;
const web = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("cor-four-constraint-feedback.v1.json", web), "utf8"));
const compressed = await readFile(new URL("cor-four-constraint-feedback-traces.v1.json.gz", web));
const html = await readFile(new URL("cor-four-constraint-feedback.html", web), "utf8");

test("page identifies the synthetic four-constraint experiment and trace verifier", () => {
  assert.match(html, /512 candidates · 4 constraints · 2,560 triples/);
  assert.match(html, /Verify complete trace archive/);
  assert.match(html, /Download compressed traces/);
  assert.match(html, /No CWQ, Fresh50, gold labels, holdouts/);
});

test("three overlap profiles show path, adaptive, and estimator-pass results", () => {
  const data = validateFourConstraintFeedback(record);
  assert.deepEqual(buildFourConstraintTableRows(data)[0], [
    "gain", "20 / 40 / 30", 112, 72, -40, "2 → 4", "6 / 6",
  ]);
  assert.deepEqual(
    ["feedback_gain", "feedback_neutral", "feedback_tie"].map((profile) => [
      data.scenarios[`${profile}_path_conditioned_cap6`].terminal_returned_rows,
      data.scenarios[`${profile}_iterative_feedback_cap6`].terminal_returned_rows,
    ]),
    [[112, 72], [64, 64], [95, 95]],
  );
  assert.equal(data.scenarios.feedback_gain_path_conditioned_cap6.estimator_graph_passes, 2);
  assert.equal(data.scenarios.feedback_gain_iterative_feedback_cap6.estimator_graph_passes, 4);
  assert.deepEqual(
    [
      data.profiles.feedback_gain.profession_in_department,
      data.profiles.feedback_gain.nationality_in_department,
      data.profiles.feedback_gain.region_in_department,
    ],
    [20, 40, 30],
  );
  assert.deepEqual(
    data.scenarios.feedback_gain_iterative_feedback_cap6.adaptive_replan_by_step.map((step) => step.input_row_count),
    [512, 50, 20, 1],
  );
});

test("complete compressed path and terminal traces match the summary digest", async () => {
  const raw = gunzipSync(compressed);
  assert.equal(createHash("sha256").update(raw).digest("hex"), record.trace_record_sha256);
  const result = await validateFourConstraintTraceArchive(compressed, record);
  assert.equal(result.digest, record.trace_record_sha256);
  assert.equal(result.scenarios, 11);
  assert.equal(result.eventCount, Object.values(record.scenarios).reduce((sum, item) => sum + item.trace_event_count, 0));
});

test("biased second feedback adds rows while preserving answer and lineage evidence", () => {
  const exact = record.scenarios.feedback_gain_iterative_feedback_cap6;
  const biased = record.scenarios.feedback_gain_biased_feedback_cap6;
  assert.equal(exact.terminal_returned_rows, 72);
  assert.equal(biased.terminal_returned_rows, 91);
  for (const field of ["answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"]) {
    assert.equal(biased[field], exact[field]);
  }
});

test("five-call cap denies the sixth dispatch and suppresses partial answers", () => {
  const capped = record.scenarios.feedback_gain_iterative_cap5;
  assert.equal(capped.transport_dispatches, 5);
  assert.equal(capped.denied_before_dispatch, 1);
  assert.equal(capped.answer_count, 0);
  assert.equal(capped.direct_fallback_calls, 0);
});

test("browser validators reject changed results and external-request claims", async () => {
  const changed = structuredClone(record);
  changed.scenarios.feedback_gain_iterative_feedback_cap6.terminal_returned_rows += 1;
  assert.throws(() => validateFourConstraintFeedback(changed), /returned-row comparison/);
  const changedOverlap = structuredClone(record);
  changedOverlap.profiles.feedback_gain.region_in_department += 1;
  assert.throws(() => validateFourConstraintFeedback(changedOverlap), /overlap or profile summary/);
  assert.throws(
    () => validateFourConstraintFeedback({ ...record, external_requests: { graph: 1, openai: 0, sparql: 0 } }),
    /synthetic and offline/,
  );
  const invalidTraces = Buffer.from(compressed);
  invalidTraces[invalidTraces.length - 1] ^= 1;
  await assert.rejects(validateFourConstraintTraceArchive(invalidTraces, record));
});
