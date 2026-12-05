# Research Progress

## 2026-12-05 — Fake-backend relational executor prototype

- **Objective and hypothesis:** Build the next authorized offline milestone: a typed relational executor that can preserve full binding rows, execute deterministic AND/OR merges, and refuse to emit answers when any contributing operation is incomplete.
- **Actual change:** Added `relational/bindings.py`, `relational/plan.py`, `relational/executor.py`, and package exports, with 17 focused fixtures in `tests/test_relational_executor.py`. Documented the prototype and its boundaries in the phase README. The executor accepts an injected query adapter only; it does not construct SPARQL or make network/model calls.
- **Contract covered:** Typed URI/literal values; canonical plan hashes with direction; exact atom-variable row schemas; complete/truncated/partial/timeout/failed/missing/unknown states; cap-aware completeness checks; deterministic query/row/branch/merge IDs; natural joins using full typed value identity; OR union with duplicate lineage; observed versus emitted answers; and zero terminal emissions when the root is incomplete.
- **Tests and integrity:** Complete phase suite passed **41/41** with `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:. python3 -m unittest discover -s tests -q`. The suite includes 24 prior phase fixtures and 17 executor fixtures. Existing simulated provider-failure fixtures print expected error logs but the suite exits successfully. `git diff --check` reported no whitespace errors in tracked changes at review time.
- **Measured outcome:** No score, prediction, graph result, or Fresh50/CWQ-50 cohort artifact changed. No live model, endpoint, or Freebase access occurred. This establishes only that the synthetic executor contract works against fake responses; it does not show accuracy improvement.
- **Limits and uncertainty:** The executor is not wired into CoR/TGAR and does not yet emit the full `cwq50.trace.v1` envelope or establish production query completeness. Its adapter must be backed by explicit source-side completeness evidence before real graph integration. CWQ-50 remains exposed development data. The research branch still has unrelated ancestry from target `main`; it is not PR-ready.
- **Decision and next action:** **GO** for isolated executor contract fixtures; **HOLD** method integration and all live evaluation. The following integration milestone should adapt one method behind the fake adapter, prove row-level binding and merge parity, and emit the full trace contract before any separately authorized live run. This prototype is pushed only to the authorized research branch; no `main` ref or cohort data was changed.

## 2026-12-05 — Local state handoff and sync preparation

- **Objective and hypothesis:** Establish an evidence-backed state for the new CWQ-50 relational-execution phase. The main engineering hypothesis is that a typed, binding-preserving executor is the next useful offline milestone because current results and legacy traces do not preserve complete shared-variable rows through branch merges.
- **Actual change:** Added `reports/LOCAL_STATE_HANDOFF_FOR_CHATGPT.md`, a local audit of branch/worktree state, cohort provenance, saved-result coverage, implementation, historic Fresh50 replay, and offline test status. After the first push, updated the report to record the verified remote ref and unrelated-ancestry limitation. No method code, frozen cohort, scorer, or experiment result was changed.
- **Evidence:** On the frozen CWQ train development cohort, exact-ID reuse is 0/50 CoR and 0/50 TGAR predictions and traces; no CWQ-50 score exists. The separate historic mixed Fresh50 (25 CWQ + 25 GrailQA) has saved Hits@1 CoR 25/50, TGAR v1.1.3 29/50, CFP 27/50. Its offline 12-case selector replay gives S0 5/12 and S1 5/12; S1 rescues 0/7 target failures and regresses 0/5 controls; S2 is not testable from the archive.
- **Tests and integrity:** Pinned I41 phase fixtures: 24/24 passed. Fresh50 offline Python suite: 12/12 passed. CWQ review contract Node suite: 6/6 passed. The separate Fresh50 UI renderer test was skipped because it reads gold-bearing archived cases; browser rendering was not tested. Nineteen non-gold hashes matched; two gold-bearing artifacts were skipped.
- **Measured outcome:** No new model or graph execution and no accuracy change. The replay is archived/offline evidence, not a new cohort evaluation. Missing CWQ-50 predictions remain missing, not incorrect.
- **Uncertainty and blockers:** The authorized branch was absent remotely and target `main` is a separate history with no common ancestor. Commit `ca22646f3704e03a1a990c23d606e3efd1796eca` has now been pushed to the new research branch and verified remotely; the branch is not PR-ready until ancestry is reconciled. No `main` ref was changed. The active CWQ-50 is development data; later exposure history is not fully audited. The browser and any external model/graph availability remain unverified.
- **Decision and next action:** **PUSHED** the narrow handoff checkpoint to the authorized branch. **HOLD** integration/PR work until branch ancestry is reconciled. **GO** for an isolated fake-backend typed relational executor with deterministic joins, typed bindings, completeness states, and provenance fixtures. **HOLD** live model/Freebase evaluation pending a gold-isolated runner, frozen scorer/config, explicit numerical budgets, and separate approval.
- **Commit:** Handoff checkpoint `ca22646f3704e03a1a990c23d606e3efd1796eca` (`research: add local CWQ-50 state handoff`) is pushed and verified. This follow-up records that verification in the handoff; its hash is included in the final sync update, without a self-reference in this commit.

## 2026-12-05 — Trace projection and synthetic graph execution

- **Commit:** Uncommitted; current base is `62a79e0` on `research/cwq50-relational-execution-2026-12-02`. No files were staged or pushed. Existing untracked research artifacts remain present.
- **Hypothesis:** Projecting typed executor events into the trace envelope, then exercising the query adapter against a deterministic in-memory triple set, can establish inspectable binding, completeness, and provenance behavior without benchmark data or live services.
- **Files changed:** `README.md`; `relational/__init__.py`, `relational/memory_adapter.py`, `relational/trace_adapter.py`; `diagnostics/relational_demo.py`; `tests/test_memory_adapter.py`, `tests/test_relational_demo.py`, `tests/test_relational_trace_adapter.py`; `web/index.html`, `web/relational-demo.html`, `web/relational-demo.css`, `web/relational-demo.mjs`, `web/relational-demo.json`, `web/relational_demo_smoke_test.mjs`; this progress log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_memory_adapter.py' -v` — **5/5 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_relational_*.py' -v` — **23/23 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - `node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs` — **3/3 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m diagnostics.relational_demo` — generated the deterministic page data successfully.
  - From the phase directory, `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:. python3 -m unittest discover -s tests -q` — **failed with one import error**: `test_i41_runtime.py` cannot import `chain_of_relations` because the pinned source snapshot is absent; the runner reported 46 tests and one error.
