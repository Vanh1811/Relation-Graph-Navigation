# CWQ-50 Relational Execution Research

## Scope and evidence boundary

This phase keeps the frozen CWQ-only development cohort unchanged. Cohort rows, gold answers, holdout data, credentials, and historical Fresh50 result files are not part of this offline prototype bundle. Fresh50 remains separate retrospective diagnostic material.

The implementation here is an offline relational-planning and execution prototype. Its synthetic fixtures establish typed binding and execution behavior only; they do not establish CWQ/Fresh50 accuracy, production graph behavior, or a benchmark gain. No live OpenAI, Freebase, or SPARQL requests are made.

## Prototype layout

- `relational/plan.py` defines the strict `relational-plan.v1` typed plan schema.
- `relational/executor.py` evaluates atoms, natural joins, and OR unions while preserving complete typed rows and source lineage. It accepts runtime `BindingRow` seeds and can pass complete shared bindings to bound-aware adapters. Query row IDs are based on the query, full typed binding, and duplicate occurrence, so filtering unrelated rows does not shift surviving provenance IDs. Incomplete inputs never feed pushed values or emit answers.
- `relational/memory_adapter.py` evaluates fixed synthetic triples with explicit completeness and row-cap evidence.
- `relational/sparql_adapter.py` renders typed atom queries and parses SPARQL JSON bindings through the repository's `KGBackend` methods. It supports a bounded typed `VALUES` table (256 unique rows by default), requests one row beyond the result cap, preserves URI, datatype, and language identity, and maps timeout, malformed, partial, and capped responses to non-complete states. Empty binding inputs short-circuit; oversized tables fall back to the standard unbound atom query, with its usual completeness checks. Explicit batching is disabled by default; a caller may enable up to 16 bounded chunks per atom, with each child's dispatch and completeness evidence recorded in the parent trace. A typed pre-dispatch denial is distinguished from a transport failure and suppresses the result.
- `relational/planner.py` orders conjunctions from supplied row counts, distinct counts, and bounded typed frequencies. Its estimates are only as useful as the supplied summaries; multi-variable joint-frequency estimates are not supported.
- `relational/trace_adapter.py` projects execution events into the phase's `cwq50.trace.v1` contract.
- `diagnostics/relational_demo.py` creates deterministic synthetic scenarios and the local demonstration data.
- `integrations/cor_relational.py` compiles the path and terminal constraints separately for any typed `QueryAdapter`. The terminal plan starts from typed path rows and retains their source query/row lineage through its natural join; seed reuse requires an explicit stable snapshot token. An opt-in iterative mode re-estimates remaining atoms from actual typed intermediate rows, conditioning each candidate on every shared variable. The optional `statistics_for_bound_candidates` adapter hook supports per-candidate binding-variable signatures in one batch; older batch and per-atom hooks remain fallbacks. Adaptive traces record the variables passed for each estimate and validate row-count/digest continuity.
- `diagnostics/offline_cor_integration.py` runs the repository's real `CoRAgent.answer` control flow with deterministic service stubs, both the in-memory adapter and an injected mock KGBackend-shaped SPARQL JSON transport.
- `diagnostics/offline_budgeted_sparql.py` applies the existing `RequestBudget` to every injected local fixture call and records completed and pre-dispatch-denied attempts. It is explicitly for deterministic offline transports: the relational `QueryExecutor` interface cannot enforce live retry, redirect, or timeout policy.
- `chain_of_relations/methods/cor/agent.py` accepts an optional relational executor adapter. With `answer(..., relational_constraints=...)`, prefix searches execute the current CoR path and retain an opaque typed path seed. After CoR selects terminal `Stop` or `Constraint`, the adapter joins the constraint-only plan against those same path rows. A deterministic graph snapshot hash plus the compiled path hash and relation directions validate the seed; a mismatch fails closed before terminal atom queries. Per-call traces are retained in order, including the path row references and source query IDs at the seed merge. Incomplete path queries stop before reasoning; incomplete terminal constraints suppress answers and direct generation. Without an adapter, the existing answer path remains active.
- `tests/` contains focused executor, planner, adapter, differential-oracle, single-, composite-, and chunked-binding pushdown, and trace-contract checks.
- `reports/RELATIONAL_*.md` documents controlled synthetic comparisons and their claim limits.
- `reports/COR_RELATIONAL_SYNTHETIC_INTEGRATION.md` documents the end-to-end result and limitations.
- `tests/test_sparql_adapter.py` exercises atom rendering and typed result parsing through mocked Freebase/Wikidata backends, including a complete executor-level path-and-constraint run. `tests/test_cor_relational_integration.py` also takes the real CoR DFS answer path through the mock SPARQL transport.
- `DECISION_LOG.md` records the integration decision and its evidence gate.

