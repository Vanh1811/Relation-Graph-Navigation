# CoR Relational Integration: Synthetic Evidence

**Date:** 2026-12-06

**Branch:** `research/cwq50-relational-execution-2026-12-02`

**Evidence scope:** deterministic in-memory synthetic fixtures; no benchmark evaluation

## Hypothesis

The existing CoR DFS can retain its relation-path decisions while a typed relational executor checks explicit answer predicates against the terminal binding. The executor should preserve CoR's forward/reverse direction, enforce that constrained answers come from the selected path, and emit no answers when either path retrieval or terminal constraint evaluation is incomplete.

## Implementation

`chain_of_relations/methods/cor/agent.py` accepts an optional `relational_executor_adapter`. Prefix calls execute only the directed relation path and retain complete typed `BindingRow` objects in an opaque `CoRPathSeed`. After CoR selects `Stop` or `Constraint`, the agent executes a constraint-only plan and natural-joins it with those path rows on the typed `answer` variable. The bridge checks the compiled path hash, relation sequence, and current graph snapshot hash before issuing constraint queries. A mismatch returns `INCOMPLETE_EXECUTION` with no terminal query. Every prefix and terminal trace is retained in `relational_execution.executions`; the seed merge records the source query and row IDs.

An incomplete path query returns `INCOMPLETE_EXECUTION` before reasoning. If the path is complete but terminal constraint evaluation is incomplete, CoR suppresses terminal answers and bypasses direct generation. Supplying constraints without an adapter returns an error instead of silently ignoring them. The no-adapter path retains its existing direct-generation fallback.

The phase-local bridge compiles CoR paths and answer predicates into separate typed plans. The existing planner orders the terminal predicates, and the executor accepts typed runtime seed rows while preserving lineage and completeness. The trace reports the source path execution and seed merge. Only the in-memory adapter is used in these fixtures.

## Observed behavior

### Single-hop reverse path

- The synthetic CoR path reaches three employees through `rel.employer` in reverse direction.
- Reasoning sees all three path candidates.
- The terminal conjunction checks nationality and profession on the same URI binding and emits only `m.alice`.
- Candidate count falls from **3 to 1** (2/3 of candidates in this fixture). This is synthetic set reduction, not an accuracy or benchmark gain.
- The terminal planner orders `rel.nationality` and `rel.profession`, with estimated intermediate rows **2 → 1**. The path relation is not queried again.
- The final CoR result ID matches the executor ID. Its terminal trace contains two constraint queries and two merge records; the path query and its row IDs remain in the preceding prefix trace and seed-merge evidence. Both traces validate with no errors.

### Mixed-direction two-hop path

The real CoR answer loop traverses `rel.employer` in reverse and `rel.manager` forward. At the intermediate employee node, the reasoning stub sees both employees even though the answer predicates would match only one employee at that prefix. It chooses `Forward`; the terminal manager candidates then pass through the shared-answer constraints, which emit only `m.manager1`. This catches the earlier prefix-filtering defect.

### Predicate scheduling and adapter query counts

The one-, two-, and three-hop fixtures compare both schedules against the same fixed triples and verify identical terminal IDs (`m.alice`, `m.manager1`, and `m.city1`):

- Seeded terminal execution makes **3** one-hop calls (`1` path + `2` predicates), **5** two-hop calls (`1 + 2` path + `2` predicates), and **8** three-hop calls (`1 + 2 + 3` path + `2` predicates).
- The eager comparator executes the complete path and answer predicates at each prefix: **4** one-hop, **4 + 6 = 10** two-hop, and **4 + 6 + 8 = 18** three-hop calls.
- Binding reuse avoids **1/4 (25%)**, **5/10 (50%)**, and **10/18 (55.6%)** of local atom calls, respectively, with unchanged answer IDs. This removes the prior one-hop reread regression.

These are counts of local synthetic atom operations. They do not measure remote requests, backend batching, latency, or monetary cost. A graph-change control mutates the graph after the reasoner's path read. The terminal adapter observes a different snapshot hash, rejects the seed, makes zero terminal atom calls, and CoR returns no answer.

At three hops, the path traverses reverse `rel.employer`, then forward `rel.manager` and `rel.located_in`. CoR sees the complete candidate set at each `Forward`/`Stop` decision. The terminal filter plan joins directly to the existing `answer` rows; both schedules emit `m.city1`. This fixture does not establish typical CWQ path depth or remote-cost reduction.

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

The seed-reuse differential suite generates all **14** forward/reverse direction patterns across one-, two-, and three-hop paths. It compares typed row multisets from the seeded terminal join to a nested full-path-plus-constraints reference evaluator, checks that source path query/row IDs survive, and validates both traces. The fixtures include duplicate input triples and a lexical `7` literal with the wrong datatype. Separate controls distinguish a complete empty join from a truncated constraint response that observes a candidate but emits none.

### KGBackend SPARQL adapter: mocked end-to-end contract

