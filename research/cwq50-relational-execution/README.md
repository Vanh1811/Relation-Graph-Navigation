# CWQ-50 Relational Execution Research

## Current state

The fixed development cohort is frozen at 50 CWQ training questions. Its SHA-256 is recorded in `data/cohort_manifest.sha256`. The set is for exposed diagnosis and prototype work; it is not a test set and must not support generalization claims.

No saved CoR or TGAR predictions or traces matched these 50 IDs in the reviewed historical result directories. The review app starts with method status `MISSING`, `execution_state: NOT_RUN`, and missing traces. It does not create example results. A phase-local offline trace recorder and synthetic contract suite now exist, and an adapter exercises the pinned CoR/TGAR methods in offline parity fixtures. The verified I41 source package supplies the method code for the offline harness. Reproducing the original I41 experiment still requires ten matching harness files. Baseline decision remains `TRACE_CONTRACT_INCOMPLETE`; no live run is authorized.

The offline review page also scans question wording and summarizes recurring surface cues. This is a prompt-structure inventory only: with no saved predictions or scores, the currently wrong questions are unknown. See [`reports/BASELINE_01_QUESTION_TEXT_ANALYSIS.md`](reports/BASELINE_01_QUESTION_TEXT_ANALYSIS.md) for all 50 question rows and the observed wording groups.

## Start the local review site

From the repository root:

```sh
python3 -m http.server 8765 --directory research/cwq50-relational-execution
```

Open `http://localhost:8765/web/`. The app runs locally, uses no external libraries, and stores reviewer edits in this browser's local storage. Use the export buttons to save annotations as JSON or CSV.

## Review the archived Fresh50 comparison

Open `http://localhost:8765/web/fresh50.html` for the archived mixed Fresh50 run: CoR 25/50, TGAR v1.1.3 29/50, and CFP 27/50. This page is separate from the current CWQ-only cohort. It uses saved predictions and the historical failure-audit artifacts; it does not rerun inference.