## Reproduce the synthetic demonstration

From the repository root, generate the static page's data:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m diagnostics.relational_demo
```

Then serve the phase directory and open `/web/relational-demo.html`:

```sh
python3 -m http.server 8765 --directory research/cwq50-relational-execution
```

The generated `web/relational-demo.json` is reproducible synthetic review data and is not needed by the Python test suite.

Build the separate end-to-end CoR integration page data from the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. \
  python3 -m diagnostics.offline_cor_integration \
  --output research/cwq50-relational-execution/web/cor-relational-integration.v6.json
```

Open `/web/cor-relational-integration.html`. The page shows three complete CoR path candidates, the one candidate satisfying both answer constraints, the planner's selected constraint order, per-execution traces, a reasoner-selection gate, a complete empty-result case, incomplete-execution controls, and a changed-graph snapshot control. It compares adapter query counts on fixed graphs at one, two, and three hops: **3 vs 4**, **5 vs 10**, and **8 vs 18** seeded terminal-only versus eager calls. Both schedules return the same answer IDs (`m.alice`, `m.manager1`, and `m.city1`); the three-hop fixture avoids **10/18 (55.6%)** of adapter atom queries. It also records the real CoR answer loop running over a typed SPARQL adapter with a fixed mock JSON transport: the one-hop case emits `m.alice` in 3 calls, the mixed-direction two-hop case emits `m.manager1` in 5, and the three-hop case emits `m.city1` in 8. A control without a snapshot token retains path candidates for reasoning, then returns `INCOMPLETE_EXECUTION` before any terminal atom query. A path row cap still suppresses reasoning. A terminal unbound reference is truncated by unrelated rows; typed `VALUES` filters those rows and returns the same complete approved answer. A separate unbound in-memory control verifies that incomplete terminal execution suppresses output. These runs use a content hash of their fixed synthetic graph; the current KGBackend does not supply one. Counts are synthetic fixture rows and adapter calls, not remote latency or cost estimates. The versioned JSON file is reproducible and generated locally.

### Binding-aware SPARQL ablation

Generate the controlled one-, two-, and three-hop comparison from the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. \
  python3 -m diagnostics.offline_values_pushdown \
  --output research/cwq50-relational-execution/web/values-pushdown.v1.json
