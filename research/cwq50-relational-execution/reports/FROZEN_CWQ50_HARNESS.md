# Frozen CWQ-50 gold-free and paired-run harness

## Purpose and state

`evaluation/cwq50_harness.py` prepares the data boundary for the paired per-atom versus conjunction experiment. It validates supplied artifacts and summarizes saved runs. It does not execute a scorer, call a model, call Freebase/SPARQL, or make network requests. The separate `evaluation/plan_generation.py` exposes a local builder interface that receives only the gold-free question ID, text, and topic entity IDs; no provider is implemented or invoked for the real cohort. For a score bundle, the harness hashes the supplied scorer artifact and config without executing them.

The exact manifest was recovered from the approved earlier research worktree at `research/cwq50-relational-execution/data/cohort_manifest.csv`. Its SHA-256 matches the frozen value `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`, and it contains 50 unique IDs in order. The manifest includes gold-answer ID/label columns, so it remains read-only and outside this checkout. The harness checks its exact bytes and extracts only `ordinal` and `question_id`; those other columns are not passed to the plan builder.

The approved archive contains a gold-free inference projection with hash `cb4b200dbaa87e456d3265165d84783f598d0f18bdca8a9f20f20e8a909d5f67`; its archived preflight verifies 50 ordered rows and no model or SPARQL calls. The active worktree contains the harness-schema projection `data/cwq50_gold_free_plan_inputs.jsonl`, SHA-256 `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba`. It is validated in the frozen order and contains only question text and topic entity IDs plus the schema and ID fields. The exact-ID reuse audit reports 0/50 eligible CoR and 0/50 TGAR predictions, and no eligible traces. The exact-ID scorer/configuration and paired relational-run outputs are missing. **No frozen-cohort experiment has been run.**

## Validation gates

The harness requires:

1. The exact frozen manifest bytes and 50 ordered unique question IDs.
2. One gold-free plan-input JSONL row per ID, in manifest order. Its exact row fields are `schema`, `question_id`, `question_text`, and `topic_entity_ids`; there is no field for gold, labels, predictions, or scorer output.
3. One typed `RelationalPlan` per question. Plans must be conjunctions of relation atoms, pass the repository schema parser, have matching canonical SHA-256 values, and bind a declared answer variable.
4. A pinned config binding the manifest, plan-input file, plan-set file, generation commit/config, common execution config, per-arm commits/configs, and scorer/config hashes.
5. One record per question for both per-atom control and conjunction treatment. Each record must use the same plan hash and pinned config, provide typed result rows, identify observed query-row IDs, and provide one logically reconstructed atom source per plan atom.
6. Full trace files whose raw-byte hashes match the run record, whose identities match the question, cohort, run and config, and which pass `cwq50.trace.v1` validation. Every result row ID and reconstructed provenance entry must occur in that trace.
7. Full per-run request-ledger files whose hashes match the run record and whose individual attempts reconcile with aggregate model requests, tokens, SPARQL attempts/dispatched calls, retries, query bytes, physical response rows and cost. Where a query trace carries transport evidence, its query hash, byte count and raw response-row count must match a ledger attempt.
8. If scores are supplied, the scorer artifact and scorer config files must hash to the paired config. The score bundle must name the exact control and treatment JSONL hashes it consumed and contain one score pair per question. The harness aggregates exact-match rate and macro precision, recall and F1 over all 50 IDs only when all 50 pairs are complete. It consumes numeric scores only; it never passes them to a plan generator.

Typed-answer parity compares every typed result binding and preserves row multiplicity. Logical-provenance parity compares typed RDF triple identities while ignoring observed query-row IDs, which differ by strategy. Each arm must independently link those logical identities to an observed query row and must mark triple IDs as reconstructed. Incomplete pairs remain visible and do not count as a complete parity pass.

## Artifact contract

All JSONL inputs use UTF-8 and one object per line. Per-arm run records reference `trace_path` and `accounting.request_ledger_path` relative to the directory containing that arm's JSONL file; paths may not escape that directory. Every trace and ledger is independently hash-checked.

The paired config and field-level schemas are enforced in `evaluation/cwq50_harness.py`. Execution records use `cwq50.paired-execution-record.v2`; `ranked_answer_ids` is either an explicit ordered entity-ID list or null. The relational executor writes null because executor row order is not evidence of a ranking.

