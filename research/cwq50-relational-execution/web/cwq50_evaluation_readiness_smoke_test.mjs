import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const page = await readFile(new URL("./cwq50-evaluation-readiness.html", import.meta.url), "utf8");

test("readiness page reports a blocked frozen-cohort state", () => {
  assert.match(page, /CWQ50_BLOCKED/);
  assert.match(page, /Verified · 50 ordered IDs/);
  assert.match(page, /0\/50 eligible predictions/);
  assert.match(page, /no actual CWQ records, traces, or ledgers/);
});

test("readiness page separates actual cohort evidence from synthetic tests", () => {
  assert.match(page, /synthetic fixture tests/);
  assert.match(page, /No synthetic score is a CWQ result/);
  assert.match(page, /Current external request allowance: 0/);
  assert.match(page, /31 representable · 15 unsupported · 4 uncertain/);
  assert.match(page, /All 50 real questions remain ungrounded/);
  assert.match(page, /0\/50 · no live discovery artifacts/);
});

test("readiness page links to the runbook and evidence report", () => {
  assert.match(page, /CWQ50_EVALUATION_READINESS\.md/);
  assert.match(page, /NSCC_CWQ50_EXECUTION_RUNBOOK\.md/);
  assert.match(page, /FROZEN_CWQ50_HARNESS\.md/);
  assert.match(page, /CWQ50_GROUNDING_PILOT_READINESS\.md/);
});