```

Open `/web/values-pushdown.html`. The unbound and pushdown schedules preserve the same answer IDs, path candidates, completeness, and answer query provenance, with the same number of mock SPARQL calls. On the fixed graph, returned JSON rows fall from **105 to 5** at one hop, **121 to 21** at two hops, and **185 to 85** at three hops. The reductions are exactly the 100 unrelated positive filter rows excluded by binding-aware `VALUES`; they measure fixture result transfer only. The page includes the rendered queries and a complete validated three-hop pushdown trace. It does not measure endpoint-side graph scans, remote latency, or CWQ accuracy.

Open `/web/chunk-budget.html` to inspect a run-level request cap across one path query and three physical terminal chunks. A cap of two reserves and dispatches two local fixture calls, denies the next chunk before transport, and emits no answers; a cap of four completes all three chunks and preserves all five answer IDs. The page includes the full validated trace and per-attempt query hashes. This verifies the budget gate and fail-closed control flow only. The offline wrapper cannot make a live transport safe because `QueryExecutor` does not expose timeout, retry, or redirect controls.

Open `/web/cor-budget.html` to see the same shared request gate inside the repository's actual `CoRAgent.answer` loop. CoR receives all three path candidates before terminal constraints run. A cap of two stops during the first predicate's three one-row `VALUES` chunks and returns no answer; a cap of six completes the path and both predicates and preserves the unlimited fixture's `m.alice` result. Both traces reconcile reservations with physical local transport calls, and the denied query hash matches the executor's child evidence. This is synthetic control-flow evidence, not a CWQ accuracy or live endpoint result.

Open `/web/cor-chunk-stress.html` for the above-bound end-to-end comparison. With 257 path candidates and the same five-call cap, chunked `VALUES` returns **328** local terminal rows versus **1,352** for the unbound fallback (**75.74% fewer**) while using **4 vs 3** mock transport calls. Both complete runs preserve the same **128** answer IDs and path lineage. At cap three, a later terminal request is denied before dispatch and CoR emits no answer. The page fetches compact summary data first and loads the complete trace record only on request; these counts are not endpoint scan, latency, cost, or accuracy results.

Open `/web/cor-chunk-sensitivity.html` for the **15-point candidate/decoy sweep** through the same CoR loop. It varies 128–512 path candidates around the 256-row VALUES boundary and 0, 128, or 512 decoy rows per terminal predicate, with a fixed five-call cap. All 15 pairs expose every path candidate to reasoning and preserve answer IDs, answer-row multiplicity, path-lineage shape, and validated path/constraint traces. With zero decoys, chunking removes no local rows and above-bound sets add one or two calls. With 512 decoys per predicate, local returned rows fall by **60.99–86.20%**, depending on candidate count. These synthetic results locate a fixture tradeoff; they do not establish endpoint cost or benchmark gains.

Open `/web/cor-planner-order.html` to see the existing join planner change the actual CoR terminal-constraint order when the adapter supplies exact synthetic statistics. Across 128–512 path candidates, the planner returns **36–143 fewer local terminal rows** than source-order chunking while preserving answer IDs, multiplicity, lineage, and completeness. At 384 and 512 candidates it also removes one physical mock call (5→4). Under a four-call cap at 512 candidates, source order is denied before its last chunk and emits no answer; statistics order completes and returns the same 256 answers as the five-call reference. The full 512-candidate path and terminal trace loads on demand. The statistics come from the complete synthetic fixture; the current live SPARQL adapter does not supply these estimates, so this is evidence of conditional planner behavior, not a live endpoint gain.

Open `/web/cor-iterative-feedback.html` to compare static, predicate-mismatched, one-shot path-conditioned, and iterative-feedback planning on the same 512 candidates and three constraints. All complete orders use five calls and preserve the same answer ID, multiplicity, and lineage shape. Replanning after the first observed join returns **52** local terminal rows versus **96** for the one-shot path-conditioned order (**45.83% fewer**) without extra dispatches. A four-call control is denied before the final request and returns no answer. Full validated path and constraint traces load on demand. The [overlap sweep](reports/COR_FEEDBACK_OVERLAP_SWEEP.md) measures estimator passes and shows that gains depend on correlation; iterative feedback remains opt-in.

Open `/web/cor-feedback-sweep.html` for gain, neutral, tie, and deliberately biased feedback cases. With 512 candidates and a five-call cap, exact iterative feedback saves **44** local terminal rows in the gain pattern and saves none in the neutral/tie patterns. The batched estimator adds one 2,048-triple local graph pass to each iterative run; a single remaining constraint skips a needless estimate. The page verifies the SHA-256 of the complete compressed trace archive. These figures are synthetic local work, not endpoint cost or benchmark accuracy.

Open `/web/cor-four-constraint-feedback.html` to see two adaptive decisions over four terminal constraints, including gain/neutral/tie overlaps, a deliberately wrong second estimate, and a five-call fail-closed control. In the gain fixture, iterative feedback reduces terminal rows **112→72** versus path-conditioned ordering, with the same six transport calls and answer/provenance digests. It adds two local statistics passes; neutral and tie profiles save no rows. The page verifies all eleven path/terminal trace pairs against the summary's SHA-256. This is synthetic architecture evidence, not CWQ accuracy or endpoint-cost evidence. See `reports/COR_FOUR_CONSTRAINT_FEEDBACK.md` for results, limits, and test evidence.

The [seeded overlap robustness report](reports/COR_FEEDBACK_OVERLAP_ROBUSTNESS.md) runs the actual offline CoR path on **60** fixed-margin four-filter fixtures. Exact iterative feedback saved rows in **18**, tied in **42**, and regressed in none; the gain frequency varies sharply by constructed overlap regime. Each run uses six calls and preserves answer/provenance digests, while iterative estimation adds two local graph passes. The report links reproducible summary data and representative complete traces; it does not claim a CWQ gain or model real-graph overlap probabilities.

The [feedback batch-budget report](reports/COR_FEEDBACK_BATCH_BUDGET.md) compares zero, one, and two post-join estimator batches on those same 60 fixtures. The second batch changes row work in **4/60** cases and saves one row in each, while adding one extra local estimator pass. The prior unlimited opt-in remains available; the report and `/web/cor-feedback-batch-budget.html` provide the capped trace evidence and reproduction command.

The [shared auxiliary-binding report](reports/COR_AUXILIARY_BINDING_FEEDBACK.md) checks whether a feedback estimate uses an auxiliary variable already present in the intermediate rows. In its constructed three-constraint fixture, conditioning on both `answer` and `organization` lowers the next join from **10 to 5 rows** while preserving all five final bindings, answer multiplicity, four-query lineage, estimator visits, and adapter calls. Open `/web/cor-auxiliary-binding-feedback.html` for the digest-checked full traces; this is synthetic architecture evidence, not a CWQ score or endpoint-cost result.

The [mock SPARQL robustness report](reports/COR_MOCK_SPARQL_ROBUSTNESS.md) runs the real CoR answer loop through `RelationalSparqlAdapter` on 12 fixed-seed graphs and exercises per-candidate and one-request batched typed COUNT paths. Across 60 runs, all policies preserve typed answers, five-source provenance, and request traces. Batched exact counts return the same seven candidate estimates in two COUNT requests instead of seven; total requests fall from 12 to 7 and query bytes fall by about 2%. Exact feedback still reduces mock data rows by only 3%, while local mock triple visits remain 2,076 per run and local median runtime remains above baseline. Wrong estimates increase rows. Feedback stays opt-in. Open `/web/cor-robustness-sweep.html` for the request and execution summary. These are synthetic executor results, not a CWQ accuracy claim or a remote-cost estimate.

The [terminal conjunction pushdown report](reports/COR_TERMINAL_CONJUNCTION_PUSHDOWN.md) tests the actual CoR answer loop through `RelationalSparqlAdapter` with a local SPARQL JSON evaluator. Across 12 fixtures and 48 budgeted runs, the fused four-atom terminal query preserves typed answers and four reconstructed logical atom identities, cuts complete-run calls from 5 to 2, and completes at a two-request cap where per-atom dispatch fails closed. Final bindings retain five observed query rows under per-atom execution and two under fusion (path row plus fused solution row); per-triple identities are explicitly marked reconstructed because the endpoint returns no physical triple-row IDs. Mean mock rows fall 38.2% and query bytes 53.4%, while mock triple visits are unchanged. This is synthetic architectural and request-budget evidence, not an accuracy gain or remote-cost result. Open `/web/cor-terminal-conjunction-pushdown.html` to inspect the measurements and verify representative complete traces.

The [frozen CWQ-50 comparison harness](reports/FROZEN_CWQ50_HARNESS.md) validates gold-free inputs and typed plans, then compares paired saved control/treatment runs only when each run includes a contract-valid trace and hash-matched physical request ledger. The exact-answer-ID scorer defines normalization, set exact match/F1, empty-answer behavior, and explicit-ranking Hits@1; compatibility with the historical name/substring scorer is not claimed. The mock-only [paired runner](evaluation/cwq50_runner.py) uses identical pinned plans for both arms and emits artifacts accepted by the harness. Its synthetic output is not a CWQ result. The [relation-grounding interface](evaluation/relation_grounding.py) stores and replays hash-checked directional candidate evidence; tests use mock evidence only. Typed numeric/date comparisons increase structural coverage from 14 to 31 of 50 questions, while 0 real plans are grounded. This is not an accuracy claim. Actual plans, eligible CoR/TGAR baselines, endpoint identity/cost, and enforceable live budgets remain missing. See the [CWQ-50 evaluation-readiness view](web/cwq50-evaluation-readiness.html), [readiness report](reports/CWQ50_EVALUATION_READINESS.md), [question-level coverage audit](reports/CWQ50_REAL_PLANNING_COVERAGE.md), and [pilot readiness report](reports/CWQ50_GROUNDING_PILOT_READINESS.md).

The [frozen CWQ-50 comparison protocol](reports/FROZEN_CWQ50_COMPARISON_PROTOCOL.md) records the existing 50-ID manifest fingerprint, paired conditions, score and cost gates, and the missing inputs that prevent a defensible run. The NSCC approval draft and config template remain blocked on actual plans, endpoint identity, spend evidence, and live enforcement. No live model or graph request is authorized.

Reproduce the 48-run mock-SPARQL sweep from `research/cwq50-relational-execution` with a fresh output path:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_robustness_sweep \
  --output /private/tmp/cor-mock-sparql-robustness.json
```