The [Fresh50 Offline Replay](http://localhost:8765/web/fresh50-replay.html) page compares the deterministic S0/S1 selector replay and inventories the 14 upstream misses. It is local-only and does not run inference or graph queries. See [`offline-replay/README.md`](offline-replay/README.md) for exact replay and test commands.

The normalized data and source hashes are in `data/fresh50_archive_bundle.json`; rebuild them from the preserved legacy checkout with:

```sh
python3 research/cwq50-relational-execution/data/build_fresh50_archive_bundle.py \
  --legacy-root ../Chain-of-Relations
```

See [`reports/FRESH50_ARCHIVED_ANALYSIS.md`](reports/FRESH50_ARCHIVED_ANALYSIS.md) for the evidence summary and causal limits.

## Main files

- `PROTOCOL.md` — cohort, exposure, evidence and review rules.
- `data/cohort_manifest.csv` and `data/cohort_manifest.sha256` — immutable 50-question freeze.
- `data/source_audit.md` — source provenance and limitations.
- `data/review_bundle.json` — exact cohort questions/gold with explicit missing predictions.
- `reports/baseline_inventory.md` — historical result coverage checked for exact IDs.
- `reports/diagnostic_summary.md` — denominators and current missingness.
- `reports/BOOTSTRAP_DECISION.md` — readiness decision and next owner action.
- `reports/BASELINE_01_ENVIRONMENT_AND_COHORT.md` — branch, source, configuration and cohort audit.
- `reports/BASELINE_01_REUSE_AUDIT.csv` and `reports/BASELINE_01_COVERAGE.md` — exact-ID result reuse and 50-row coverage.
- `reports/BASELINE_01_TRACE_CONTRACT.md` and `reports/BASELINE_01_TRACE_FIXTURE_REPORT.md` — legacy trace audit and offline fixture status.
- `diagnostics/trace_contract.py` and `tests/test_trace_contract.py` — offline `cwq50.trace.v1` recorder and synthetic evidence-contract fixtures; not runtime integration.
- `relational/` and `tests/test_relational_executor.py` — fake-backend typed plan and binding-row executor prototype with deterministic lineage and fail-closed completeness.
- `snapshots/iter41_checkpoint_a/` — hash-verified historical method-source reference, without cohort or run output data.
- `reports/BASELINE_01_LIVE_RUN_APPROVAL_REQUEST.md` — finite-run prerequisites; `NOT_AUTHORIZED` / `BUDGET_UNDETERMINED`.
- `reports/BASELINE_01_SITE_STATUS.md` and `reports/BASELINE_01_DECISION.md` — review-site status and phase decision.
- `reports/BASELINE_01_QUESTION_TEXT_ANALYSIS.md` — offline question wording scan and per-question inventory.
- `reports/FRESH50_ARCHIVED_ANALYSIS.md` — reused Fresh50 scores, causal findings and evidence limits.
- `reports/FRESH50_IMPROVEMENT_ANALYSIS.md` — deeper case-level analysis and an evidence-ranked improvement plan.
- `reports/BASELINE_01_IGNORED_ARTIFACTS.md` — ignored historical evidence paths and generated local artifacts.
- `web/` — static CWQ-50 review site, archived Fresh50 case viewer and offline smoke test.

## Rebuild and verify the freeze

`data/freeze_cohort.py` requires the preserved legacy checkout's local CWQ training projection and the two cited audit artifacts. It will refuse to overwrite a different frozen manifest. For example:

```sh
python3 research/cwq50-relational-execution/data/freeze_cohort.py \
  --legacy-root ../Chain-of-Relations \
  --output-dir research/cwq50-relational-execution/data
python3 research/cwq50-relational-execution/data/build_review_bundle.py
python3 research/cwq50-relational-execution/data/build_baseline_audit.py
python3 research/cwq50-relational-execution/data/preflight_inference_inputs.py
```

The ignored training projection is not copied into this phase. The frozen manifest and its source hashes preserve the exact selected records.

## Smoke test

```sh
node --test research/cwq50-relational-execution/web/smoke_test.mjs
```

The test covers an empty state, frozen 50-row bundle validation, method/correctness/category/confidence/completeness filters, raw trace-event mapping, annotation exports and paired-denominator accounting. Its paired-score fixture is labeled `DEMO ONLY` in the test file and is never loaded by the website. The trace checks validate the review UI contract only; they do not substitute for runtime graph fixtures.

Run the offline trace recorder contract fixtures from the repository root:

```sh
PYTHONPATH=research/cwq50-relational-execution python3 -m unittest discover \
  -s research/cwq50-relational-execution/tests -p 'test_trace_contract.py' -v
```

These tests verify synthetic evidence capture, not actual CoR/TGAR runtime integration or prediction parity.

## Typed relational executor prototype

The separate `relational` package provides a small immutable plan (`RelationAtom`, `And`, `Or`), typed URI/literal bindings, and a deterministic executor that only calls an injected adapter. An adapter receives a relation atom and stable query ID, then returns typed rows and an explicit completeness state. It does not construct SPARQL, contact Freebase, or call a model.

The executor performs natural joins on shared variable names, retaining only rows whose typed values match. OR arms use set-union semantics over complete binding rows and combine source lineage for duplicates. Each query, row, branch and merge has stable IDs; emitted answers retain source query/row evidence. Partial, failed, missing, timed-out, unknown or truncated work may retain observed rows for diagnosis, but it cannot emit terminal answers. URI and literal answers stay typed; only URI answers appear in `emitted_ids`.

This prototype is not wired into CoR/TGAR and does not yet emit the complete `cwq50.trace.v1` event envelope. Its merge events are useful executor evidence, not a claim that the production trace contract or method integration is complete.

Run the complete offline phase suite from this directory:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:. \
  python3 -m unittest discover -s tests -q
```

The suite covers the pinned-method fixtures and the fake-backend executor fixtures. It does not run model inference, graph queries, scoring, or browser rendering.

## Pinned method parity fixtures

From the phase directory, run:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=snapshots/iter41_checkpoint_a/source:.   python3 -m unittest discover -s tests -v
```

The fixture harness uses the pinned CoR and TGAR source, fake graph and model
responses, and a fixed TGAR branch decision. It exercises the query, merge and
method return observations in `diagnostics/i41_runtime.py`. The projected query
rows and candidate lists retain their original scope. The one-case harness also validates gold-free inputs and emits a JSONL result with a linked trace event. Physical request accounting and shared-variable binding evidence remain open.
