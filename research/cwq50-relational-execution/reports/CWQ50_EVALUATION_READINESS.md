# CWQ-50 Evaluation Readiness

**Status: `CWQ50_BLOCKED`.** The exact frozen cohort and a gold-free plan-input file are verified. The current repository has no typed plans for the cohort, eligible CoR/TGAR result artifacts, approved CWQ scoring configuration, or enforceable live request and spend limits. No model, Freebase, or SPARQL request was made.

## Frozen cohort and recovered inputs

| Artifact | State | Fingerprint / evidence |
|---|---|---|
| Frozen manifest | Verified, read-only in the approved archive | SHA-256 `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`; 50 unique IDs in ordinal order |
| Manifest source | Approved archive only | `/Users/vietanh/Desktop/fyp/Chain-of-Relations-cwq50-relational-execution/research/cwq50-relational-execution/data/cohort_manifest.csv` |
| Archived gold-free inference projection | Verified by its archived preflight | SHA-256 `cb4b200dbaa87e456d3265165d84783f598d0f18bdca8a9f20f20e8a909d5f67`; 50 IDs/order and question text match the frozen manifest; CWQ train split; questions and topic entity IDs/names only |
| Current plan-input projection | Verified against the frozen manifest | [`data/cwq50_gold_free_plan_inputs.jsonl`](../data/cwq50_gold_free_plan_inputs.jsonl), SHA-256 `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba`; 50 rows in exact order |

The manifest contains `gold_answer_ids` and `gold_answer_labels` columns. It remains outside this worktree and was read only for its frozen fingerprint and ordered IDs. The projection used by plan generation contains exactly `schema`, `question_id`, `question_text`, and `topic_entity_ids`; no answers, labels, predictions, scores, or holdout rows are copied into it.

The archive records source `data/interim/cwq_train.jsonl` SHA-256 `67c8779e7e25b1284bd91e3ac66f9b887c08670c3c425f6181c5fc4e48016198`. Direct access to that legacy source file returned macOS `PermissionError`, so its bytes could not be independently rehashed from this workspace. The archived projection generator records this source fingerprint and validates question-text identity against the manifest; the archived gold-free preflight passed. This is a provenance limitation, not a cohort substitution.

## Baseline and scorer inventory

- The exact-ID reuse audit covers 50 questions for each method: **CoR eligible predictions 0/50; TGAR eligible predictions 0/50; eligible traces 0/50**. The 50-row exposure inventory is not a prediction or score. Historical Fresh50 and mixed CWQ/GrailQA runs remain excluded.
- A historical Iteration 41 source snapshot is available at `snapshots/iter41_checkpoint_a/` in the approved archive. Its `source_manifest.json` SHA-256 is `4e48ac04d68a1712e579948631375e1f60f1c02b12343285f701445d3f0790e2`; it pins 108 source files and identifies CoR and TGAR v1.1.3. Selected source hashes are CoR `agent.py` `2dc2ae3aedb148d792cd26a877b0ec88550406db91235fc55c55cdfba81c973c`, TGAR `agent.py` `a08ea8bff8b30dab4df433914469567518b6d36022d48bbc7e37c65c07e47617`, and TGAR `router.py` `e25b16fc7d8e5d91caf7c5ed4684525454237d416a1eece5145b1946dccf8a7e`.
- The historical I41 run-config fingerprint is `15fa5a44328a8f795e0b1bb76a378626c33d6d270a17e7041d63a94ac68a4a6a`. That run used a 40-question mixed CWQ/GrailQA development cohort; the snapshot has no eligible predictions, traces, scores, or request ledgers for this frozen 50. It is provenance for historical source only, not a reusable CWQ-50 baseline.
- Project evaluator sources are present: `chain_of_relations/eval/accuracy.py` SHA-256 `3bb6513a521c656511f57486bcf09915d2ba9f760f4293da8b8f12888af8cb20` and `chain_of_relations/eval/eval.py` SHA-256 `2eb87f898acb463985435633cccd71515eb6d1294661247db6741b4f410e8b86`. The existing baseline audit describes name normalization and substring-based project scoring; an approved exact-ID CWQ scorer and frozen scorer configuration are **missing**. No score bundle exists.