Reproduce the shared-variable summary and traces from `research/cwq50-relational-execution` with fresh output paths:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_auxiliary_binding_feedback \
  --output /private/tmp/cor-auxiliary-repro/summary.json \
  --trace-output /private/tmp/cor-auxiliary-repro/traces.json
cmp /private/tmp/cor-auxiliary-repro/summary.json \
  web/cor-auxiliary-binding-feedback.v1.json
gzip -dc web/cor-auxiliary-binding-feedback-traces.v1.json.gz \
  > /private/tmp/cor-auxiliary-repro/committed-traces.json
cmp /private/tmp/cor-auxiliary-repro/traces.json \
  /private/tmp/cor-auxiliary-repro/committed-traces.json
```

Reproduce the seeded robustness summary and representative full traces from `research/cwq50-relational-execution` using fresh output paths:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_feedback_overlap_robustness \
  --output /private/tmp/cor-overlap-repro/summary.json \
  --trace-output /private/tmp/cor-overlap-repro/traces.json
cmp /private/tmp/cor-overlap-repro/summary.json web/cor-feedback-overlap-robustness.v1.json
gzip -dc web/cor-feedback-overlap-robustness-traces.v1.json.gz \
  > /private/tmp/cor-overlap-repro/committed-traces.json
cmp /private/tmp/cor-overlap-repro/traces.json \
  /private/tmp/cor-overlap-repro/committed-traces.json
```

