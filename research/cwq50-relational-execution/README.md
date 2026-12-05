# CWQ-50 Relational Execution Research

## Scope and evidence boundary

This phase keeps the frozen CWQ-only development cohort unchanged. Cohort rows, gold answers, holdout data, credentials, and historical Fresh50 result files are not part of this offline prototype bundle. Fresh50 remains separate retrospective diagnostic material.

The implementation here is an offline relational-planning and execution prototype. Its synthetic fixtures establish typed binding and execution behavior only; they do not establish CWQ/Fresh50 accuracy, production graph behavior, or a benchmark gain. No live OpenAI, Freebase, or SPARQL requests are made.

## Prototype layout

- `relational/plan.py` defines the strict `relational-plan.v1` typed plan schema.
- `relational/executor.py` evaluates atoms, natural joins, and OR unions while preserving complete typed rows and source lineage. Incomplete work cannot emit terminal answers.
- `relational/memory_adapter.py` evaluates fixed synthetic triples with explicit completeness and row-cap evidence.
- `relational/planner.py` orders conjunctions from supplied row counts, distinct counts, and bounded typed frequencies. Its estimates are only as useful as the supplied summaries; multi-variable joint-frequency estimates are not supported.
- `relational/trace_adapter.py` projects execution events into the phase's `cwq50.trace.v1` contract.
- `diagnostics/relational_demo.py` creates deterministic synthetic scenarios and the local demonstration data.
- `integrations/cor_relational.py` compiles CoR's directed relation chain and answer constraints into one typed plan, gathers fixture statistics, runs the planner/executor, and validates the trace.
- `diagnostics/offline_cor_integration.py` runs the repository's real `CoRAgent.answer` control flow with deterministic service stubs and the synthetic relational adapter.
- `chain_of_relations/methods/cor/agent.py` accepts an optional relational executor adapter. With `answer(..., relational_constraints=...)`, prefix searches execute only the current CoR path. After CoR selects terminal `Stop` or `Constraint`, the adapter rechecks that selected path and runs the typed answer predicates. If the terminal path IDs differ from the IDs shown to the reasoner, CoR fails closed for an inconsistent snapshot. Per-call traces are retained in execution order. Incomplete path queries stop before reasoning; incomplete terminal constraints suppress answers and direct generation. Without an adapter, the existing answer path remains active.
- `tests/` contains focused executor, planner, adapter, differential-oracle, and trace-contract checks.
- `reports/RELATIONAL_*.md` documents controlled synthetic comparisons and their claim limits.
- `reports/COR_RELATIONAL_SYNTHETIC_INTEGRATION.md` documents the end-to-end result and limitations.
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
  --output research/cwq50-relational-execution/web/cor-relational-integration.json
```

Open `/web/cor-relational-integration.html`. The page shows the three complete CoR path candidates, the one candidate satisfying both answer constraints, the planner's selected atom order, complete per-execution traces, a reasoner-selection gate, a complete empty-result case, truncated-execution controls, and a changed-path snapshot control. It compares adapter query counts on the same fixed graph at two depths: **9 vs 10** at two hops and **14 vs 18** at three hops, with the same answers (`m.manager1` and `m.city1`). A one-hop control records the tradeoff: **5 vs 4** calls because terminal evaluation rereads the path. These are synthetic in-memory atom-query counts, not remote latency or cost estimates. If the terminal path changes between reads, the agent returns `INCOMPLETE_EXECUTION` without an answer. The JSON file is reproducible synthetic review data and is generated locally.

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
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_trace_contract.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_request_budget.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. \
  python3 -m unittest discover -s research/cwq50-relational-execution/tests -p 'test_cor_relational_integration.py' -q
node --check research/cwq50-relational-execution/web/relational-demo.mjs
node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs
node --check research/cwq50-relational-execution/web/cor-relational-integration.mjs
node --test research/cwq50-relational-execution/web/cor_relational_integration_smoke_test.mjs
```

The integration harness imports the repository's actual `CoRAgent` class and runs its DFS answer loop. It replaces relation discovery, relation pruning, and model reasoning with deterministic fixture services; the configured `entity_search` adapter compiles and executes the path and answer constraints through the relational package. If the optional OpenAI or SPARQL client package is absent, import-only stubs fail if constructed. Tests also forbid socket connections. The optional adapter path is integrated in the CoR source, but this does not establish live backend integration.

On the complete synthetic graph, the CoR path returns **3** candidates to reasoning and the typed conjunction emits **1** after CoR selects `Stop` and the executor checks nationality and profession on the shared answer variable. Exact fixture statistics select estimated intermediate rows `2 → 1 → 1`; the CoR answer IDs match the executor IDs. The final trace now includes both the baseline path query and the constrained execution. A mixed-direction two-hop test confirms that answer constraints do not filter the intermediate candidates used for the `Forward` decision. With a two-row cap, an incomplete path stops before reasoning; a second control keeps the path complete but truncates the terminal constraint scan, then suppresses the final answer and direct-generation fallback. A graph-change control adds a path binding between reasoning and the terminal recheck; the agent detects the mismatch and fails closed. Default CoR behavior without an adapter remains on the existing path.

The synthetic query-count comparison measures **one fewer adapter atom query out of 10** on a two-hop path (10%) and **four fewer out of 18** on a three-hop path (22.2%). It also records the one-hop regression of **one extra query**. These measurements demonstrate scheduling behavior on fixed triples only; they do not estimate network round trips, latency, remote API billing, or benchmark performance.

The answer-selection control returns only executor-approved IDs even when the reasoning stub also selects a candidate that fails the constraints and an unknown name. A complete empty constraint result returns `NO_RELATIONAL_ANSWER` without direct generation.

A duplicate-display-name control verifies that one selected name can still preserve both distinct executor-approved URI IDs. The preserved baseline coverage report records no saved CoR/TGAR predictions or traces for the frozen CWQ-50. The local replay bundle is Fresh50-only and remains separate; the combined CWQ dataset was not opened for this audit.

The separate historical `test_i41_runtime.py` depends on a pinned snapshot absent from this checkout and is not part of these focused checks. The synthetic integration establishes control-flow and typed-constraint behavior only; it is not a CWQ/Fresh50 accuracy or cost result.