- **Supported fixes and regressions:** Trace projection retains query/row IDs, full merge rows and eliminations, terminal evidence, and typed completeness states; trace validation and JSONL round-trip pass. The in-memory adapter matches forward/reverse relations and typed constants, unifies repeated variables, deduplicates triples, sorts deterministically, and reports exact totals when capped. Incomplete runs preserve observations but emit no IDs. The controlled fixture shows that a lexical-only comparison would match integer `7` to string `7`, while typed identity rejects that join. No regression appeared in the available synthetic, trace, request-budget, or site checks.
- **Missing evidence:** No CoR/TGAR method is wired to this planner/executor. The in-memory graph is synthetic; its exact row counts do not establish completeness or behavior for Freebase. The comparison does not measure answer quality. No CWQ-50 or Fresh50 results changed, and no live model or graph requests were made.
- **Next authorized work:** Continue offline with a deterministic binding-aware join-order planner and synthetic intermediate-row-count ablation; keep the frozen cohort and archived Fresh50 separate. Revisit I41 method parity only when the pinned source package is available in this checkout.
- **Blockers:** `snapshots/iter41_checkpoint_a/source` is missing from the standalone checkout, preventing the I41 runtime test module and complete phase discovery from importing. This does not block the synthetic planner and graph-fixture work. Live model or graph evaluation remains unauthorized.

## 2026-12-05 — Connectivity-aware planning and join-order ablation

- **Commit:** Uncommitted; current base remains `62a79e0` on `research/cwq50-relational-execution-2026-12-02`. No staging, commit, or push was performed; the pre-existing untracked research files remain preserved.
- **Hypothesis:** A deterministic conjunction planner that considers shared-variable connectivity before synthetic row-count hints can reduce intermediate binding rows while preserving complete typed results, and the plan decision can be retained beside executor traces.
- **Files changed:** `relational/planner.py`, `relational/memory_adapter.py`, `relational/__init__.py`; `diagnostics/relational_demo.py`; `tests/test_join_planner.py`, `tests/test_memory_adapter.py`, `tests/test_relational_demo.py`; `web/relational-demo.html`, `web/relational-demo.mjs`, `web/relational-demo.json`, `web/relational_demo_smoke_test.mjs`; `README.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_memory_adapter.py' -q` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_relational_*.py' -q` — **25/25 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_join_planner.py' -q` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - `node --check research/cwq50-relational-execution/web/relational-demo.mjs` — passed.
  - `node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m diagnostics.relational_demo` — regenerated the review data successfully.
  - `git diff --check` — clean.
  - From the phase directory, `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:. python3 -m unittest discover -s tests -q` — **failed with one import error** because `chain_of_relations` is absent; the runner reported 53 tests and one error.
- **Supported fixes and regressions:** The planner validates non-negative integer hints, prefers atoms connected by shared variables, uses stable tie/missing-estimate behavior, and rejects non-conjunctive plans. A synthetic disconnected-atom test verifies connectivity takes precedence over a tiny unrelated estimate. On the fixed three-relation graph, the estimate-guided order changes `alpha, beta, gamma` to `gamma, alpha, beta`, reduces peak merge output rows from **8 to 1**, preserves the complete typed binding rows and emitted ID, and still makes **3** in-memory queries. Exact synthetic relation counts and the planner's selected order/shared-variable steps are recorded in each plan-decision trace. The demo now also covers OR deduplication with two-arm lineage. An initial missing `Variable` import and a stale website scenario-count assertion were caught and corrected; final targeted checks pass.
- **Missing evidence:** These row counts are exact only for the small in-memory fixtures. The planner has no production selectivity/distinct-value model, and the ablation does not show lower remote query cost, wall time, or answer-accuracy change. No CoR/TGAR method integration or live graph behavior is established.
- **Next authorized work:** Continue offline by testing multiple synthetic graph shapes and estimate perturbations, then decide whether the current connectivity/cardinality heuristic is robust enough to extend. Keep cohort data out of planning and preserve Fresh50 as separate historical material.
- **Blockers:** The pinned I41 source package is still absent, so direct CoR/TGAR method parity cannot be tested from this checkout. The full suite's one import error is reproducible with the command above. Live model/graph work still requires separate approval.

## 2026-12-05 — Planner hint-sensitivity check

- **Commit:** Uncommitted; base remains `62a79e0` on `research/cwq50-relational-execution-2026-12-02`. No staging, commit, or push; existing untracked research files remain intact.
- **Hypothesis:** The observed intermediate-row reduction depends on the quality of relation-cardinality hints; deliberately perturbing a hint should expose this dependency without changing the underlying graph or typed answers.
- **Files changed:** `relational/memory_adapter.py`; `diagnostics/relational_demo.py`; `tests/test_join_planner.py`, `tests/test_relational_demo.py`, `tests/test_memory_adapter.py`; `web/relational-demo.html`, `web/relational-demo.mjs`, `web/relational-demo.json`, `web/relational_demo_smoke_test.mjs`; `README.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_memory_adapter.py' -q` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_relational_*.py' -q` — **25/25 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_join_planner.py' -q` — **5/5 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - `node --check research/cwq50-relational-execution/web/relational-demo.mjs` — passed.
  - `node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution python3 -m diagnostics.relational_demo` — regenerated the seven-scenario demonstration successfully.
  - `git diff --check` — clean.
  - From the phase directory, `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:. python3 -m unittest discover -s tests -q` — **failed with one import error** (`ModuleNotFoundError: No module named 'chain_of_relations'`); the runner reported 54 tests and one error.
  - `python3 -m http.server 8766 --directory research/cwq50-relational-execution` — could not bind; the environment returned `PermissionError: [Errno 1] Operation not permitted`. No HTTP/browser rendering check was possible in this environment.