The generator refuses to overwrite existing output files.

Reproduce the four-constraint summary and full traces from `research/cwq50-relational-execution` using fresh output paths:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_four_constraint_feedback \
  --output /private/tmp/cor-four-repro/summary.json \
  --trace-output /private/tmp/cor-four-repro/traces.json
cmp /private/tmp/cor-four-repro/summary.json web/cor-four-constraint-feedback.v1.json
gzip -dc web/cor-four-constraint-feedback-traces.v1.json.gz \
  > /private/tmp/cor-four-repro/committed-traces.json
cmp /private/tmp/cor-four-repro/traces.json \
  /private/tmp/cor-four-repro/committed-traces.json
```

The generator refuses to overwrite existing output files. The review page is static and can be served with the repository's existing local HTTP-server workflow.

Reproduce the overlap sweep and full traces from `research/cwq50-relational-execution` using fresh output paths:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_feedback_sweep \
  --output /private/tmp/cor-feedback-repro/summary.json \
  --trace-output /private/tmp/cor-feedback-repro/traces.json
cmp /private/tmp/cor-feedback-repro/summary.json web/cor-feedback-sweep.v1.json
gzip -dc web/cor-feedback-sweep-traces.v1.json.gz \
  > /private/tmp/cor-feedback-repro/committed-traces.json
cmp /private/tmp/cor-feedback-repro/traces.json \
  /private/tmp/cor-feedback-repro/committed-traces.json
```

The generator refuses to overwrite existing outputs. See `reports/COR_FEEDBACK_OVERLAP_SWEEP.md` for the method, evidence limits, and next decision.

Reproduce the iterative-feedback summary and full traces with new output paths:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_iterative_feedback \
  --output /private/tmp/cor-iterative-repro/cor-iterative-feedback.v1.json \
  --trace-output /private/tmp/cor-iterative-repro/cor-iterative-feedback-traces.v1.json
```

The generator refuses to overwrite existing output files. See `reports/COR_ITERATIVE_RELATIONAL_FEEDBACK.md` for exact results, limits, and current next work.

Reproduce both planner records from `research/cwq50-relational-execution` with new output paths:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_planner_ablation \
  --output /private/tmp/cor-planner-order.v1.json \
  --trace-output /private/tmp/cor-planner-order-traces.v1.json
```

Reproduce the sweep from `research/cwq50-relational-execution` with a new output path (the generator refuses to overwrite):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_sensitivity \
  --output /private/tmp/cor-chunk-sensitivity.v1.json
