import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { gunzipSync } from "node:zlib";
import { readFile } from "node:fs/promises";
import test from "node:test";

const web = new URL(".", import.meta.url);

test("batch-budget page links its summary, traces, and report", async () => {
  const html = await readFile(new URL("cor-feedback-batch-budget.html", web), "utf8");
  const script = await readFile(new URL("cor-feedback-batch-budget.mjs", web), "utf8");
  assert.match(html, /cor-feedback-batch-budget\.mjs/);
  assert.match(script, /cor-feedback-batch-budget\.v1\.json/);
  assert.match(html, /cor-feedback-batch-budget-traces\.v1\.json\.gz/);
  assert.match(html, /COR_FEEDBACK_BATCH_BUDGET\.md/);
  assert.match(html, /id="batch-results"/);
});

test("batch-budget renderer has a digest-checked trace verification path", async () => {
  const script = await readFile(new URL("cor-feedback-batch-budget.mjs", web), "utf8");
  assert.match(script, /DecompressionStream\("gzip"\)/);
  assert.match(script, /representative_trace_record_sha256/);
  assert.match(script, /adaptive_feedback_batches_used/);
  assert.match(script, /external_requests\.sparql !== 0/);
});

test("batch-budget summary exposes three schedules and the incremental second-pass result", async () => {
  const summary = JSON.parse(
    await readFile(new URL("cor-feedback-batch-budget.v1.json", web), "utf8"),
  );
  assert.equal(summary.fixture.total_fixtures, 60);
  assert.deepEqual(summary.fixture.feedback_batch_limits, [0, 1, 2]);
  assert.deepEqual(
    [
      summary.comparison.incremental_rows_saved_by_second_batch_overall.wins,
      summary.comparison.incremental_rows_saved_by_second_batch_overall.ties,
      summary.comparison.incremental_rows_saved_by_second_batch_overall.regressions,
    ],
    [4, 56, 0],
  );
});

test("compressed representative traces match the recorded digest and expose each cap", async () => {
  const summary = JSON.parse(
    await readFile(new URL("cor-feedback-batch-budget.v1.json", web), "utf8"),
  );
  const compressed = await readFile(new URL("cor-feedback-batch-budget-traces.v1.json.gz", web));
  const bytes = gunzipSync(compressed);
  assert.equal(
    createHash("sha256").update(bytes).digest("hex"),
    summary.representative_trace_record_sha256,
  );
  const traces = JSON.parse(bytes.toString("utf8"));
  assert.equal(Object.keys(traces.scenarios).length, 9);
  for (const [name, pair] of Object.entries(traces.scenarios)) {
    const limit = Number(name.slice(-1));
    const plan = pair[1].find((event) => event.event_type === "plan_decision");
    assert.equal(plan.adaptive_feedback_batch_limit, limit);
    assert.equal(plan.adaptive_feedback_batches_used, limit);
  }
});
