# CoR Relational Integration: Synthetic Evidence

**Date:** 2026-12-06

**Branch:** `research/cwq50-relational-execution-2026-12-02`

**Evidence scope:** deterministic in-memory synthetic fixtures; no benchmark evaluation

## Hypothesis

The existing CoR DFS can retain its relation-path decisions while a typed relational executor checks explicit answer predicates against the terminal binding. The executor should preserve CoR's forward/reverse direction, enforce that constrained answers come from the selected path, and emit no answers when either path retrieval or terminal constraint evaluation is incomplete.

## Implementation

`chain_of_relations/methods/cor/agent.py` accepts an optional `relational_executor_adapter`. Prefix calls execute only the directed relation path and return complete path candidates. After CoR selects `Stop` or `Constraint`, the agent rechecks the selected path and executes the answer predicates joined on the typed `answer` variable. It compares terminal path IDs with the IDs shown to the reasoner; if they differ, the agent returns `INCOMPLETE_EXECUTION` to avoid answering from a changed snapshot. Every prefix and terminal trace is retained in `relational_execution.executions`.

An incomplete path query returns `INCOMPLETE_EXECUTION` before reasoning. If the path is complete but terminal constraint evaluation is incomplete, CoR suppresses terminal answers and bypasses direct generation. Supplying constraints without an adapter returns an error instead of silently ignoring them. The no-adapter path retains its existing direct-generation fallback.

The phase-local bridge compiles each CoR relation chain and answer predicate into typed URI atoms joined on the shared `answer` variable. It invokes the existing planner and executor and validates the full `cwq50.trace.v1` envelope. Only the in-memory adapter is used in these fixtures.

## Observed behavior

### Single-hop reverse path

- The synthetic CoR path reaches three employees through `rel.employer` in reverse direction.
- Reasoning sees all three path candidates.
- The terminal conjunction checks nationality and profession on the same URI binding and emits only `m.alice`.
- Candidate count falls from **3 to 1** (2/3 of candidates in this fixture). This is synthetic set reduction, not an accuracy or benchmark gain.
- Exact fixture summaries order the atoms as `rel.nationality`, `rel.profession`, then `rel.employer`, with estimated intermediate rows **2 → 1 → 1**.
- The final CoR result ID matches the executor ID. The trace contains the baseline path query, the constrained execution, and both terminal-selection records (13 events total); it validates with no errors.

### Mixed-direction two-hop path

The real CoR answer loop traverses `rel.employer` in reverse and `rel.manager` forward. At the intermediate employee node, the reasoning stub sees both employees even though the answer predicates would match only one employee at that prefix. It chooses `Forward`; the terminal manager candidates then pass through the shared-answer constraints, which emit only `m.manager1`. This catches the earlier prefix-filtering defect.

### Predicate scheduling and adapter query counts

The two-hop fixture compares both schedules against the same fixed triples and verifies the same terminal ID, `m.manager1`:

- Terminal-only scheduling makes **9** in-memory adapter atom queries: path-only prefix reads `1 + 2`, then a terminal baseline and constrained plan use `6`.
- The eager comparator runs the path and answer predicates at each prefix: **4 + 6 = 10** queries.
- This fixture saves **1/10 (10%)** of adapter atom queries. The separate one-hop fixture shows the cost tradeoff: **5** terminal-only queries versus **4** eager queries, because the selected path is read again at `Stop`.

These are counts of local synthetic atom operations. They do not measure remote requests, backend batching, latency, or monetary cost. The repeated terminal path read also creates a consistency risk; a graph-change control adds a new path ID between the reasoner's read and the terminal recheck, and confirms that CoR suppresses the answer.

The same comparison at three hops follows reverse `rel.employer`, then forward `rel.manager` and `rel.located_in`. CoR sees the complete candidate set at each `Forward`/`Stop` decision. Terminal-only scheduling makes **14** queries (`1 + 2 + 3` prefix reads, then `8` for the terminal path-plus-constraint plan); eager scheduling makes **18** (`4 + 6 + 8`). Both emit `m.city1`, so this fixture saves **4/18 (22.2%)** of adapter atom calls. This is a deeper synthetic fixture, not evidence of typical CWQ path depth or remote-cost reduction.

### Completeness controls