```

## Offline checks

Run the focused suite from the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_relational_*.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_join_planner.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_memory_adapter.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_sparql_adapter.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_binding_pushdown.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_composite_binding_pushdown.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_chunked_values_pushdown.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_chunked_request_budget.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_request_budget.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_chunk_stress.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_chunk_sensitivity.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_planner_ablation.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_trace_contract.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_request_budget.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_relational_integration.py' -q
node --check research/cwq50-relational-execution/web/relational-demo.mjs
node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs
node --check research/cwq50-relational-execution/web/cor-relational-integration.mjs
node --test research/cwq50-relational-execution/web/cor_relational_integration_smoke_test.mjs
node --check research/cwq50-relational-execution/web/values-pushdown.mjs
node --test research/cwq50-relational-execution/web/values_pushdown_smoke_test.mjs
node --check research/cwq50-relational-execution/web/chunk-budget.mjs
node --test research/cwq50-relational-execution/web/chunk_budget_smoke_test.mjs
node --check research/cwq50-relational-execution/web/cor-budget.mjs
node --test research/cwq50-relational-execution/web/cor_budget_smoke_test.mjs
node --check research/cwq50-relational-execution/web/cor-chunk-stress.mjs
node --test research/cwq50-relational-execution/web/cor_chunk_stress_smoke_test.mjs
node --check research/cwq50-relational-execution/web/cor-chunk-sensitivity.mjs
node --test research/cwq50-relational-execution/web/cor_chunk_sensitivity_smoke_test.mjs
node --check research/cwq50-relational-execution/web/cor-planner-order.mjs
node --test research/cwq50-relational-execution/web/cor_planner_order_smoke_test.mjs
```

The integration harness imports the repository's actual `CoRAgent` class and runs its DFS answer loop. It replaces relation discovery, relation pruning, and model reasoning with deterministic fixture services; the configured `entity_search` adapter compiles the path and terminal constraints through the relational package. The CoR prefix stores typed path rows, and the terminal constraint-only plan joins against that seed. If the optional OpenAI or SPARQL client package is absent, import-only stubs fail if constructed. Tests also forbid socket connections. This verifies offline control flow and adapter contracts, not live backend integration.

On the complete synthetic graph, the CoR path returns **3** candidates to reasoning and the typed conjunction emits **1** after CoR selects `Stop` and the executor checks nationality and profession on the shared answer variable. Exact fixture statistics select estimated terminal intermediate rows `2 → 1`; the CoR answer IDs match the executor IDs. The terminal trace contains the constraint queries and seed merge; the path query and source rows remain in the preceding execution history. A mixed-direction two-hop test confirms that answer constraints do not filter the intermediate candidates used for the `Forward` decision. With a two-row cap, an incomplete path stops before reasoning; a second control keeps the path complete but truncates the terminal constraint scan, then suppresses the final answer and direct-generation fallback. A graph-change control mutates the graph after reasoning; the snapshot hash rejects the seed before terminal queries and the agent fails closed. Default CoR behavior without an adapter remains on the existing path.

The synthetic query-count comparison records seeded versus eager atom calls of **3 vs 4** at one hop, **5 vs 10** at two hops, and **8 vs 18** at three hops. Answers match at every depth. The three-hop fixture avoids **10/18 (55.6%)** of atom calls, and the prior one-hop reread regression is removed. These measurements use fixed triples only; they do not estimate network round trips, latency, remote API billing, or benchmark performance.

The `RelationalSparqlAdapter` tests use a mock `execute_sparql_with_meta` transport. A two-atom executor plan receives two path candidates (`m.alice`, `m.bob`), applies a typed relation constraint, and emits only `m.alice` with both query IDs in its source lineage. A one-row lookahead detects truncation; the executor retains the observed candidate for diagnostics but emits no answer. The CoR integration fixture additionally routes the real DFS answer flow through that typed adapter: the fixed mock JSON transport serves three path candidates, and the two terminal atoms preserve only `m.alice`. A second run omits the snapshot token and confirms that the agent fails closed before issuing terminal queries. These controls validate the adapter/CoR contract, not live backend behavior. The current `KGBackend` protocol does not provide a graph snapshot token or an exact total-row count, so no live snapshot-reuse or endpoint-completeness claim is established.

The answer-selection control returns only executor-approved IDs even when the reasoning stub also selects a candidate that fails the constraints and an unknown name. A complete empty constraint result returns `NO_RELATIONAL_ANSWER` without direct generation.

A duplicate-display-name control verifies that one selected name can still preserve both distinct executor-approved URI IDs. The preserved baseline coverage report records no saved CoR/TGAR predictions or traces for the frozen CWQ-50. The local replay bundle is Fresh50-only and remains separate; the combined CWQ dataset was not opened for this audit.

The separate historical `test_i41_runtime.py` depends on a pinned snapshot absent from this checkout and is not part of these focused checks. The synthetic integration establishes control-flow and typed-constraint behavior only; it is not a CWQ/Fresh50 accuracy or cost result.