`relational/sparql_adapter.py` implements the executor's atom-query interface against the repository's `KGBackend` formatting, URI-normalization, and `execute_sparql_with_meta` contract. It renders direction-aware `SELECT DISTINCT` patterns, safely serializes typed constants, parses URI and literal bindings without collapsing datatype or language, and asks for one row beyond its retention cap. A returned lookahead row marks the response `TRUNCATED`; timeout, partial, failed, unknown, and malformed responses remain non-complete. Invalid relation syntax is rejected before the transport is invoked.

The offline executor fixture passes two path rows (`m.alice`, `m.bob`) through a mocked SPARQL JSON transport, joins a second relation atom on the typed `answer` variable, and emits only `m.alice`. The final binding retains both query IDs. A separate capped response observes `m.a`, reports `TRUNCATED`, and produces no emitted answer. Other fixtures cover Freebase and Wikidata prefixed nodes, reverse direction, escaped typed literals, language literals, duplicate response rows, constant-only atoms, transport timeouts, and malformed bindings. All transport calls are injected test functions; no SPARQL client is constructed.

The current `KGBackend.execute_sparql_with_meta` contract does not expose an exact total-row count or a stable graph snapshot token. The adapter's lookahead detects its own configured cap when an extra row is returned, but these tests cannot rule out an endpoint-side silent cap or prove snapshot consistency across multiple live atom requests. The following mock-CoR integration exercises the adapter contract end to end; it does not establish live backend completeness.

### Real CoR loop over mock SPARQL JSON

The offline harness now passes a `RelationalSparqlAdapter` into the repository's real `CoRAgent.answer` loop. Relation discovery, pruning, and reasoning remain deterministic test doubles. A fixed in-process transport parses the adapter's rendered triple pattern, evaluates it against nine hand-authored triples, and returns SPARQL JSON URI bindings. Socket calls are forbidden and the model stub raises if invoked.

With a snapshot token computed from the typed synthetic graph contents, the CoR loop gives all **3** reverse-path candidates to reasoning, reuses the typed path rows after `Stop`, runs the two shared-answer constraints, and returns only `m.alice`. The loop makes **3** mock adapter calls total: **1** path atom followed by **2** terminal atoms; the terminal trace reports zero path rereads, two constraint queries, a consistent snapshot, and preserved source lineage. No exact selectivity hints are available to this backend, so the planner records `hint_source: none`.

The control run removes the snapshot token while keeping the graph responses unchanged. CoR still sees the three path candidates, but the terminal seed check marks execution failed and returns `INCOMPLETE_EXECUTION` before any constraint query. Adapter calls are **1** for the prefix and **0** for the terminal pass; no answer or direct-generation fallback is produced. This is the expected behavior for the current KGBackend contract, which offers no snapshot token. The positive token is fixture metadata only and does not imply that a live backend can safely reuse path rows.

The same mock transport also runs the real CoR loop over mixed-direction two-hop and three-hop paths. The two-hop path follows reverse `rel.employer`, then forward `rel.manager`, and emits `m.manager1` after **5** adapter calls (`[1, 2, 2]` across CoR executions). The three-hop path adds forward `rel.located_in`, emits `m.city1`, and uses **8** calls (`[1, 2, 3, 2]`). Every prefix receives its complete candidate list, and every CoR execution trace validates. These numbers verify the adapter's multi-hop execution path; the eager-versus-seeded ablation remains the separate in-memory comparison described above.

The path row-cap control still stops before reasoning with zero output. The terminal cap fixture is now a controlled bound-versus-unbound comparison: with pushdown disabled, an unrelated matching entity makes the one-row terminal scan truncated and suppresses the answer; with typed `VALUES`, the complete path candidate filters out that entity, the scan returns one complete row, and CoR emits the same approved `m.alice` answer. The in-memory incomplete-terminal control remains fail closed. This behavior is measured in `SPARQL_VALUES_PUSHDOWN_SYNTHETIC.md`.

The generated review record includes the mock transport, no-token, mixed-direction multi-hop, and row-cap controls with their full per-execution traces. Its eager-versus-seeded query-count ablations still use the in-memory adapter, and all numbers remain counts of local synthetic atom operations. They are not Freebase results, remote request estimates, benchmark measurements, or CWQ answer improvements.

## Exact checks