- When the path query is capped and truncated, CoR records both observed path candidates but returns `INCOMPLETE_EXECUTION` before reasoning, emits no results, and does not invoke direct generation.
- In a separate fixture, the path query is complete but a terminal predicate scan is truncated. CoR reaches its `Stop` decision, then returns `INCOMPLETE_EXECUTION` with no results and no direct-generation fallback. The terminal trace records the one observed constrained candidate and zero emitted IDs, and validates.
- A constraint list without an adapter fails before DFS. With no adapter and no constraints, the existing direct-generation fallback remains available.

### Answer-selection controls

The reasoning stub selects `Cara Example`, `Alice Example`, and an unknown name. The typed constraints approve only `m.alice`; the returned CoR result contains only that URI. A second fixture has a complete path with three candidates and a complete empty constraint result; CoR returns `NO_RELATIONAL_ANSWER` and makes no direct-generation call.

A duplicate-name fixture gives `m.alice` and `m.blair` the same display name, selects that name once, and verifies that both executor-approved URI IDs survive in the answer. The selected name does not become a join key or collapse the typed bindings.

## Archived cohort evidence availability

The preserved `BASELINE_01_COVERAGE.md` records **0/50** saved CoR predictions, **0/50** TGAR predictions, and **0/50** diagnostic traces for the frozen CWQ-50 IDs across the audited historical result directories. The local `offline-replay/` bundle is explicitly a separate mixed Fresh50 diagnostic. The frozen-only inference projection referenced by the archived cohort notes is absent from this checkout. The combined `datasets/cwq/cwq.json` file was not opened because it may contain records outside the authorized development cohort. Therefore no exact-cohort offline replay can be run from the currently available local artifacts.

Every fixture uses fixed synthetic triples and deterministic method overrides. Tests forbid socket connections in the integration cases. The reported execution context records zero OpenAI/model, graph, SPARQL, token, and cost requests.

## Exact checks

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_relational_*.py' -q` — **41/41 passed**.
- The `test_join_planner.py` suite — **18/18 passed**.
- The `test_memory_adapter.py` suite — **8/8 passed**.
- The `test_trace_contract.py` suite — **18/18 passed**.
- The `test_request_budget.py` suite — **4/4 passed**.
- The `test_relational_demo.py` suite — **14/14 passed**.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_relational_integration.py' -q` — **14/14 passed**, including terminal-only predicate scheduling, two- and three-hop query counts, and changed-snapshot suppression.
- `node --check` for both relational demo modules — **passed**.
- `node --test research/cwq50-relational-execution/web/cor_relational_integration_smoke_test.mjs` — **8/8 passed**, including query-count, snapshot-consistency, selection, empty-result, and duplicate-name checks.
- `node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs` — **6/6 passed**.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. python3 -m diagnostics.offline_cor_integration --output /private/tmp/cor-relational-depth3-review.json` — **passed**; the web summary validator accepted the generated record. The artifact records four validated three-hop execution traces, adapter call counts **14 vs 18** with answer parity (`m.city1`), two-hop **9 vs 10**, the one-hop **5 vs 4** tradeoff, and fail-closed snapshot-change evidence. The file was created outside the repository.

Initial integration checks exposed a stale fixture constructor argument, an indentation error, a missing fixture import, an outdated prefix-filtering assertion, and web smoke expectations that omitted newly added controls; these were repaired before the final passing runs. All listed final checks pass.

## Limits and missing evidence

This verifies control flow and typed joins on synthetic in-memory triples. Relation search, relation pruning, and model reasoning are deterministic fixture overrides. The query-count result is local adapter-operation evidence, not a remote-cost or runtime result. It does not establish live Freebase behavior, completeness of a remote graph adapter, model decisions, CWQ/Fresh50 accuracy, or benchmark improvement. The path fixtures are small and hand-authored, not a sample of the frozen CWQ-50 cohort. No cohort rows, gold answers, Fresh50 results, or holdouts were used.

## Next authorized work

Evaluate reusing the already retrieved terminal path rows as a typed input binding table for answer constraints, aiming to eliminate the terminal path reread while preserving source-row provenance, completeness, and snapshot consistency. Keep the fixture offline; do not make live OpenAI/SPARQL calls.
