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
- `tests/` contains focused executor, planner, adapter, differential-oracle, and trace-contract checks.
- `reports/RELATIONAL_*.md` documents controlled synthetic comparisons and their claim limits.
- `DECISION_LOG.md` records the selected path for the next integration milestone.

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
node --check research/cwq50-relational-execution/web/relational-demo.mjs
node --test research/cwq50-relational-execution/web/relational_demo_smoke_test.mjs
```

The separate historical `test_i41_runtime.py` depends on a pinned snapshot absent from this checkout and is not part of these focused checks. The upcoming CoR integration will target the repository's existing offline CoR code with injected deterministic services; it will not change the legacy method implementation or use a live backend.