The exact-ID scorer is `evaluation/cwq50_id_scorer.py`, pinned by `evaluation/cwq50_id_scorer_config.json`. It accepts canonical `m.*`/`g.*` IDs, `/m/` and `/g/` paths, `ns:` QNames, and `rdf.freebase.com/ns` IRIs. It trims outer whitespace, preserves case, deduplicates IDs, and rejects labels or unknown forms. Per-question exact match is normalized set equality; precision, recall, and F1 use set intersection and per-question denominators, then report macro averages across the fixed cohort. Both empty sets score exact/P/R/F1 as 1; exactly one empty scores all as 0. Hits@1 is computed only when an explicit ranking exists and gold is nonempty; otherwise it is null. The summary reports both per-method ranking denominators and a paired ranking denominator. This is a new scoring contract and is **not claimed compatible with the historical name/substring evaluator**.

The score bundle has schema `cwq50.paired-score-bundle.v2` and contains the frozen manifest hash, scorer and scorer-config hashes, hashes of both paired run JSONL inputs, and only `question_id`, `control`, and `treatment` metrics for each question. Each condition metric object contains `exact_match`, `precision`, `recall`, `f1`, and nullable `hits_at_1`. The harness does not execute the scorer; it verifies the supplied scorer files and binds the output to the exact run artifacts.

The offline paired producer is `evaluation/cwq50_runner.py`. It accepts the exact frozen manifest, verified gold-free plan inputs, a hash-pinned typed plan set, paired config, a new empty output directory, and an injected service marked `offline_mock_only`. It constructs `RelationalSparqlAdapter` around that mock, then runs the same plans with per-atom control and conjunction treatment. Its artifacts are always tagged `cwq50_synthetic_mock`, so they are not CWQ results. The finite attempt, retry, request-timeout, and total-wall-time limits are explicit arguments. The runner has no live transport or model-generation interface.

```python
from evaluation.cwq50_runner import OfflineRunBudget, run_offline_paired

run_offline_paired(
    manifest_path="/approved/archive/cohort_manifest.csv",
    plan_inputs_path="data/cwq50_gold_free_plan_inputs.jsonl",
    plan_set_path="/pinned/synthetic-or-approved-plans.jsonl",
    paired_config_path="/pinned/paired-config.json",
    output_dir="/new/empty/output-directory",
    service=mock_service,  # must set offline_mock_only = True
    run_budget=OfflineRunBudget(),
)
```

Score saved records separately with `python3 -m evaluation.cwq50_id_scorer --manifest ... --plans ... --control ... --treatment ... --config evaluation/cwq50_id_scorer_config.json --output ...`, then pass the score bundle and the exact scorer/config files to the harness. The test fixture demonstrates this interface with a synthetic 50-row cohort only.

## Invocation after prerequisites exist

From `research/cwq50-relational-execution`, select the verified manifest path and the supplied gold-free inputs, plans, configs, records, traces, ledgers, and optional pinned score bundle. Use a new output path:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_harness \
  --manifest /approved/archive/data/cohort_manifest.csv \
  --plan-inputs /path/to/cwq50-plan-inputs.jsonl \
  --plans /path/to/cwq50-typed-plans.jsonl \
  --config /path/to/cwq50-paired-config.json \
  --control /path/to/per-atom-runs.jsonl \
  --treatment /path/to/conjunction-runs.jsonl \
  --scorer-artifact /path/to/pinned-scorer.py \
  --scorer-config /path/to/pinned-scorer-config.json \
  --scores /path/to/pinned-scorer-output.json \
  --output /private/tmp/cwq50-paired-report.json
```

The command fails closed on a manifest or order mismatch, a missing/duplicate case, malformed plan, mismatched plan/config/commit hash, incomplete or invalid trace, detached provenance, missing request ledger, inconsistent accounting, or scorer mismatch. With `--scores`, the scorer files and hashes of both paired run JSONL files are mandatory. Omit `--scores` only for an execution-contract report; the output then records answer-quality scoring as not supplied.

This tool is not an approval for any live run. A future live experiment still needs a separate approved request with enforceable model, token, retry, physical SPARQL, timeout and spend ceilings, plus stop conditions. Current blockers are the absence of an actual typed-plan set/provider, eligible trace-and-ledger-complete CoR/TGAR reference artifacts, an approved exact-ID scorer/config, paired run artifacts, and enforceable live budgets. Prediction-only historical outputs do not meet the control-artifact contract because they lack completeness, provenance and physical request evidence. See `CWQ50_EVALUATION_READINESS.md` and `NSCC_CWQ50_EXECUTION_RUNBOOK.md` for the current evidence and missing values.