- **Supported fixes and regressions:** The demo now obtains exact relation counts from the in-memory graph and records them, the plan order, and shared-variable steps in a `plan_decision` trace event. Exact fixture counts produce order `gamma, alpha, beta`, reduce peak intermediate rows from **8 to 1**, and preserve typed rows and three adapter queries. Inflating gamma's hint from **1 to 99** restores `alpha, beta, gamma` and peak **8**, while preserving the same final rows and query count. The website displays both outcomes and labels the evidence synthetic. No remaining failures occurred in the targeted suite.
- **Missing evidence:** This is a hint-sensitivity result on one synthetic graph plus a disconnected-atom unit fixture, not a general planner benchmark. It does not establish production query cost, wall time, or answer-quality gains. Browser rendering remains unverified because the sandbox denied local socket binding.
- **Next authorized work:** Add controlled fixtures with different variable-overlap and fan-out patterns, then evaluate whether richer distinct-count/selectivity hints improve stability over the current connectivity/cardinality heuristic. Keep all evidence synthetic and independent of CWQ/Fresh50 labels.
- **Blockers:** The pinned I41 package remains absent, preventing direct CoR/TGAR integration and full phase-test import. The local static server also cannot bind in this sandbox. Live model or graph access remains outside the current authorization.

## 2026-12-05 — Typed hash join and compact merge evidence

- **Commit:** Local and uncommitted on `research/cwq50-relational-execution-2026-12-02`; base `62a79e0`. Nothing was staged, committed, or pushed. Existing untracked research artifacts remain present.
- **Hypothesis:** A shared-variable hash index keyed by complete typed identity can preserve nested-loop result order and lineage while avoiding cross-key pair checks. Exact key partitions can account for every rejected pair without storing a quadratic list of pair records.
- **Files changed:** `relational/executor.py`; `relational/trace_adapter.py`; `diagnostics/trace_contract.py`; `diagnostics/relational_demo.py`; `tests/test_relational_executor.py`; `tests/test_relational_trace_adapter.py`; `tests/test_relational_demo.py`; `web/relational-demo.html`; `web/relational-demo.mjs`; `web/relational-demo.json`; `web/relational_demo_smoke_test.mjs`; `README.md`; `reports/RELATIONAL_HASH_JOIN_ABLATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **31/31 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **7/7 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed** and regenerated deterministic page data.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **5/5 passed**.
  - `git diff --check` — **passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -q` — **62 tests run, one import error** because `test_i41_runtime.py` cannot import `chain_of_relations`; the pinned `snapshots/iter41_checkpoint_a/source` package is absent.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — **12 tests run, two failures** because `offline-replay/data/strategy_spec.json` is absent. Historical replay inputs/spec were not recreated or modified.
- **Supported fixes and regressions:** Shared-key AND joins now index the right input by the full typed key and preserve left-major/right-bucket ordering, duplicate multiplicity, output row IDs, bindings, and lineage. The trace evidence includes ordered key partitions, unmatched rows, matched input/output IDs, and exact candidate/match/elimination counts. The recorder checks these against the captured rows and provenance; malformed counts or missing partitions fail closed. In a deterministic 128×128 disjoint-key fixture, the nested reference checks **16,384** pairs; the indexed join makes **128** left-key probes, examines **0** same-key pairs, and represents all **16,384** rejected pairs in **256** partitions. A duplicate-key fixture yields **5** matches from **9** candidate pairs with stable pair order. No targeted-test regression occurred.
- **Missing evidence:** The operation-count fixture is not a wall-clock, adversarial-hash, production-query, or accuracy benchmark. The browser layout has not been visually rendered because the sandbox denied local HTTP socket binding; generated JSON, JS syntax and Node smoke checks pass. No CWQ/Fresh50 items, gold answers, or external graph/model calls were used.
- **Next authorized work:** Add strict versioned plan deserialization and execute plans reconstructed from canonical JSON, with round-trip and malformed-schema fixtures. Keep all execution synthetic and trace-backed.
- **Blockers:** Direct CoR/TGAR integration and full phase discovery need the missing pinned I41 source package. The historical offline replay suite needs its absent strategy-spec data directory. Live calls remain gated by separate explicit approval.

## 2026-12-05 — Strict relational-plan JSON round trip

- **Commit:** Local and uncommitted on `research/cwq50-relational-execution-2026-12-02`; base `62a79e0`. Nothing was staged, committed, or pushed. Existing untracked research artifacts remain present.
- **Hypothesis:** A versioned plan schema is only executable/reviewable if JSON can be parsed back into the typed IR with the same plan hash and if malformed or ambiguous documents fail before query execution.
- **Files changed:** `relational/plan.py`; `tests/test_relational_executor.py`; `diagnostics/relational_demo.py`; `tests/test_relational_demo.py`; `web/relational-demo.mjs`; `web/relational_demo_smoke_test.mjs`; `web/relational-demo.json`; `README.md`; `reports/RELATIONAL_HASH_JOIN_ABLATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **33/33 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **7/7 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**; all 11 scenarios were regenerated from plan JSON round trips.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **5/5 passed**.
  - `git diff --check` — **passed**.
  - Full phase discovery — **64 tests run, one import error** because `test_i41_runtime.py` cannot import the absent pinned `chain_of_relations` package.
- **Supported fixes and regressions:** Added strict `RelationalPlan.from_dict` and `from_json` for `relational-plan.v1`, including duplicate-key, unknown-field/version, non-finite-number, direction, typed-constant, answer-variable, and OR-schema validation. Every demo scenario now reconstructs the canonical plan JSON before execution; the review page exposes that plan beside its trace. The reconstructed plan equals the authored plan and retains its canonical hash in all fixture checks. No targeted regression occurred.
- **Missing evidence:** Only v1 is supported; there is no migration/version compatibility suite, parser size/depth limit study, or CoR/TGAR integration. Synthetic plan round trips do not establish method-level execution parity. The browser was not visually rendered because local socket binding is denied in this environment.
- **Next authorized work:** Add deterministic generated typed graph cases and compare optimized execution with an independent exhaustive relational oracle, checking bindings, duplicate multiplicity, order, typed constants, and trace lineage across multiple conjunction shapes.
- **Blockers:** Pinned I41 source remains absent, preventing direct CoR/TGAR integration and full phase discovery. Historical offline replay data is separately absent. Live model/graph calls require separate approval.

## 2026-12-05 — Generated differential execution fixtures

- **Commit:** Local and uncommitted on `research/cwq50-relational-execution-2026-12-02`; base `62a79e0`. No staging, commit, or push.
- **Hypothesis:** Planner reordering and indexed joins should preserve the same complete typed binding multiset as an independent exhaustive natural-join evaluator across varied graph shapes, constants, directions, duplicate triples, and URI/literal values.
- **Files changed:** `tests/test_relational_differential.py`; `reports/RELATIONAL_DIFFERENTIAL_CHECKS.md`; `README.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_differential.py' -v` — **1 test passed**, covering **16 fixed-seed cases** and **32 validated cwq50.trace.v1 execution traces**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **34/34 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **7/7 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - Full phase discovery — **65 tests run, one import error** from the missing pinned `chain_of_relations` package in `test_i41_runtime.py`.
  - `node --test web/relational_demo_smoke_test.mjs` — **5/5 passed**; `node --check web/relational-demo.mjs` and `git diff --check` — **passed**.
