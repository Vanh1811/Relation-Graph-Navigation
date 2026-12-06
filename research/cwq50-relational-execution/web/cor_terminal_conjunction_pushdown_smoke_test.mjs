import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const root = dirname(fileURLToPath(import.meta.url));
const read = (name) => readFile(join(root, name), "utf8");

const [page, script, report, protocol, summaryText, traceText] = await Promise.all([
  read("cor-terminal-conjunction-pushdown.html"),
  read("cor-terminal-conjunction-pushdown.mjs"),
  read("../reports/COR_TERMINAL_CONJUNCTION_PUSHDOWN.md"),
  read("../reports/FROZEN_CWQ50_COMPARISON_PROTOCOL.md"),
  read("cor-terminal-conjunction-pushdown.v1.json"),
  read("cor-terminal-conjunction-pushdown-traces.v1.json"),
]);
const summary = JSON.parse(summaryText);
const traces = JSON.parse(traceText);

test("review page links the measured summary and scope", () => {
  assert.match(page, /cor-terminal-conjunction-pushdown\.mjs/);
  assert.match(script, /cor-terminal-conjunction-pushdown\.v1\.json/);
  assert.match(page, /COR_TERMINAL_CONJUNCTION_PUSHDOWN\.md/);
  assert.match(page, /FROZEN_CWQ50_COMPARISON_PROTOCOL\.md/);
  assert.equal(summary.fixture_design.total_end_to_end_runs, 48);
  assert.equal(summary.fixture_design.external_requests.model, 0);
  assert.equal(summary.fixture_design.external_requests.graph, 0);
  assert.equal(summary.fixture_design.external_requests.sparql, 0);
});

test("complete-budget outputs preserve typed answers and logical atom provenance", () => {
  assert.equal(summary.parity.same_answers_and_reconstructed_atom_provenance_at_cap_five, true);
  for (const fixture of summary.fixtures) {
    const control = fixture.conditions.per_atom_cap_5;
    const fused = fixture.conditions.conjunction_cap_5;
    assert.deepEqual(fused.answer_organization_bindings, control.answer_organization_bindings);
    assert.deepEqual(fused.answer_ids, control.answer_ids);
    assert.ok(control.lineage.every((row) => row.observed_query_row_count === 5));
    assert.ok(fused.lineage.every((row) => row.observed_query_row_count === 2));
    assert.ok(fused.lineage.every((row) => row.logical_atom_source_count === 4));
    assert.deepEqual(
      fused.lineage.map((row) => row.logical_atom_sources),
      control.lineage.map((row) => row.logical_atom_sources),
    );
    assert.ok(fused.lineage.every((row) => row.source_relations.length === 5));
  }
});

test("two-request gate completes fusion and suppresses incomplete control answers", () => {
  assert.equal(summary.parity.fused_plan_completes_at_two_while_atom_control_fails_closed, true);
  for (const fixture of summary.fixtures) {
    assert.notEqual(fixture.conditions.per_atom_cap_2.state, "complete");
    assert.deepEqual(fixture.conditions.per_atom_cap_2.answer_ids, []);
    assert.equal(fixture.conditions.conjunction_cap_2.state, "complete");
    assert.deepEqual(
      fixture.conditions.conjunction_cap_2.answer_ids,
      fixture.conditions.conjunction_cap_5.answer_ids,
    );
  }
});

test("stored representative trace evidence matches its digest and contains four atom sources", () => {
  const digest = createHash("sha256").update(traceText).digest("hex");
  assert.equal(digest, summary.representative_trace_record_sha256);
  assert.equal(traces.schema, "cor-terminal-conjunction-pushdown-traces.v1");
  assert.equal(traces.external_requests.model, 0);
  const fusedEvents = traces.scenarios.conjunction_cap_5.flat();
  const query = fusedEvents.find(
    (event) => event.event_type === "query_completed" && event.relation_ids?.length === 4,
  );
  assert.ok(query);
  assert.deepEqual(
    query.relation_ids.map((relation) => relation.relation_id).sort(),
    ["rel.a", "rel.b", "rel.c", "rel.d"],
  );
  assert.equal(query.atom_provenance_by_row[0].atom_sources.length, 4);
});

test("research notes keep the frozen cohort separate and live approval gated", () => {
  assert.match(report, /not a CWQ-50 or Fresh50 result/);
  assert.match(protocol, /primary architecture comparison is the paired relational control\/treatment/i);
  assert.match(protocol, /does not set a live CWQ request budget/);
  assert.match(protocol, /no live run is authorized/i);
});
