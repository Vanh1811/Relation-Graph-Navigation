# NSCC CWQ-50 Execution Runbook

**State: preparation only. No live run is approved.** NSCC/Freebase is currently unavailable. All live settings below remain `UNKNOWN`; current allowed external request count is zero.

## Environment

- Research branch: `research/cwq50-relational-execution-2026-12-02`.
- Last verified starting commit: `22752bd61fecd94a8abec8d7363c8ddbb11ed848`.
- Local verification runtime: Python 3.11.5 and Node.js 23.1.0. NSCC runtime versions are **UNKNOWN** and must be recorded before a run.
- Repository direct dependencies are pinned in root `requirements.txt`. The offline harness itself makes no model, graph, scorer, or network calls. Do not install unpinned packages into the execution environment.
- The original frozen manifest is in the approved archival worktree, not copied into the active worktree because it contains gold answer ID/label columns. Verify it by exact SHA-256 before use. The plan-input file in this branch is gold-free.

## Required input artifacts

| Artifact | Current value or state |
|---|---|
| Frozen manifest | Archive path recorded in `CWQ50_EVALUATION_READINESS.md`; SHA-256 `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f` |
| Gold-free plan inputs | `data/cwq50_gold_free_plan_inputs.jsonl`; SHA-256 `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba` |
| Typed CWQ plan set | **MISSING**; no actual plans were generated |
| Semantic plan generator and config | **MISSING**; interface exists, provider does not |
| CoR/TGAR eligible frozen-cohort predictions and traces | **MISSING**, 0/50 each in the exact-ID audit |
| Paired control/treatment records, traces, and ledgers | **MISSING** |
| Exact-ID scorer and scorer config | **MISSING / UNKNOWN** |
| Paired execution config with pinned source/config hashes | **MISSING** |
| Model/provider/version and endpoint/KG snapshot | **UNKNOWN** |

Keep CoR and TGAR reference results separate from the relational per-atom control and conjunction treatment. The same generated plan-set file and hash must be supplied to both paired arms. A change in plan generation invalidates the execution-only comparison.

## Offline validation commands

Run from `research/cwq50-relational-execution` after setting `CWQ50_MANIFEST` to the approved archive manifest path:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 - "$CWQ50_MANIFEST" data/cwq50_gold_free_plan_inputs.jsonl <<'PY'
import sys
from evaluation.cwq50_harness import load_frozen_manifest, validate_plan_inputs

manifest_path, inputs_path = sys.argv[1:]
ids = load_frozen_manifest(manifest_path)
print({"questions": len(ids), "plan_inputs_sha256": validate_plan_inputs(inputs_path, ids)})
PY
```

The offline builder API is `evaluation.plan_generation.generate_typed_plan_set`. It requires a local builder plus generator commit, source SHA-256, and config SHA-256. It has no model-provider integration. No actual cohort plans or builder invocation are supplied by this runbook.

## Baseline and proposed-method commands

### CoR reference

The repository's generic command is `python -m chain_of_relations.run --method cor --dataset cwq`. **Do not use it for this cohort.** Its dataset loader parses the combined CWQ data, including gold/SPARQL fields, before filtering, and the stock runner has no enforceable per-request budget. A safe, frozen-cohort CoR wrapper command is **UNKNOWN / unavailable**.

### TGAR reference

The historical TGAR v1.1.3 source snapshot is available, but the current branch has no stock TGAR runner and the I41 run is not eligible for this cohort. A frozen-cohort TGAR command is **UNKNOWN / unavailable**.

### Relational control and conjunction treatment

The relational CoR integration accepts typed constraints in the application path, but there is no frozen-cohort runner that loads the gold-free inputs, invokes a pinned semantic planner, and enforces live budgets. Separate runnable control/treatment commands are **UNKNOWN / unavailable**. Once a safe runner exists, it must generate the plan set exactly once and give the same byte-identical plan set to both arms.

### Saved-artifact paired harness

This is the available offline comparison command after plans and saved run artifacts exist. It does not execute either method or the scorer:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 -m evaluation.cwq50_harness \
  --manifest "$CWQ50_MANIFEST" \
  --plan-inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --plans "$CWQ50_PLAN_SET" \
  --config "$CWQ50_PAIRED_CONFIG" \
  --control "$CWQ50_PER_ATOM_RECORDS" \
  --treatment "$CWQ50_CONJUNCTION_RECORDS" \
  --scorer-artifact "$CWQ50_SCORER" \
  --scorer-config "$CWQ50_SCORER_CONFIG" \
  --scores "$CWQ50_SCORE_BUNDLE" \
  --output "$CWQ50_REPORT"
```

Every value other than the verified input paths is presently missing. The scorer executable/command is **UNKNOWN**; the harness only validates scorer hashes and consumes a score bundle. Do not fabricate score rows or use the synthetic test scorer as a CWQ scorer.

## Live configuration and enforceable ceilings

These fields must be concrete and enforced by the live runner before an approval request. They are not inferred from synthetic request budgets.

| Setting | Value now | Required enforcement |
|---|---|---|
| Model provider / model version | **UNKNOWN** | Pin provider and model identifier; reject any other target |
| Freebase endpoint / KG snapshot | **UNKNOWN** | Pin endpoint and snapshot; reject redirects or unapproved hosts |
| Maximum model requests | **UNKNOWN** | Atomic pre-dispatch reservation and hard denial at cap |
| Maximum input tokens | **UNKNOWN** | Token meter before every model dispatch |
| Maximum output tokens | **UNKNOWN** | Provider-side output cap plus local ledger check |
| Maximum physical SPARQL attempts | **UNKNOWN** | Count every retry and batch child before dispatch; deny at cap |
| Maximum retries | **UNKNOWN** | Set in runner and transport; no hidden client retry |
| Per-request timeout | **UNKNOWN** | Set connect/read/overall timeout; timeout is incomplete |
| Maximum spend | **UNKNOWN** | Model pricing pinned and spend reserved before dispatch |
| Current external request allowance | **0** | No live calls are authorized |

Before proposing a live run, prepare the exact model, endpoint, dataset/manifest hash, max requests, input/output tokens, physical attempts, retries, timeout, spend, and stop conditions. Obtain separate explicit approval. Do not execute the run as part of preparing that request.

## Stop conditions and logs

Stop before dispatch on any manifest, question order, plan, or config hash mismatch; any gold/label/holdout field in generation inputs; missing or changed plan between arms; missing budget reservation; unknown endpoint; request/token/attempt/spend cap reached; unexpected host or redirect; retry beyond cap; timeout; incomplete endpoint response; trace or ledger mismatch; missing observed-row provenance; or incomplete 50-pair run. Preserve the failed attempt and mark its state; never retry past the cap or replace a failed case silently.

For each question and arm, retain the plan hash, source/config commits, execution config hash, trace, request-attempt ledger, completeness, typed outputs, physical response counts, and timing/cost fields. Keep scorer inputs and outputs separate from plan-generation inputs. Do not include gold, labels, predictions, scores, or holdout data in generator arguments or generation traces.

## Scoring and outputs

No scorer command is available until an exact-ID CWQ scorer and configuration are selected, reviewed, and hashed. The pinned scorer must define entity normalization and empty-answer behavior; do not treat the current project name/substring evaluator as approved by default. The paired harness then checks the score bundle against the exact paired-record hashes and requires all 50 pairs complete. Report CoR, TGAR, per-atom control, and conjunction treatment as distinct methods; do not pool Fresh50 or synthetic fixture scores.