- **Supported fixes and regressions:** Original and planner-reordered conjunctions match the independent exhaustive oracle as typed binding multisets for 4 graph shapes × 4 fixed seeds. The fixtures include URI and datatype/language-tagged literal values, constants, reverse edges, fan-out, and duplicate-triple inputs. Emitted URI answer sets, completeness, query lineage, and projected query/merge/terminal traces also match the oracle contract. No targeted regression occurred.
- **Missing evidence:** The generated fixtures are small and synthetic; they do not model Freebase data distributions, network/backend failures, or production scale. The oracle uses the in-memory adapter for atom scans, so atom evaluation is covered by separate adapter tests rather than independently reimplemented here. No CWQ/Fresh50 accuracy or runtime gain is claimed.
- **Next authorized work:** Audit planner hint identity for repeated relation predicates with different constants or directions. Determine whether relation-ID-keyed statistics can misorder such self-joins, then add a controlled fixture and atom-specific estimates if the ambiguity is confirmed.
- **Blockers:** Pinned I41 source is still absent, so direct method integration remains unavailable. Historical offline replay fixture data is also absent. Live model or graph work remains separately gated.

## 2026-12-05 — Atom-specific estimates for repeated predicates

- **Commit:** Local and uncommitted on `research/cwq50-relational-execution-2026-12-02`; base `62a79e0`. No staging, commit, or push; pre-existing untracked research files remain present.
- **Hypothesis:** Relation-ID-keyed estimates are ambiguous when a conjunction repeats one predicate with different directions or constants. A stable full-atom key should retain distinct row and distinct-count hints and allow the planner to select the more selective atom without changing query results.
- **Files changed:** `relational/plan.py`; `relational/planner.py`; `relational/__init__.py`; `tests/test_join_planner.py`; `diagnostics/relational_demo.py`; `tests/test_relational_demo.py`; `web/relational-demo.html`; `web/relational-demo.mjs`; `web/relational-demo.json`; `web/relational_demo_smoke_test.mjs`; `README.md`; `reports/RELATIONAL_REPEATED_PREDICATE_ABLATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_join_planner.py' -v` — **7/7 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **8/8 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **35/35 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **7/7 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**; the page now contains **13** trace scenarios.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
  - `git diff --check` — **passed**.
  - Full phase discovery — **67 tests run, one import error** because the pinned `chain_of_relations` package is missing for `test_i41_runtime.py`.
- **Supported fixes and regressions:** Added stable SHA-256 `relation_atom_key` and atom-keyed row/distinct-count hint inputs. Atom hints override relation-ID fallbacks; `JoinOrderDecision` now retains ordered atom fingerprints and per-atom estimate evidence. In the repeated-predicate fixture, the broad forward atom has 9 rows and the reverse constant atom has 1; relation-level hints keep the broad atom first, while atom-specific hints put the 1-row atom first. Query row ordering changes from `[9, 1]` to `[1, 9]`, left-key probes from 9 to 1, and both executions retain identical typed results with two adapter calls. This is not a backend scan or latency reduction claim. Existing relation-ID planner behavior and all targeted tests pass.
- **Missing evidence:** Atom-level fingerprints and estimates are proven on this controlled repeated-predicate fixture. Dynamic selectivity after a prior binding, real backend estimate quality, performance, and browser rendering remain unverified. The UI's JSON and smoke checks pass; local server binding is unavailable here.
- **Next authorized work:** Audit the planner's static distinct-count update after joins. Determine how the current `min(distinct counts)` rule behaves for repeated/shared variables and correlated values, then add a synthetic fan-out fixture or revise the estimate with explicit limitations.
- **Blockers:** The absent I41 source still prevents direct CoR/TGAR parity and one full-suite import. Historical offline replay still lacks its saved strategy-spec data. Live calls remain separately approval-gated.

