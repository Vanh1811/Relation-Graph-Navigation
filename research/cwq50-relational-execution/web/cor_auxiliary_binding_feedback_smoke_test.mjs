import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { gunzipSync } from "node:zlib";
import { readFile } from "node:fs/promises";
import test from "node:test";

const web = new URL(".", import.meta.url);

test("shared-binding page links its report, summary, and compressed traces", async () => {
  const html = await readFile(new URL("cor-auxiliary-binding-feedback.html", web), "utf8");
  const script = await readFile(new URL("cor-auxiliary-binding-feedback.mjs", web), "utf8");
  assert.match(html, /cor-auxiliary-binding-feedback\.mjs/);
  assert.match(html, /COR_AUXILIARY_BINDING_FEEDBACK\.md/);
  assert.match(html, /cor-auxiliary-binding-feedback-traces\.v1\.json\.gz/);
  assert.match(script, /cor-auxiliary-binding-feedback\.v1\.json/);
  assert.match(script, /DecompressionStream\("gzip"\)/);
  assert.match(script, /bound_statistics_input_variables/);
});

test("shared-binding summary records the conditional row reduction and parity", async () => {
  const summary = JSON.parse(
    await readFile(new URL("cor-auxiliary-binding-feedback.v1.json", web), "utf8"),
  );
  assert.equal(summary.schema, "cor-auxiliary-binding-feedback.v1");
  assert.equal(summary.fixture.triples, 171);
  assert.deepEqual(summary.fixture.external_requests, { graph: 0, openai: 0, sparql: 0 });
  assert.equal(summary.comparison.answer_only_second_join_rows, 10);
  assert.equal(summary.comparison.shared_variable_second_join_rows, 5);
  assert.equal(summary.comparison.second_join_rows_saved, 5);
  assert.equal(summary.comparison.terminal_rows_equal, true);
  assert.equal(summary.comparison.terminal_answers_and_multiplicity_equal, true);
  assert.equal(summary.comparison.statistics_work_equal, true);
});

test("compressed trace archive matches its digest and records auxiliary input bindings", async () => {
  const summary = JSON.parse(
    await readFile(new URL("cor-auxiliary-binding-feedback.v1.json", web), "utf8"),
  );
  const compressed = await readFile(new URL("cor-auxiliary-binding-feedback-traces.v1.json.gz", web));
  const bytes = gunzipSync(compressed);
  assert.equal(bytes.length, summary.trace_record_bytes);
  assert.equal(createHash("sha256").update(bytes).digest("hex"), summary.trace_record_sha256);
  const traces = JSON.parse(bytes.toString("utf8"));
  assert.deepEqual(Object.keys(traces.scenarios).sort(), [
    "answer_only_estimates",
    "shared_variable_estimates",
  ]);
  const plan = traces.scenarios.shared_variable_estimates.find(
    (event) => event.event_type === "plan_decision",
  );
  assert.ok(plan);
  assert.deepEqual(
    plan.adaptive_replan_by_step[1].candidates.map(
      (candidate) => candidate.bound_statistics_input_variables,
    ),
    [["answer", "organization"], ["answer", "organization"]],
  );
});