- From `research/cwq50-relational-execution`: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **46/46 passed**.
- From `research/cwq50-relational-execution`: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_relational_executor tests.test_memory_adapter tests.test_cor_relational_integration -q` — **55/55 passed**, including typed seed lineage, one-/two-/three-hop comparisons, mock SPARQL CoR execution at three depths, path/constraint row-cap suppression, compiled-path mismatch, graph-snapshot rejection, and legacy adapter compatibility.
- From `research/cwq50-relational-execution`: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_relational_differential -q` — **3/3 passed**; `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_join_planner tests.test_trace_contract tests.test_request_budget -q` — **40/40 passed**; `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_relational_demo -q` — **14/14 passed**.
- From `research/cwq50-relational-execution`: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_sparql_adapter -q` — **14/14 passed**; the combined executor, memory-adapter, CoR integration, and SPARQL adapter suite — **69/69 passed**.
- `node --check web/cor-relational-integration.mjs` — **passed**; `node --test web/cor_relational_integration_smoke_test.mjs` — **8/8 passed**. `node --check web/relational-demo.mjs` and `node --test web/relational_demo_smoke_test.mjs` — **passed**, 6/6.
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m diagnostics.offline_cor_integration --output web/cor-relational-integration.v5.json` — **passed**. The generated `cor-relational-integration.v2` record passed `summarizeIntegration` validation and contains the complete mock-adapter traces, one-/two-/three-hop results (`m.alice`, `m.manager1`, `m.city1`), the no-snapshot control, and path/terminal truncation controls. The separate in-memory ablation reports **3 vs 4**, **5 vs 10**, and **8 vs 18** adapter calls with answer parity. The changed-snapshot run makes prefix/terminal calls `[1, 0]` and rejects the stale seed.
- `git diff --check` — **passed**.

The initial capped-response fixture placed a non-path URI before the path answer, so its truncated sample contained no observable answer. The fixture ordering was corrected while preserving the cap; the final test observes the path answer but emits none. All final verification commands listed above passed.

## Limits and missing evidence

This verifies control flow and typed joins on hand-authored and deterministically generated synthetic in-memory triples. Relation search, relation pruning, and model reasoning are deterministic fixture overrides. The query-count result is local adapter-operation evidence, not a remote-cost or runtime result. It does not establish live Freebase behavior, completeness of a remote graph adapter, model decisions, CWQ/Fresh50 accuracy, or benchmark improvement. These fixtures are not a sample of the frozen CWQ-50 cohort. No cohort rows, gold answers, Fresh50 results, or holdouts were used.

## Next authorized work

Measure sensitivity to candidate count and terminal-predicate decoy selectivity under a fixed request cap. Use the above-bound CoR comparison in `COR_RELATIONAL_CHUNK_STRESS.md` as the starting point; report where the additional chunk call is associated with fewer returned fixture rows while preserving answer IDs, multiplicity, provenance, and completeness. Keep all runs synthetic and do not treat the curve as remote cost or benchmark evidence.

## Shared request budget through the CoR answer loop

`diagnostics/offline_cor_budget.py` now wraps the injected mock SPARQL JSON transport with the existing run-level `RequestBudget` and passes it into the real `CoRAgent.answer` path. Its deterministic graph has three employer-path candidates. Nationality and profession are separate terminal predicates over the same typed answer variable. The terminal adapter uses one candidate per `VALUES` chunk; no external service client is constructed, and socket connections are forbidden during both fixture runs.

The unlimited reference dispatches three local queries and returns `m.alice`. With a cap of **2**, the path query and first nationality chunk dispatch, the next chunk is denied before transport, and the incomplete constraint plan returns `INCOMPLETE_EXECUTION` with no answer or direct-generation fallback. The trace records the denial and its query hash; both execution traces validate. With a cap of **6**, the path query, all three nationality chunks, and both profession chunks complete. The final `m.alice` URI set matches the unlimited reference; CoR saw the full `[m.alice, m.blair, m.cara]` candidate list before terminal filtering. Request reservations, completed local dispatches, denials, and trace accounting reconcile.

The end-to-end report is `web/cor-budget.v1.json`; the local page is `web/cor-budget.html`. Run `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m diagnostics.offline_cor_budget --output /private/tmp/cor-budget.json` to create a fresh record. The CLI refuses to overwrite an existing output.

These controls establish that request-budget denial is enforced inside the integrated reasoning path and that sufficient budget preserves this fixture's typed answer. They do not establish any CWQ-50 result, graph coverage, Freebase compatibility, latency or billing, or a live-request policy. `OfflineBudgetedQueryExecutor` remains explicitly limited to deterministic offline transports because the current query interface does not control live timeout, retry, or redirect behavior. The frozen cohort, historical Fresh50 diagnostics, gold data, and holdouts were not read or modified.

### Verification for the request-budget integration

From `research/cwq50-relational-execution`:

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_relational_executor tests.test_memory_adapter tests.test_cor_relational_integration tests.test_sparql_adapter tests.test_binding_pushdown tests.test_composite_binding_pushdown tests.test_chunked_values_pushdown tests.test_chunked_request_budget tests.test_cor_request_budget tests.test_relational_trace_adapter tests.test_trace_contract tests.test_request_budget tests.test_join_planner -q
```

Result: **137/137 passed**. `node --check web/cor-budget.mjs` and `node --check web/chunk-budget.mjs` passed; `node --test web/cor_budget_smoke_test.mjs web/chunk_budget_smoke_test.mjs web/values_pushdown_smoke_test.mjs web/cor_relational_integration_smoke_test.mjs web/relational_demo_smoke_test.mjs` passed **29/29**. Both JSON records parsed, and fresh create-only CLI output reproduced `web/cor-budget.v1.json` (175,981 bytes) and `web/chunk-budget.v1.json` (124,777 bytes) byte-for-byte. `git diff --check` passed. No test failure remained.
