import test from "node:test";
import assert from "node:assert/strict";
import { summarizeIntegration } from "./cor-relational-integration.mjs";

const sample = {
  schema: "cor-relational-integration.v1",
  evidence_scope: "deterministic synthetic graph; not benchmark or accuracy evidence",
  path_candidates: { ids: ["m.alice", "m.blair", "m.cara"], count: 3 },
  constraints: [
    { relation_id: "rel.nationality", constant: "m.us" },
    { relation_id: "rel.profession", constant: "m.actor" },
  ],
  constrained_execution: {
    ids: ["m.alice"],
    count: 1,
    state: "complete",
    planned_relation_order: ["rel.nationality", "rel.profession", "rel.employer"],
    estimated_intermediate_rows: [
      { relation_id: "rel.nationality", rows: 2 },
      { relation_id: "rel.profession", rows: 1 },
      { relation_id: "rel.employer", rows: 1 },
    ],
  },
  cor_answer: { results: [{ id: "m.alice", name: "Alice Example" }] },
  trace: [{ event_type: "case_start" }, { event_type: "case_end" }],
  trace_validation_errors: [],
  incomplete_control: {
    execution_state: "truncated",
    observed_candidate_ids: ["m.alice"],
    emitted_ids: [],
    cor_answer_results: [],
    cor_answer_action: "INCOMPLETE_EXECUTION",
    direct_generation_fallback_calls: 0,
    trace: [{ event_type: "case_start" }, { event_type: "case_end" }],
    trace_validation_errors: [],
  },
  terminal_constraint_incomplete_control: {
    path_state: "complete",
    execution_state: "truncated",
    observed_candidate_ids: ["m.alice"],
    emitted_ids: [],
    cor_answer_action: "INCOMPLETE_EXECUTION",
    cor_answer_results: [],
    reasoning_calls: 1,
    direct_generation_fallback_calls: 0,
    trace: [{ event_type: "case_start" }, { event_type: "case_end" }],
    trace_validation_errors: [],
  },
  reasoner_selection_control: {
    selected_names: ["Alice Example", "Cara Example", "Unapproved Name"],
    path_candidate_ids: ["m.alice", "m.blair", "m.cara"],
    constraint_approved_ids: ["m.alice"],
    cor_answer_action: "Stop",
    cor_answer_results: [{ id: "m.alice", name: "Alice Example" }],
    trace_validation_errors: [],
  },
  empty_constraint_control: {
    path_state: "complete",
    execution_state: "complete",
    path_candidate_ids: ["m.alice", "m.blair", "m.cara"],
    emitted_ids: [],
    cor_answer_action: "NO_RELATIONAL_ANSWER",
    cor_answer_results: [],
    direct_generation_fallback_calls: 0,
    trace_validation_errors: [],
  },
  duplicate_name_control: {
    selected_names: ["Shared Person"],
    constraint_approved_ids: ["m.alice", "m.blair"],
    cor_answer_action: "Stop",
    cor_answer_results: [
      { id: "m.alice", name: "Shared Person" },
      { id: "m.blair", name: "Shared Person" },
    ],
    trace_validation_errors: [],
  },
  external_request_counts: { openai: 0, graph: 0, sparql: 0 },
};

test("summary shows the CoR path narrowed by complete typed constraints", () => {
  assert.deepEqual(summarizeIntegration(sample), {
    before: 3,
    after: 1,
    removed: 2,
    fractionRemoved: 2 / 3,
    relationOrder: ["rel.nationality", "rel.profession", "rel.employer"],
    intermediateRows: sample.constrained_execution.estimated_intermediate_rows,
    traceEventCount: 2,
    incompleteTraceEventCount: 2,
    incompleteObservedCount: 1,
    incompleteEmittedCount: 0,
    terminalConstraintTraceEventCount: 2,
    terminalConstraintObservedCount: 1,
    terminalConstraintEmittedCount: 0,
    reasonerSelectionCount: 3,
    approvedSelectionResultCount: 1,
    emptyConstraintInputCount: 3,
    emptyConstraintOutputCount: 0,
    duplicateDisplayNameBindingCount: 2,
    state: "complete",
  });
});

test("rejects mismatched CoR output or nonzero external request counts", () => {
  assert.throws(
    () => summarizeIntegration({ ...sample, cor_answer: { results: [{ id: "m.blair" }] } }),
    /CoR output/,
  );
  assert.throws(
    () => summarizeIntegration({ ...sample, external_request_counts: { ...sample.external_request_counts, sparql: 1 } }),
    /fully offline/,
  );
});

test("rejects incomplete trace validation evidence", () => {
  assert.throws(
    () => summarizeIntegration({ ...sample, trace_validation_errors: ["case_end_missing"] }),
    /validated execution trace/,
  );
});

test("rejects a truncated CoR run that reaches direct generation", () => {
  assert.throws(
    () => summarizeIntegration({
      ...sample,
      incomplete_control: {
        ...sample.incomplete_control,
        direct_generation_fallback_calls: 1,
      },
    }),
    /Truncated execution/,
  );
});

test("rejects reasoner selections outside executor-approved IDs", () => {
  assert.throws(
    () => summarizeIntegration({
      ...sample,
      reasoner_selection_control: {
        ...sample.reasoner_selection_control,
        cor_answer_results: [{ id: "m.cara", name: "Cara Example" }],
      },
    }),
    /executor-approved bindings/,
  );
});
