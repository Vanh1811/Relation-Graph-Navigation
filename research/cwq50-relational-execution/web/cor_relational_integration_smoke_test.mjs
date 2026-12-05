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
  adapter_query_count: 5,
  execution_history: [
    { terminal_constraints_applied: false, trace: [{ event_type: "execution_context" }], trace_validation_errors: [] },
    { terminal_constraints_applied: true, trace: [{ event_type: "execution_context" }], trace_validation_errors: [] },
  ],
  snapshot_consistency: {
    status: "consistent",
    reasoner_path_ids: ["m.alice", "m.blair", "m.cara"],
    terminal_path_ids: ["m.alice", "m.blair", "m.cara"],
  },
  two_hop_query_cost_comparison: {
    single_hop: {
      terminal_only_query_calls_by_execution: [1, 4],
      terminal_only_query_calls_total: 5,
      eager_query_calls_total: 4,
      query_calls_added: 1,
      answer_ids: ["m.alice"],
    },
    deferred_terminal_only: {
      query_calls_by_cor_execution: [1, 2, 6],
      query_calls_total: 9,
      terminal_constraint_executions: 1,
      answer_ids: ["m.manager1"],
    },
    eager_constraints_on_each_prefix: {
      query_calls_by_prefix: [4, 6],
      query_calls_total: 10,
      answer_ids: ["m.manager1"],
    },
    query_calls_avoided: 1,
    query_call_reduction_fraction: 0.1,
  },
  three_hop_query_cost_comparison: {
    terminal_only: {
      query_calls_by_cor_execution: [1, 2, 3, 8],
      query_calls_total: 14,
      answer_ids: ["m.city1"],
    },
    eager_constraints_at_each_prefix: {
      query_calls_by_prefix: [4, 6, 8],
      query_calls_total: 18,
      answer_ids: ["m.city1"],
    },
    query_calls_avoided: 4,
    query_call_reduction_fraction: 4 / 18,
    execution_history: [1, 2, 3, 8].map((queryCount, index) => ({
      terminal_constraints_applied: index === 3,
      trace: Array.from({ length: queryCount }, () => ({ event_type: "query_completed" })),
      trace_validation_errors: [],
    })),
  },
  snapshot_mismatch_control: {
    reasoner_path_ids: ["m.alice", "m.blair"],
    terminal_recheck_path_ids: ["m.alice", "m.blair", "m.new"],
    execution_state: "inconsistent_snapshot",
    snapshot_consistency: {
      status: "mismatch",
      reasoner_path_ids: ["m.alice", "m.blair"],
      terminal_path_ids: ["m.alice", "m.blair", "m.new"],
    },
    cor_answer_action: "INCOMPLETE_EXECUTION",
    cor_answer_results: [],
    direct_generation_fallback_calls: 0,
    trace_validation_errors: [[], []],
  },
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
    singleHopDeferredQueries: 5,
    singleHopEagerQueries: 4,
    twoHopDeferredQueries: 9,
    twoHopEagerQueries: 10,
    twoHopQueryReductionFraction: 0.1,
    twoHopAnswerIds: ["m.manager1"],
    threeHopDeferredQueries: 14,
    threeHopEagerQueries: 18,
    threeHopQueryReductionFraction: 4 / 18,
    threeHopAnswerIds: ["m.city1"],
    snapshotPathCandidateCount: 2,
    snapshotTerminalCandidateCount: 3,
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

test("rejects query-count changes that alter answers or hide the one-hop overhead", () => {
  assert.throws(
    () => summarizeIntegration({
      ...sample,
      two_hop_query_cost_comparison: {
        ...sample.two_hop_query_cost_comparison,
        eager_constraints_on_each_prefix: {
          ...sample.two_hop_query_cost_comparison.eager_constraints_on_each_prefix,
          answer_ids: ["m.manager2"],
        },
      },
    }),
    /query-count comparison/,
  );
  assert.throws(
    () => summarizeIntegration({
      ...sample,
      two_hop_query_cost_comparison: {
        ...sample.two_hop_query_cost_comparison,
        single_hop: {
          ...sample.two_hop_query_cost_comparison.single_hop,
          query_calls_added: 0,
        },
      },
    }),
    /query-count comparison/,
  );
});

test("rejects a changed terminal path that is allowed to emit an answer", () => {
  assert.throws(
    () => summarizeIntegration({
      ...sample,
      snapshot_mismatch_control: {
        ...sample.snapshot_mismatch_control,
        cor_answer_results: [{ id: "m.new", name: "New Example" }],
      },
    }),
    /changed terminal path snapshot/,
  );
});

test("rejects three-hop query metrics without complete prefix traces or answer parity", () => {
  assert.throws(
    () => summarizeIntegration({
      ...sample,
      three_hop_query_cost_comparison: {
        ...sample.three_hop_query_cost_comparison,
        eager_constraints_at_each_prefix: {
          ...sample.three_hop_query_cost_comparison.eager_constraints_at_each_prefix,
          answer_ids: ["m.city2"],
        },
      },
    }),
    /Three-hop query comparison/,
  );
  assert.throws(
    () => summarizeIntegration({
      ...sample,
      three_hop_query_cost_comparison: {
        ...sample.three_hop_query_cost_comparison,
        execution_history: sample.three_hop_query_cost_comparison.execution_history.slice(0, 3),
      },
    }),
    /Three-hop query comparison/,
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
