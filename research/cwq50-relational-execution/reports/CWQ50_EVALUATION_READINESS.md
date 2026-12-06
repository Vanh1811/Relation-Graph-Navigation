# CWQ-50 Evaluation Readiness

**Status: `CWQ50_BLOCKED`.** The frozen cohort inputs remain verified. This milestone adds a new exact-answer-ID scoring contract and an offline paired runner that emits harness-valid records through the production SPARQL adapter when given an injected mock. Those synthetic tests do not constitute CWQ results. Actual CWQ typed plans, eligible CoR/TGAR outputs, endpoint details, and enforceable live limits remain unavailable. No model, Freebase, or SPARQL request was made.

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
- The existing project scorer remains a historical name/substring evaluator. It is not compatible by assumption with the new contract. A new scorer and config are now available at [`evaluation/cwq50_id_scorer.py`](../evaluation/cwq50_id_scorer.py) (SHA-256 `1d8400a6c888121d7a6b66a3b66fccde739aa407b194a03d8dffb887669ff428`) and [`evaluation/cwq50_id_scorer_config.json`](../evaluation/cwq50_id_scorer_config.json) (SHA-256 `189f38c4106b11c2d5d6eab9ff8549364668177c846a65bfd732301579d5d175`). It normalizes only recognized Freebase ID forms, deduplicates answer sets, defines exact set match, macro per-question precision/recall/F1 and empty-set behavior, and computes Hits@1 only from an explicit ranking. No ranked output is inferred from executor row order. The contract must still be approved for actual CWQ reporting and pinned in a real paired config.

## Offline pipeline status

- The recovered projection validates through `evaluation.cwq50_harness.validate_plan_inputs` against the exact manifest hash and 50-ID order.
- [`evaluation/plan_generation.py`](../evaluation/plan_generation.py) exposes a typed builder interface whose only per-question argument is an immutable `GoldFreePlanInput(question_id, question_text, topic_entity_ids)`. It records the input, builder source/config, commit, and output-plan hashes. The module has no model, graph, network, or scorer integration. Synthetic tests verify deterministic serialization and reject gold-bearing input before invoking the builder.
- This interface narrows the builder's argument; it is not an operating-system sandbox. Any future builder source must be reviewed for hidden file reads or network calls and run behind separately enforced budgets. No real builder was invoked here.
- The new [`evaluation/relation_grounding.py`](../evaluation/relation_grounding.py) interface captures exact discovery query text and normalized JSON response bytes, validates their hashes, checks selected predicate membership and direction, and replays candidates offline. Its tests use mock artifacts only. The frozen cohort still has **0 real grounded plans**; artifact hashes provide integrity checks, not endpoint authentication.
- Typed numeric/date `Compare` operators add structural support for 17 reviewed questions. Coverage is now 31 representable, 15 unsupported, and 4 uncertain; this is not plan correctness or accuracy evidence. See the generated [question-level coverage report](CWQ50_REAL_PLANNING_COVERAGE.md) and [pilot readiness report](CWQ50_GROUNDING_PILOT_READINESS.md).
- No actual typed plans have been generated for the 50 questions. The synthetic test plans are test fixtures and are not CWQ plans or CWQ results. A semantic planner implementation and its pinned configuration are still missing.
- The offline producer is [`evaluation/cwq50_runner.py`](../evaluation/cwq50_runner.py). It validates the gold-free inputs and hash-pinned plans, runs per-atom and conjunction methods with identical plans, and uses the existing SPARQL renderer/parser with an explicitly marked mock service. It records retries as separate physical attempts and refuses nonempty output directories. This runner has no live plan-generation or transport call path and always marks outputs `cwq50_synthetic_mock`. A separate bounded HTTPS transport now exists for a future Q03 pilot; it is disabled by default, has no high-level pilot CLI, and remains blocked on endpoint, snapshot, quota, trust, and owner approval inputs.
- The paired harness now validates execution record v2, exact-ID score bundle v2, score hashes and common-ranking Hits@1 denominators. Synthetic end-to-end tests generated 50 pairs, forced and recorded a retry, scored a synthetic manifest, and passed the saved artifacts through `evaluation/cwq50_harness.py`. This validates artifact compatibility only; the generated scores are not CWQ evidence.
- Current branch code version at audit start: `003447b8acd26092b7597940553f3fa3df0394f5`. The cohort-specific generation, real typed plans, endpoint, and live execution limits have not been pinned.