## 2026-12-05 — Distinct-count propagation bounds and replay-test isolation

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`. No files were staged, committed, or pushed. The checkout already contained other modified and untracked research artifacts; they remain preserved.
- **Hypothesis:** A distinct-value estimate should not exceed the atom or intermediate row estimate it describes. Bounding atom hints before prediction and carried counts after each estimated join should prevent internally impossible planner state while preserving the original supplied hints for review.
- **Files changed:** `relational/planner.py`; `tests/test_join_planner.py`; `diagnostics/relational_demo.py`; `tests/test_relational_demo.py`; `web/relational-demo.html`; `web/relational-demo.mjs`; `web/relational-demo.json`; `web/relational_demo_smoke_test.mjs`; `README.md`; `reports/RELATIONAL_DISTINCT_COUNT_PROPAGATION.md`; `offline-replay/tests/test_pipeline.py`; `offline-replay/README.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **9/9 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **36/36 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **9/9 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **7/7 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_request_budget.py' -q` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**; regenerated the deterministic JSON with **15 scenarios**.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — initially **2 failures** because pipeline tests referenced the absent archived strategy spec; after making those tests write a minimal temporary synthetic spec, **12/12 passed**. No archived result/spec file was recreated or changed.
  - `node --test offline-replay/tests/ui_smoke_test.mjs` — **3/4 passed**; the generated-view integration check cannot read absent `offline-replay/data/replay_view.json`. `artifact_hashes.json` records its expected digest, but the view is not present. No substitute historical case or gold data was generated.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:. python3 -m unittest discover -s tests -q` — **70 tests run, one import error** because `chain_of_relations` is absent from the pinned snapshot location.
  - `git diff --check` — **passed** after the progress entry; cached diff is empty. A trailing-whitespace scan across the 13 touched paths also passed.
- **Supported fixes and regressions:** Supplied distinct-count hints remain preserved as raw evidence. Effective atom counts are capped by known atom row estimates before cardinality calculation; after each planned join, shared counts use the existing minimum rule, carried/new counts are updated, and all known counts are capped by the estimated intermediate rows. The four-atom exact fixture records row estimates `8 → 1 → 1 → 3`; after the one-row join, `x` is capped from 8 to 1. Original and planned runs both return the same three typed rows, make four adapter calls, and peak at three merge rows. A deliberately inconsistent candidate hint of 400 for a four-row atom is capped to four; the synthetic execution retains the same typed output. The website's plan-decision trace exposes per-step effective estimates. The replay pipeline tests now use isolated synthetic specs and pass without reconstructing archive artifacts.
- **Missing evidence:** These fixtures establish local estimate coherence and execution parity only. They do not show improved plan quality, latency, backend work, or benchmark accuracy. Uniform/independent-value assumptions and domain-overlap errors remain. The updated relational page passed static JSON/JS smoke checks but was not visually rendered because local HTTP binding is unavailable. The Fresh50 replay-view UI integration still lacks its archived generated `data/replay_view.json` artifact.
- **Next authorized work:** Add controlled skewed and correlated-domain fixtures to measure where the distinct-count estimate diverges from actual intermediate cardinality, then revise the estimate only if the evidence supports a change. Preserve separate execution traces and avoid benchmark claims. Continue the typed executor/planner prototype without waiting for external calls.
- **Blockers:** Direct CoR/TGAR runtime parity and the full phase-suite import need the absent pinned I41 source. Fresh50 viewer integration needs the archived replay-view inputs/artifact restored. Live model and graph calls remain separately approval-gated.

## 2026-12-05 — Distinct-count sensitivity to shared-key skew

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`. No files were staged, committed, or pushed. All pre-existing modified and untracked research artifacts remain in place.
- **Hypothesis:** Exact per-atom row counts and per-variable distinct counts may still be insufficient to predict join cardinality when shared-key frequencies differ. Controlled distributions with identical summaries can measure this limit without using benchmark data.
- **Files changed:** `tests/test_join_planner.py`; `diagnostics/relational_demo.py`; `tests/test_relational_demo.py`; `web/relational-demo.html`; `web/relational-demo.mjs`; `web/relational-demo.json`; `web/relational_demo_smoke_test.mjs`; `README.md`; `reports/RELATIONAL_ESTIMATOR_SKEW_ABLATION.md`; `reports/RELATIONAL_DISTINCT_COUNT_PROPAGATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **10/10 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **10/10 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **37/37 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**; regenerated the 18-scenario page data.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **7/7 passed**; `test_trace_contract.py` — **13/13 passed**; `test_request_budget.py` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — **12/12 passed** using the updated synthetic temporary-spec tests.
  - Full phase discovery — **72 tests run, one import error** because `chain_of_relations` is absent from the pinned snapshot path.
  - `node --test offline-replay/tests/ui_smoke_test.mjs` — **3/4 passed**; the generated replay-view integration cannot open absent `offline-replay/data/replay_view.json`.
- **Supported fixes and regressions:** Three two-atom graphs keep both scans at four rows and the shared variable at two distinct values. The planner estimates eight rows in each. Balanced frequencies produce eight observed rows, aligned `3:1` skew produces ten, and opposed `3:1`/`1:3` skew produces six. Each case is complete, uses two adapter calls, and has validated query/merge trace evidence. The relational website shows the cases side by side. The estimator was not changed: the evidence establishes its existing uniformity limitation but does not identify a safe general replacement. No new targeted regression occurred.
- **Missing evidence:** These cases do not model Freebase distributions or establish the value/cost of frequency summaries. No backend work, latency, answer quality, or benchmark result is claimed. The browser has not been visually rendered because the local server cannot bind in this environment. The Fresh50 viewer artifact and pinned I41 source remain absent.
- **Next authorized work:** Prototype a compact typed shared-key frequency summary on synthetic fixtures and compare predicted rows against the existing NDV estimate across balanced, skewed, and disjoint domains. Bound histogram size, retain provenance, and reject any approach that cannot improve the tested estimates without breaking trace or binding parity.
- **Blockers:** Direct method parity requires the absent I41 package. Fresh50 viewer integration requires recovery of its archived generated artifact; the legacy checkout path is not readable from this workspace session. No live calls or sealed holdouts were accessed.

## 2026-12-05 — Skew stress ablation for distinct-count estimates

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`; no staging, commit, or push.
- **Hypothesis:** Per-atom row counts and distinct counts can be identical while actual join sizes differ because the shared-key frequencies align differently. A controlled synthetic test can establish whether the current point estimate captures this signal.
- **Files changed:** `tests/test_join_planner.py`; `diagnostics/relational_demo.py`; `tests/test_relational_demo.py`; `web/relational-demo.html`; `web/relational-demo.mjs`; `web/relational-demo.json`; `web/relational_demo_smoke_test.mjs`; `README.md`; `reports/RELATIONAL_ESTIMATOR_SKEW_ABLATION.md`; `reports/RELATIONAL_DISTINCT_COUNT_PROPAGATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **10/10 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **10/10 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **37/37 passed**.
  - Memory adapter — **7/7 passed**; trace contract — **13/13 passed**; request budget — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**, regenerating 18 synthetic trace scenarios.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — **12/12 passed** with the test-only temporary strategy spec.
  - Full phase discovery — **72 tests run, one import error** for missing pinned `chain_of_relations` source.
  - Fresh50 replay UI smoke — **3/4 passed**; its generated-view integration still fails on absent `offline-replay/data/replay_view.json`.
- **Supported fixes and regressions:** With two four-row scans and shared-key NDV 2 on both sides, the planner estimates eight join rows for all three distributions. Exact outputs are 8 rows for balanced frequencies, 10 for aligned `3:1` skew, and 6 for opposed `3:1`/`1:3` skew. All three traces validate and both adapter calls are complete. The page and report now show this miss directly. The planner formula was not changed: the evidence confirms it lacks frequency/skew information, but these fixtures do not support choosing a general replacement. No new targeted regression appeared.
- **Missing evidence:** No real backend histogram, skew distribution, runtime benefit, or accuracy evidence is available. The demonstration site has passed generated-data and JavaScript smoke checks but has not been visually rendered. I41 method integration and the Fresh50 replay-view artifact remain unavailable.
- **Next authorized work:** Prototype a compact typed shared-key frequency summary on these synthetic fixtures, compare it against the NDV estimate on balanced, skewed, and disjoint domains, and preserve binding/trace parity. Bound summary size and keep its provenance explicit; do not claim production gains without backend evidence.
- **Blockers:** The pinned I41 package is absent; the local Fresh50 view artifact is absent and its legacy source path cannot be read in this task. Neither blocks synthetic planner work. No network, model, Freebase, cohort-change, or holdout operation occurred.

## 2026-12-05 — Bounded typed frequency summary prototype

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`. Nothing is staged, committed, or pushed; pre-existing dirty and untracked research artifacts remain preserved.
- **Hypothesis:** Complete typed per-variable frequency summaries can improve join-cardinality estimates for single-key skew and disjoint domains, provided summaries are bounded and the trace records only compact provenance.
- **Files changed:** `relational/memory_adapter.py`; `relational/planner.py`; `relational/__init__.py`; `diagnostics/trace_contract.py`; `diagnostics/relational_demo.py`; `tests/test_memory_adapter.py`; `tests/test_join_planner.py`; `tests/test_trace_contract.py`; `tests/test_relational_demo.py`; `web/relational-demo.mjs`; `web/relational_demo_smoke_test.mjs`; generated `web/relational-demo.json`; `README.md`; `reports/RELATIONAL_ESTIMATOR_SKEW_ABLATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **8/8 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **15/15 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **11/11 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **38/38 passed**; request-budget tests — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**, regenerating **18 scenarios**; all scenario trace-validation error lists are empty.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — **12/12 passed**.
  - `node --test offline-replay/tests/ui_smoke_test.mjs` — **3/4 passed**; the generated replay-view case errors because `offline-replay/data/replay_view.json` is absent.
  - Full phase discovery — **79 tests run, one import error**, because `chain_of_relations` is absent from the pinned I41 snapshot path.
- **Supported fixes and regressions:** The adapter supplies complete summaries only up to 64 distinct values per variable. The planner validates atom-specific row counts, typed values, distinct counts, and summary totals; single-shared-variable estimates sum products for matching typed values and propagate the exact shared-variable histogram. Plan trace evidence contains counts and SHA-256 digests, not raw keys, and the validator rejects malformed, oversized, impossible, or expanded raw-value evidence. With identical four-row scans, NDV-only estimates remain `8, 8, 8`, while typed-frequency estimates and observed joins are `8, 10, 6`. In the disjoint fixture, NDV estimates `2`; typed frequencies estimate `0`, matching the complete empty join. The site now displays both comparisons. No targeted relational regression appeared.
- **Missing evidence:** These exact results use synthetic in-memory graphs only. No Freebase/backend histogram acquisition cost, latency, planner/runtime gain, answer quality, or benchmark gain is established. Browser rendering remains unavailable; generated JSON and JavaScript smoke checks passed. No frozen cohort, Fresh50 cases, or holdouts were used.
- **Next authorized work:** Stress estimator fallback boundaries with over-cap summaries and joins sharing multiple variables; verify that unavailable summaries and marginal-only multi-key summaries fall back without changing typed binding results. Add the result to the review report/site only if the fixtures make the limitation clearer.
- **Blockers:** The absent pinned I41 source prevents runtime integration tests, and the absent Fresh50 `replay_view.json` prevents one unrelated UI smoke case. Neither blocks synthetic estimator work. No live model, graph, or network requests were made.

## 2026-12-05 — Frequency fallback boundary stress

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`; no files staged, committed, or pushed.
- **Hypothesis:** The 64-value cap and single-shared-variable rule should cause explicit NDV fallback, preserve typed execution results, and avoid presenting marginal histograms as a joint-frequency estimate.
- **Files changed:** `diagnostics/relational_demo.py`; `tests/test_join_planner.py`; `tests/test_relational_demo.py`; `web/relational-demo.html`; `web/relational-demo.mjs`; `web/relational_demo_smoke_test.mjs`; generated `web/relational-demo.json`; `README.md`; `reports/RELATIONAL_ESTIMATOR_SKEW_ABLATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — final run **15/15 passed**. Earlier implementation runs exposed a missing test helper and then its misplaced indentation; both were repaired before the passing run.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **12/12 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **39/39 passed**.
  - Memory adapter — **8/8 passed**; trace contract — **15/15 passed**; request budget — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**, regenerated **20 scenarios**; all scenario trace-validation error lists are empty.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — **12/12 passed**.
  - `node --test offline-replay/tests/ui_smoke_test.mjs` — **3/4 passed**; the remaining case cannot open absent `offline-replay/data/replay_view.json`.
  - Full phase discovery — **82 tests run, one import error** because `chain_of_relations` is missing from the pinned I41 snapshot path.
- **Supported fixes and regressions:** In the over-cap case, both scans have 66 rows and shared-key NDV 65. The adapter omits those oversized histograms; planner mode remains `distinct_count_uniform`, estimates 68, and the complete typed join returns 67. In the multi-variable fixture, both scans have two rows and NDV two for each of `x` and `y`; complete marginal summaries exist, but the `(x, y)` pairs are disjoint. The planner correctly uses `distinct_count_uniform`, estimates 1, and the complete join returns zero rows. Original and planned executions have identical typed binding-row multisets in both cases. The site now shows these fallback limits, and every new trace validates without raw summary values.
- **Missing evidence:** These fixtures are synthetic and do not measure backend histogram costs, production estimate accuracy, latency, answer quality, or benchmark performance. Browser rendering is still unavailable, though generated-data and JavaScript smoke checks pass. No cohort or historical Fresh50 data was used.
- **Next authorized work:** Inspect and test frequency-histogram propagation through cartesian steps and disconnected plan components; verify that later single-variable joins use only valid marginals and that estimates stay within feasible row bounds.
- **Blockers:** Full pinned-runtime testing still needs the absent `chain_of_relations` source; the separate Fresh50 viewer smoke still needs its archived `replay_view.json`. Neither blocks continued synthetic planner work. No live model, graph, or network request was made.

## 2026-12-05 — Cartesian frequency propagation and empty inputs

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`; no staging, commit, or push.
- **Hypothesis:** Complete single-variable marginals can remain usable after a known-row-count cartesian product, while an empty intermediate must discard stale histogram entries and force subsequent estimates to remain zero-input estimates.
- **Files changed:** `relational/planner.py`; `diagnostics/trace_contract.py`; `diagnostics/relational_demo.py`; `tests/test_join_planner.py`; `tests/test_trace_contract.py`; `tests/test_relational_demo.py`; `web/relational-demo.html`; `web/relational-demo.mjs`; `web/relational_demo_smoke_test.mjs`; generated `web/relational-demo.json`; `README.md`; `reports/RELATIONAL_ESTIMATOR_SKEW_ABLATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **17/17 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **8/8 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **15/15 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **13/13 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **40/40 passed**; request-budget tests — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**; the generated **22-scenario** JSON has no trace-validation errors.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — **12/12 passed**.
  - `node --test offline-replay/tests/ui_smoke_test.mjs` — **3/4 passed**; the generated replay-view test cannot open absent `offline-replay/data/replay_view.json`.
  - Full phase discovery — **85 tests run, one import error** for missing `chain_of_relations` in the pinned I41 snapshot.
- **Supported fixes and regressions:** A positive disconnected plan estimates `2 → 6 → 8` through a two-row join, a `2 × 3` cartesian product, and a later single-variable frequency join. It returns eight rows and has the same typed binding multiset as the original plan. Inspection exposed a zero-row propagation defect: a cartesian step could scale histogram counts to zero but retain their value keys, allowing a later step to claim typed-frequency mode. Zero-input checks now precede frequency matching, and an empty cartesian output clears carried summaries. The empty plan records modes `typed_value_frequency → zero_input_rows → zero_input_rows` and estimates `0 → 0 → 0`; original and planned typed results both remain empty. The trace contract also rejects a nonempty histogram count on an empty input. The site now includes both cases. No targeted regression remains.
- **Missing evidence:** These fixtures use exact statistics from synthetic graphs; they do not measure estimates from a real backend, histogram acquisition cost, runtime, answer quality, or benchmark accuracy. The browser has not been visually rendered. No frozen CWQ, Fresh50, or holdout data was used.
- **Next authorized work:** Test atom-specific frequency summaries with repeated relation IDs, direction reversal, and typed constants; ensure the atom fingerprint selects the correct histogram and that the trace distinguishes raw estimates by atom.
- **Blockers:** Pinned CoR/TGAR runtime tests require the absent `chain_of_relations` source; one unrelated Fresh50 UI case requires its absent archived `replay_view.json`. Synthetic planner work remains unblocked. No live request was made.

## 2026-12-05 — Atom-keyed typed frequency evidence

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`; no staging, commit, or push.
- **Hypothesis:** When repeated predicates share a relation ID but differ by direction or constant, complete typed frequency summaries must stay keyed to each exact atom and retain the same binding semantics under reordering.
- **Files changed:** `diagnostics/relational_demo.py`; `tests/test_join_planner.py`; `tests/test_relational_demo.py`; `web/relational-demo.mjs`; `web/relational_demo_smoke_test.mjs`; generated `web/relational-demo.json`; `README.md`; `reports/RELATIONAL_ESTIMATOR_SKEW_ABLATION.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **17/17 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q` — **8/8 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **15/15 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q` — **40/40 passed**; request-budget tests — **4/4 passed**; offline-replay Python tests — **12/12 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**, generating **22 scenarios** with no trace-validation errors.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**.
- **Supported fixes and regressions:** In the repeated-predicate fixture, the forward scan has 9 rows and 9 distinct `person` values; the reverse constant filter has 1 row and 1 distinct `person` value. The full atom keys separate their summaries, select the reverse filter first, and estimate one joined row using `typed_value_frequency`. Swapping the histograms is rejected because they no longer sum to their atom-specific row counts. Original and reordered executions return the same typed rows and emitted IDs. The page exposes value counts and the estimate; trace evidence carries digests without raw keys. No targeted regression appeared.
- **Missing evidence:** The atom-specific result is still an exact synthetic fixture. It does not establish how a real graph backend would provide or price these summaries, nor runtime, accuracy, or benchmark gains. The local browser has not been rendered visually.
- **Next authorized work:** Make join-order decisions fully reviewable by recording every candidate's estimate and tie-break fields at each planning step, then validate that evidence in the trace contract and demo.
- **Blockers:** The pinned method package and archived Fresh50 view artifact remain absent; neither prevents planner trace work. No live model, graph, or network call was made.

## 2026-12-05 — Complete candidate-ranking trace evidence

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`; nothing staged, committed, or pushed. Existing research artifacts remain present.
- **Hypothesis:** Join-order choices become independently reviewable when each step records all eligible source atoms, their variables and estimates, the deterministic ranking keys, and the winner linked to the exact planned atom order.
- **Files changed:** `relational/planner.py`; `relational/__init__.py`; `diagnostics/trace_contract.py`; `diagnostics/relational_demo.py`; `tests/test_join_planner.py`; `tests/test_trace_contract.py`; `tests/test_relational_demo.py`; `web/relational-demo.json`; `web/relational_demo_smoke_test.mjs`; `README.md`; this log.
- **Exact tests and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q` — **18/18 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q` — **18/18 passed**, including malformed-ranking, omitted-candidate, disconnected-component, and duplicate-atom fixtures.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q` — **14/14 passed**; `test_memory_adapter.py` — **8/8 passed**; `test_relational_*.py` — **41/41 passed**; `test_request_budget.py` — **4/4 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s offline-replay/tests -q` — **12/12 passed**.
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo` — **passed**, regenerating **22 synthetic scenarios** with validator-accepted traces.
  - `node --check web/relational-demo.mjs` — **passed**; `node --test web/relational_demo_smoke_test.mjs` — **6/6 passed**, including selected atom and relation order checks.
  - Full phase discovery — **90 tests run, one import error**: `test_i41_runtime.py` cannot import `chain_of_relations` because the pinned I41 source package is absent from this checkout.
  - During test development, one candidate fixture accidentally reused a bound variable and therefore had a connected step where the assertion expected a disconnected step. The validator exposed the fixture error; the fixture was corrected and all final focused suites passed.
- **Supported fixes and regressions:** Candidate evidence now records every seed atom and every eligible atom at later connected/disconnected steps, with source index, atom fingerprint, relation ID, full variable set, shared variables, scan estimate, join estimate, estimate mode, ranking key, and selected flag. The trace includes the chosen atom fingerprints and relation order. Validation reconstructs connectivity from the source variable sets, checks candidate-set completeness, seed and remaining-atom degrees, stable source identity (including identical duplicate atom occurrences), estimate continuity, exact ranking keys, one winner per step, and agreement with the selected plan order. The static demo data was regenerated; every scenario trace validates. These checks establish deterministic synthetic planner behavior only; no estimate or benchmark improvement is claimed.
- **Missing evidence:** The trace does not include a source-plan serialization, so validation checks topology as represented by the recorded atom variable sets and source hash rather than independently rebuilding those sets from a source plan. Candidate evidence size and validation cost have not yet been measured on larger plans. No method runtime, Freebase data, accuracy, or cohort result was exercised. The page's trace JSON passed smoke checks but was not visually rendered.
- **Next authorized work:** Measure candidate-evidence size and validator cost on deterministic synthetic chain, star, and disconnected plans at increasing atom counts. Preserve all candidates in the measurement; if growth is impractical, revise the compact schema without losing winner, tie-break, and completeness evidence.
- **Blockers:** Direct I41 runtime parity remains blocked by the absent `chain_of_relations` package. The separate Fresh50 viewer still has a previously documented missing `offline-replay/data/replay_view.json` smoke artifact. Neither blocks offline planner and trace work. No live model or graph calls, cohort changes, holdout access, or legacy/main edits occurred.

## 2026-12-05 — Candidate trace size and validation ablation

- **Commit:** Uncommitted on `research/cwq50-relational-execution-2026-12-02`, base `62a79e0`; nothing staged, committed, or pushed.
- **Hypothesis:** Complete candidate traces may grow with the number and shape of join candidates; measuring event bytes and validation time can identify whether the current readable representation is suitable for the synthetic demo and what production evidence is still needed.
- **Files changed:** `diagnostics/candidate_trace_size.py`; `reports/RELATIONAL_CANDIDATE_TRACE_SIZE_ABLATION.md`; `README.md`; this log.
- **Exact checks and outcomes:**
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.candidate_trace_size` — **passed** across 15 synthetic plans (3 shapes × 5 sizes), with seven trace validations per plan and exact round-trip equality for each compact projection.
  - The current demo summary reported **22 scenarios**, **15** planner decision events, **2,621,007 bytes** for `web/relational-demo.json`, and a largest decision event of **9,241 bytes**.
