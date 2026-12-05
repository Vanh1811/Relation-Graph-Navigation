import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { summarizeCorChunkSensitivity } from "./cor-chunk-sensitivity.mjs";

const web = new URL("./", import.meta.url);
const record = JSON.parse(await readFile(new URL("cor-chunk-sensitivity.v1.json", web), "utf8"));
const html = await readFile(new URL("cor-chunk-sensitivity.html", web), "utf8");

test("sensitivity page presents the synthetic evidence boundary", () => {
  assert.match(html, /Local fixture measurements only/);
  assert.match(html, /same five-call cap/);
  assert.match(html, /not endpoint-cost or benchmark results/);
  assert.deepEqual(record.external_requests, { graph: 0, openai: 0, sparql: 0 });
});

test("all 15 candidate and decoy settings validate", () => {
  const summary = summarizeCorChunkSensitivity(record);
  assert.equal(summary.grid.length, 15);
  assert.deepEqual(summary.fixture.candidate_counts, [128, 256, 257, 384, 512]);
  assert.deepEqual(summary.fixture.decoy_rows_per_predicate, [0, 128, 512]);
});

test("zero-decoy points expose chunk calls that return no fewer rows", () => {
  const summary = summarizeCorChunkSensitivity(record);
  const zeroDecoyPoints = summary.grid.filter((point) => point.decoy_rows_per_predicate === 0);
  assert.equal(zeroDecoyPoints.length, 5);
  for (const point of zeroDecoyPoints) {
    assert.equal(point.comparison.row_reduction, 0);
    if (point.candidate_count > 256) assert.ok(point.comparison.additional_dispatches > 0);
  }
});

test("dense decoy points reduce rows while preserving answers and lineage", () => {
  const points = summarizeCorChunkSensitivity(record).grid.filter(
    (point) => point.decoy_rows_per_predicate === 512,
  );
  for (const point of points) {
    assert.equal(point.comparison.row_reduction, 1024);
    assert.equal(point.comparison.same_answer_ids, true);
    assert.equal(point.comparison.same_lineage_shape, true);
  }
});

test("validator rejects external traffic and mismatched answer evidence", () => {
  assert.throws(
    () => summarizeCorChunkSensitivity({ ...record, external_requests: { graph: 0, openai: 0, sparql: 1 } }),
    /synthetic and offline/,
  );
  const changed = structuredClone(record);
  changed.grid[0].chunked_values.answer_ids_sha256 = "invalid";
  assert.throws(() => summarizeCorChunkSensitivity(changed), /parity failed/);
});