## Offline pipeline status

- The recovered projection validates through `evaluation.cwq50_harness.validate_plan_inputs` against the exact manifest hash and 50-ID order.
- [`evaluation/plan_generation.py`](../evaluation/plan_generation.py) exposes a typed builder interface whose only per-question argument is an immutable `GoldFreePlanInput(question_id, question_text, topic_entity_ids)`. It records the input, builder source/config, commit, and output-plan hashes. The module has no model, graph, network, or scorer integration. Synthetic tests verify deterministic serialization and reject gold-bearing input before invoking the builder.
- This interface narrows the builder's argument; it is not an operating-system sandbox. Any future builder source must be reviewed for hidden file reads or network calls and run behind separately enforced budgets. No real builder was invoked here.
- No actual typed plans have been generated for the 50 questions. The synthetic test plans are test fixtures and are not CWQ plans or CWQ results. A semantic planner implementation and its pinned configuration are still missing.
- The paired harness requires one exact plan set for both the per-atom control and conjunction-pushdown treatment. It checks plan hashes, complete traces, observed-row provenance, physical request ledgers, and paired configuration hashes. An incomplete pair produces a zero scoring denominator. CoR and TGAR remain separate reference baselines and are not substitutes for the paired control.
- Current branch code version at audit start: `22752bd61fecd94a8abec8d7363c8ddbb11ed848`. The cohort-specific generation, executor, scorer, and budget configurations have not been pinned in a run config.

## Offline checks

- Archived gold-free projection preflight: **PASS**, 50 rows, no model or SPARQL calls.
- Current gold-free projection: **PASS**, 50 rows, exact manifest order, schema and SHA-256 verified.
- Focused harness and planner-interface tests: **13/13 PASS**. These use synthetic manifests, plans, traces, ledgers, and scores; none is a CWQ score.
- Available offline Python suite: **254/254 PASS** using `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest discover -s tests -p 'test_[!i]*.py' -q`. The pre-existing I41 runtime test remains excluded because its pinned `chain_of_relations.diagnostics.sparql_meter` module is absent.
- Browser smoke suite: **85/85 PASS** using `node --test web/*_smoke_test.mjs`.
- Readiness-page relative links: **3/3 resolve**; `git diff --check`: **PASS**.

## Missing prerequisites and blockers

1. A reviewed, deterministic semantic planner and 50 typed plans, generated from the gold-free projection, are not available. The plan-generation interface is present, but no provider is implemented or invoked.
2. No eligible exact-cohort CoR or TGAR predictions/configurations/traces/request ledgers were recovered. The I41 artifacts are from a different cohort.
3. No approved exact-ID CWQ scorer/configuration has been selected and pinned; the available project evaluator is not established as the frozen scoring contract.
4. No cohort-specific paired config or control/treatment execution records, traces, or ledgers exist.
5. Live model/provider/version, Freebase endpoint/snapshot, request/token/physical-attempt ceilings, retry cap, timeout, and maximum spend are **UNKNOWN**. The existing request budget is tested with offline injected transports; live retry/redirect/timeout egress enforcement is not established.
6. The original source JSONL is inaccessible for an independent hash check from this workspace. Its archived gold-free projection and recorded provenance do verify.

The complete execution checklist is in [`NSCC_CWQ50_EXECUTION_RUNBOOK.md`](NSCC_CWQ50_EXECUTION_RUNBOOK.md). Until all non-live artifacts are pinned and live budgets are enforceable, the status remains **`CWQ50_BLOCKED`**. A separate explicit approval is required before any paid model, live Freebase, or live SPARQL requests.
