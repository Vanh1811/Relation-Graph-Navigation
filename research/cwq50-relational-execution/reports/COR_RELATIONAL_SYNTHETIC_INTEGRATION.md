# CoR Relational Integration: Synthetic Evidence

**Date:** 2026-12-06

**Branch:** `research/cwq50-relational-execution-2026-12-02`

**Evidence scope:** deterministic in-memory synthetic fixtures; no benchmark evaluation

## Hypothesis

The existing CoR DFS can retain its relation-path decisions while a typed relational executor checks explicit answer predicates against the terminal binding. The executor should preserve CoR's forward/reverse direction, enforce that constrained answers come from the selected path, and emit no answers when either path retrieval or terminal constraint evaluation is incomplete.

## Implementation

`chain_of_relations/methods/cor/agent.py` now accepts an optional `relational_executor_adapter`. `answer(..., relational_constraints=...)` passes the active path and constraints to the adapter. The adapter returns complete path candidates separately from terminal constraint candidates. CoR reasons over the path candidates and applies the constraint result only after it selects `Stop` or `Constraint`, so predicates do not alter intermediate candidates used for a `Forward` decision. A constrained ID outside the current path is rejected.

An incomplete path query returns `INCOMPLETE_EXECUTION` before reasoning. If the path is complete but terminal constraint evaluation is incomplete, CoR suppresses terminal answers and bypasses direct generation. Supplying constraints without an adapter returns an error instead of silently ignoring them. The no-adapter path retains its existing direct-generation fallback.

The phase-local bridge compiles each CoR relation chain and answer predicate into typed URI atoms joined on the shared `answer` variable. It invokes the existing planner and executor and validates the full `cwq50.trace.v1` envelope. Only the in-memory adapter is used in these fixtures.

## Observed behavior

### Single-hop reverse path

- The synthetic CoR path reaches three employees through `rel.employer` in reverse direction.
- Reasoning sees all three path candidates.
- The terminal conjunction checks nationality and profession on the same URI binding and emits only `m.alice`.
- Candidate count falls from **3 to 1** (2/3 of candidates in this fixture). This is synthetic set reduction, not an accuracy or benchmark gain.
- Exact fixture summaries order the atoms as `rel.nationality`, `rel.profession`, then `rel.employer`, with estimated intermediate rows **2 → 1 → 1**.
- The final CoR result ID matches the executor ID. Its 11-event trace validates with no errors.

### Mixed-direction two-hop path

The real CoR answer loop traverses `rel.employer` in reverse and `rel.manager` forward. At the intermediate employee node, the reasoning stub sees both employees even though the answer predicates would match only one employee at that prefix. It chooses `Forward`; the terminal manager candidates then pass through the shared-answer constraints, which emit only `m.manager1`. This catches the earlier prefix-filtering defect.

### Completeness controls

- When the path query is capped and truncated, CoR returns `INCOMPLETE_EXECUTION` before reasoning, emits no results, and does not invoke direct generation.
- In a separate fixture, the path query is complete but a terminal predicate scan is truncated. CoR reaches its `Stop` decision, then returns `INCOMPLETE_EXECUTION` with no results and no direct-generation fallback. The trace records one observed candidate and zero emitted IDs, and validates.
- A constraint list without an adapter fails before DFS. With no adapter and no constraints, the existing direct-generation fallback remains available.

Every fixture uses fixed synthetic triples and deterministic method overrides. Tests forbid socket connections in the integration cases. The reported execution context records zero OpenAI/model, graph, SPARQL, token, and cost requests.

## Exact checks

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_relational_*.py' -q` — **41/41 passed**.
- The `test_join_planner.py` suite — **18/18 passed**.
- The `test_memory_adapter.py` suite — **8/8 passed**.
- The `test_trace_contract.py` suite — **18/18 passed**.
- The `test_request_budget.py` suite — **4/4 passed**.
- The `test_relational_demo.py` suite — **14/14 passed**.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_relational_integration.py' -q` — **9/9 passed**.
- `node --check` for both relational demo modules — **passed**.
- `node --test research/cwq50-relational-execution/web/cor_relational_integration_smoke_test.mjs` — **4/4 passed**.
- `node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs` — **6/6 passed**.
- `python3 -m diagnostics.offline_cor_integration --output /private/tmp/cor-relational-integration-final-review.json` — **passed**; the web summary validator read the generated record and confirmed 3→1 output, the plan order, and both incomplete controls. The file was created outside the repository.

The first integration run exposed a stale fixture constructor argument and an indentation error during the terminal-hook edit; both were repaired. A web smoke assertion then failed because its expected summary omitted the newly added terminal-constraint metrics; the assertion was updated. All listed final checks pass.

## Limits and missing evidence

This verifies control flow and typed joins on synthetic in-memory triples. Relation search, relation pruning, and model reasoning are deterministic fixture overrides. It does not establish live Freebase behavior, completeness of a remote graph adapter, model decisions, runtime cost, CWQ/Fresh50 accuracy, or benchmark improvement. The two-hop path is a small deterministic fixture, not a sample of the frozen CWQ-50 cohort. No cohort rows, gold answers, Fresh50 results, or holdouts were used.

## Next authorized work

Test answer-selection boundaries: if CoR's reasoner names a subset, only executor-approved bindings may be returned; and a complete empty constrained result must not fall through to direct generation. Continue with offline fixtures only. Keep the frozen CWQ-50 cohort unchanged and do not make live OpenAI or SPARQL calls without separate explicit approval.