- **Supported findings and regressions:** On Python 3.11.5/macOS 15.6.1 arm64, 64-atom chain, star, and disconnected-pair decision events serialized to **88,972**, **1,592,669**, and **812,819 bytes**; median validation times were **3.704**, **51.676**, and **21.055 ms** in the recorded run. Candidate counts were 128, 2,080, and 1,088. A compact encoding that stores source atom metadata once reduced the 64-atom payloads by **67.5%**, **85.2%**, and **86.4%** respectively, and was expanded back to the exact original payload before accepting each measurement. No candidate information was dropped and no production trace schema changed.
- **Decision and limits:** Keep the readable complete schema for the current small synthetic demonstration: its largest planner event is about 9 KB and validates cleanly. Do not cap eligible candidates. The compact projection is a measured storage option, not an integrated trace format. Synthetic shape and timing results do not establish real CoR/TGAR plan-size distributions, production trace cost, or answer quality.
- **Next authorized work:** The offline planner/executor and review demo now meet the synthetic prototype objective. Direct CoR/TGAR method parity remains a separate follow-up: restore the pinned `chain_of_relations` package under `snapshots/iter41_checkpoint_a/source`, then rerun the I41 runtime suite and inspect binding/trace parity. Do not infer method-level results from these synthetic fixtures.
- **Blockers:** `tests/test_i41_runtime.py` still fails import because `chain_of_relations` is absent. The Fresh50 replay-view UI smoke remains separately limited by absent `offline-replay/data/replay_view.json`. No external model or graph calls were made, and no cohort or holdout data was used.