## Offline checks

- Archived gold-free projection preflight: **PASS**, 50 rows, no model or SPARQL calls.
- Current gold-free projection: **PASS**, 50 rows, exact manifest order, schema and SHA-256 verified.
- Exact-ID scorer tests: normalization forms, case/label rejection, multi-answer set F1, empty sets, and explicit/absent ranking behavior passed.
- Offline paired runner tests: a 50-pair synthetic mock run passed the harness with request-ledger reconciliation, full traces, provenance checks, exact-ID scoring, and one forced retry; unmarked services, nonempty output directories, and exhausted request budgets fail closed. These tests use synthetic cohorts and scores only.
- Available offline Python suite: **301/301 PASS** using `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest discover -s tests -p 'test_[!i]*.py' -q`. This includes the mock relation-grounding and typed comparison regressions. The pre-existing I41 runtime test remains excluded because its pinned `chain_of_relations.diagnostics.sparql_meter` module is absent.
- Browser smoke suite: **85/85 PASS** using `node --test web/*_smoke_test.mjs`.
- Readiness-page relative links: **3/3 resolve**; `git diff --check`: **PASS**.

## Missing prerequisites and blockers

1. A reviewed, deterministic semantic planner and 50 typed plans, generated from the gold-free projection, are not available. The plan-generation interface is present, but no provider is implemented or invoked.
2. No eligible exact-cohort CoR or TGAR predictions/configurations/traces/request ledgers were recovered. The I41 artifacts are from a different cohort.
3. The new exact-ID scorer/config is implemented and tested but is not yet approved or pinned in a cohort run config. Historical scorer compatibility is explicitly not claimed.
4. No cohort-specific paired config or control/treatment execution records, traces, or ledgers exist.
5. Model provider, Freebase endpoint/snapshot, endpoint quota/pricing, and the trust roots are **UNKNOWN**. The offline runner enforces finite mock budgets. The new Q03 transport enforces exact endpoint/host, bounded DNS/socket deadlines, fixed attempt/retry/response limits, durable pre-dispatch accounting, and capture, but no approved target or Q03 live orchestration exists. Production construction requires an independent authorization verifier; a reference string alone is rejected.
6. The original source JSONL is inaccessible for an independent hash check from this workspace. Its archived gold-free projection and recorded provenance do verify.

The runbook, a non-executable NSCC configuration template, and a prepared approval-request draft are in [`NSCC_CWQ50_EXECUTION_RUNBOOK.md`](NSCC_CWQ50_EXECUTION_RUNBOOK.md), [`NSCC_CWQ50_EXECUTION_CONFIG.template.json`](NSCC_CWQ50_EXECUTION_CONFIG.template.json), and [`CWQ50_LIVE_RUN_APPROVAL_REQUEST.md`](CWQ50_LIVE_RUN_APPROVAL_REQUEST.md). The draft marks unresolved model, endpoint, attempt, and cost values `UNKNOWN` and is not ready for approval. Until actual plans/baselines and enforceable live limits exist, status remains **`CWQ50_BLOCKED`**. Separate explicit approval is still required before any paid model, live Freebase, or live SPARQL request.

The earlier three-question/144-attempt pilot is superseded. The current Q03 proposal is capped at 10 attempts, zero retries, 100 rows and 1 MB per response, 256 KiB per query, 30 seconds per request, and 300 seconds total. It is not dispatchable: endpoint/host/snapshot, auth source, quota/spend evidence, trusted capture, selection and authorization verifiers, evidence paths, and owner approval remain `UNKNOWN`. See the [Q03 pilot gate](CWQ50_SINGLE_QUESTION_PILOT_GATE.md); its preflight command is read-only.
