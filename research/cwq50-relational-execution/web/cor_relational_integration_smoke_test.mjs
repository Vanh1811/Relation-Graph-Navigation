import test from "node:test";
import assert from "node:assert/strict";
import { summarizeIntegration } from "./cor-relational-integration.mjs";

const mockHistory = (counts, terminalIndex = counts.length - 1, terminalSeedReused = true) => counts.map((queryCount, index) => ({
  terminal_constraints_applied: index === terminalIndex,
  path_seed_reused: index === terminalIndex && terminalSeedReused,
  query_count: queryCount,
  trace: Array.from({ length: queryCount }, () => ({ event_type: "query_completed" })),
  trace_validation_errors: [],
}));

const sample = {
  schema: "cor-relational-integration.v2",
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
    planned_relation_order: ["rel.nationality", "rel.profession"],
    estimated_intermediate_rows: [
      { relation_id: "rel.nationality", rows: 2 },
      { relation_id: "rel.profession", rows: 1 },
    ],
  },
  cor_answer: { results: [{ id: "m.alice", name: "Alice Example" }] },
  trace: [{ event_type: "case_start" }, { event_type: "case_end" }],
  trace_validation_errors: [],
  adapter_query_count: 3,
  execution_history: [
    { terminal_constraints_applied: false, path_seed_reused: false, trace: [{ event_type: "execution_context" }], trace_validation_errors: [] },
    { terminal_constraints_applied: true, path_seed_reused: true, trace: [{ event_type: "execution_context" }], trace_validation_errors: [] },
  ],
  snapshot_consistency: {
    status: "consistent",
    reasoner_path_ids: ["m.alice", "m.blair", "m.cara"],
    terminal_path_ids: ["m.alice", "m.blair", "m.cara"],
  },
  mock_sparql_adapter_integration: {
    execution_source: "injected_sparql_json_transport",
    snapshot_token_source: "typed synthetic graph content hash",
    path_candidate_ids: ["m.alice", "m.blair", "m.cara"],
    constraint_approved_ids: ["m.alice"],
    cor_answer_action: "Stop",
    cor_answer_results: [{ id: "m.alice", name: "Alice Example" }],
    adapter_query_count: 3,
    query_calls_by_cor_execution: [1, 2],
    path_seed_reused: true,
    snapshot_consistent: true,
    trace_validation_errors: [[], []],
    execution_history: mockHistory([1, 2]),
    no_snapshot_control: {
      path_candidate_ids: ["m.alice", "m.blair", "m.cara"],
      constraint_state: "failed",
      cor_answer_action: "INCOMPLETE_EXECUTION",
      cor_answer_results: [],
      adapter_query_count: 1,
      query_calls_by_cor_execution: [1, 0],
      path_seed_reused: false,
      snapshot_consistent: false,
      terminal_query_event_count: 0,
      trace_validation_errors: [[], []],
      execution_history: mockHistory([1, 0], 1, false),
    },
    multi_hop_controls: {
      two_hop: {
        constraint_approved_ids: ["m.manager1"],
        cor_answer_results: [{ id: "m.manager1", name: "Manager One" }],
        query_calls_by_cor_execution: [1, 2, 2],
        adapter_query_count: 5,
        directions: ["rel.employer:reverse", "rel.manager:forward"],
        trace_validation_errors: [[], [], []],
        execution_history: mockHistory([1, 2, 2]),
      },
      three_hop: {
        constraint_approved_ids: ["m.city1"],
        cor_answer_results: [{ id: "m.city1", name: "City One" }],
        query_calls_by_cor_execution: [1, 2, 3, 2],
        adapter_query_count: 8,
        directions: ["rel.employer:reverse", "rel.located_in:forward", "rel.manager:forward"],
        trace_validation_errors: [[], [], [], []],
        execution_history: mockHistory([1, 2, 3, 2]),
      },
    },
    completeness_controls: {
      truncated_path: {
        execution_state: "truncated",
        cor_answer_action: "INCOMPLETE_EXECUTION",
        cor_answer_results: [],
        reasoning_calls: 0,
        direct_generation_fallback_calls: 0,
        query_calls_by_cor_execution: [1],
        trace_validation_errors: [[]],
        execution_history: mockHistory([1], -1, false),
      },
      truncated_terminal_constraints: {
        binding_pushdown_enabled: false,
        path_state: "complete",
        execution_state: "truncated",
        cor_answer_action: "INCOMPLETE_EXECUTION",
        cor_answer_results: [],
        reasoning_calls: 1,
        direct_generation_fallback_calls: 0,
        query_calls_by_cor_execution: [1, 1],
        transport_response_row_count: 3,
        trace_validation_errors: [[], []],
        execution_history: mockHistory([1, 1]),
      },
      values_filtered_terminal_constraints: {
        binding_pushdown_enabled: true,
        path_state: "complete",
        execution_state: "complete",
        cor_answer_action: "Stop",
        cor_answer_results: [{ id: "m.alice", name: "Alice Example" }],
        reasoning_calls: 1,
        direct_generation_fallback_calls: 0,
        query_calls_by_cor_execution: [1, 1],
        transport_response_row_count: 2,
        binding_pushdown_events: [{ applied: true }],
        trace_validation_errors: [[], []],
        execution_history: mockHistory([1, 1]),
      },
    },
  },
  two_hop_query_cost_comparison: {
    single_hop: {
      terminal_only_query_calls_by_execution: [1, 2],
      terminal_only_query_calls_total: 3,
      eager_query_calls_total: 4,
      query_calls_avoided: 1,
      answer_ids: ["m.alice"],
    },
    deferred_terminal_only: {
      query_calls_by_cor_execution: [1, 2, 2],
      query_calls_total: 5,
      terminal_constraint_executions: 1,
      answer_ids: ["m.manager1"],
    },
    eager_constraints_on_each_prefix: {
      query_calls_by_prefix: [4, 6],
      query_calls_total: 10,
      answer_ids: ["m.manager1"],
    },
    query_calls_avoided: 5,
    query_call_reduction_fraction: 0.5,
  },
  three_hop_query_cost_comparison: {
    terminal_only: {
      query_calls_by_cor_execution: [1, 2, 3, 2],
      query_calls_total: 8,
      answer_ids: ["m.city1"],
    },
    eager_constraints_at_each_prefix: {
      query_calls_by_prefix: [4, 6, 8],
      query_calls_total: 18,
      answer_ids: ["m.city1"],
    },
    query_calls_avoided: 10,
    query_call_reduction_fraction: 10 / 18,
    execution_history: [1, 2, 3, 2].map((queryCount, index) => ({
      terminal_constraints_applied: index === 3,
      path_seed_reused: index === 3,
      trace: Array.from({ length: queryCount }, () => ({ event_type: "query_completed" })),
      trace_validation_errors: [],
    })),
  },
  snapshot_mismatch_control: {
    reasoner_path_ids: ["m.alice", "m.blair"],
    terminal_seed_path_ids: ["m.alice", "m.blair"],
    terminal_query_calls_by_execution: [1, 0],
    path_seed_reused_by_execution: [false, false],
    execution_state: "inconsistent_snapshot",
    snapshot_consistency: {
      status: "mismatch",
      reasoner_path_ids: ["m.alice", "m.blair"],
      terminal_path_ids: ["m.alice", "m.blair"],
      path_seed_snapshot_sha256: "a".repeat(64),
      terminal_snapshot_sha256: "b".repeat(64),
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
    relationOrder: ["rel.nationality", "rel.profession"],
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
    singleHopDeferredQueries: 3,
    singleHopEagerQueries: 4,
    twoHopDeferredQueries: 5,
    twoHopEagerQueries: 10,
    twoHopQueryReductionFraction: 0.5,
    twoHopAnswerIds: ["m.manager1"],
    threeHopDeferredQueries: 8,
    threeHopEagerQueries: 18,
    threeHopQueryReductionFraction: 10 / 18,
    threeHopAnswerIds: ["m.city1"],
    snapshotPathCandidateCount: 2,
    snapshotTerminalCandidateCount: 2,
    mockSparqlQueryCount: 3,
    mockSparqlAnswerIds: ["m.alice"],
    mockSparqlNoTokenQueryCount: 1,
    mockSparqlTwoHopQueryCount: 5,
    mockSparqlTwoHopAnswerIds: ["m.manager1"],
    mockSparqlThreeHopQueryCount: 8,
    mockSparqlThreeHopAnswerIds: ["m.city1"],
    mockSparqlTruncatedPathState: "truncated",
    mockSparqlTruncatedConstraintState: "truncated",
    mockSparqlValuesFilterRowsSaved: 1,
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

test("rejects query-count changes that alter answers or hide the one-hop savings", () => {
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
          query_calls_avoided: 0,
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
