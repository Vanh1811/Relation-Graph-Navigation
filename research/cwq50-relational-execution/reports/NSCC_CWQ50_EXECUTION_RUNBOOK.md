# NSCC CWQ-50 Execution Runbook

**State: preparation only; `CWQ50_BLOCKED`.** No live model, Freebase, or SPARQL request is authorized. A bounded production SPARQL transport now exists, but it is disabled by default and the high-level Q03 live orchestrator/CLI is not implemented. The executable paired producer remains mock-only.

For the first one-question attempt, the Q03 gate in [`CWQ50_SINGLE_QUESTION_PILOT_GATE.md`](CWQ50_SINGLE_QUESTION_PILOT_GATE.md) supersedes the older full-cohort draft limits. Its config remains blocked and does not authorize dispatch.

Safe offline field preflight only:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_preflight \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json
```

## Environment and artifacts

- Branch: `research/cwq50-relational-execution-2026-12-02`.
- Frozen cohort manifest SHA-256: `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f` (50 CWQ train/development IDs, frozen order). It remains read-only in the approved archive because it includes answer IDs and labels.
- Gold-free inputs: `data/cwq50_gold_free_plan_inputs.jsonl`, SHA-256 `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba`.
- Actual typed plan set and semantic planner: **MISSING**.
- Eligible exact-cohort CoR/TGAR predictions with execution evidence: **MISSING**, 0/50 each. Fresh50 and mixed CWQ/GrailQA/I41 artifacts are excluded.
- Exact-ID scoring contract: `evaluation/cwq50_id_scorer.py` and `evaluation/cwq50_id_scorer_config.json`. It is a new contract, not a historical-scorer compatibility claim.
- NSCC Python/runtime versions, Freebase snapshot/provenance, SSH authentication source, endpoint quota/cost, and live transport behavior beyond one smoke query: **UNKNOWN**. Owner-reported connectivity was verified for job `26423883.pbs101` at internal endpoint `http://x1002c1s4b0n0:8890/sparql` through a Mac SSH tunnel at `127.0.0.1:18890`; it is job-scoped and is not snapshot or Q03 evidence.

The pinned plan-set file must be generated once from only the gold-free projection. The same file and plan hashes go to both per-atom control and conjunction treatment. CoR and TGAR remain separate reference baselines; they are not represented by these two arms.

## Reproduce the offline dry run

Run the test fixture from `research/cwq50-relational-execution`:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m unittest tests.test_cwq50_runner tests.test_cwq50_id_scorer -v
```

It constructs a synthetic 50-row cohort and typed plan set, runs both arms through `RelationalSparqlAdapter` with an injected deterministic mock, records a forced retry, generates an exact-ID score bundle, and proves that the saved artifacts pass `evaluation/cwq50_harness.py`. The fixture is not the frozen cohort and its outputs are never CWQ scores.

The runtime API is `evaluation.cwq50_runner.run_offline_paired`. It requires a service with `offline_mock_only = True` and an `execute(query, timeout_seconds=...)` method, validates the exact manifest, gold-free input, plan hashes, and paired config, and refuses to overwrite a nonempty output directory. It hard-bounds physical mock attempts, per-question/method attempts, retries, per-request timeout, and total wall time. It has no live transport constructor and no model-generation interface. Use only a reviewed mock fixture for offline runs.

## Saved artifact scoring and validation

After complete run artifacts are produced, invoke the exact-ID scorer. Gold is read only in this scoring step and is never passed into plan generation or execution:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 -m evaluation.cwq50_id_scorer \
  --manifest "$CWQ50_MANIFEST" \
  --plans "$CWQ50_PLAN_SET" \
  --control "$CWQ50_PER_ATOM_RECORDS" \
  --treatment "$CWQ50_CONJUNCTION_RECORDS" \
  --config evaluation/cwq50_id_scorer_config.json \
  --output "$CWQ50_SCORE_BUNDLE"
```

Then validate the saved pair and score bundle:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 -m evaluation.cwq50_harness \
  --manifest "$CWQ50_MANIFEST" \
  --plan-inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --plans "$CWQ50_PLAN_SET" \
  --config "$CWQ50_PAIRED_CONFIG" \
  --control "$CWQ50_PER_ATOM_RECORDS" \
  --treatment "$CWQ50_CONJUNCTION_RECORDS" \
  --scorer-artifact evaluation/cwq50_id_scorer.py \
  --scorer-config evaluation/cwq50_id_scorer_config.json \
  --scores "$CWQ50_SCORE_BUNDLE" \
  --output "$CWQ50_PAIRED_REPORT"
```

Both commands are offline artifact readers/writers. The scorer normalizes only explicit entity-ID forms; compares deduplicated answer-ID sets; reports per-question exact match and precision/recall/F1 with macro averages; defines both-empty as 1 and one-empty as 0; and computes Hits@1 only when an explicit ranking is present. Executor row order is not used as ranking. The harness requires record v2, all pairs complete before scoring, exact input and plan hashes, consistent per-attempt ledger/trace evidence, and exact scorer/config/run-file hashes.

## Proposed NSCC request profile (not yet executable)

`reports/NSCC_CWQ50_EXECUTION_CONFIG.template.json` and `reports/CWQ50_LIVE_RUN_APPROVAL_REQUEST.md` contain the draft. Proposed study scope is exactly two relational execution arms over the one frozen 50-ID cohort with pre-pinned plans, so model requests and model tokens are **0**. A provisional protective ceiling is **10,000 physical SPARQL attempts total**, **100 attempts per question/method**, **1 retry maximum per logical query**, **30 seconds per request**, and **6 hours total wall time**. Retries count toward both attempt ceilings. These are proposed limits only; no live wrapper currently enforces them.

The Q03 logical Freebase endpoint is observed for one PBS job, but the snapshot and authentication/host-key provenance, endpoint quota/price, and maximum spend remain **UNKNOWN**. Its transport enforces exact endpoint and hostname matching over verified HTTPS or through the explicit managed OpenSSH local-forward mode. Tunnel mode binds only to local loopback, verifies a pinned known-hosts store, and records the remote endpoint and tunnel binding. Both modes retain no redirects/proxies/hidden retries, Q03 attempt/retry/row/byte/time ceilings, pre-dispatch fsynced accounting, response capture, and spend gates. The high-level Q03 orchestrator is missing, so no live approval request or execution command is ready. Do not fill unknowns by assumption.

## Approval gate and stop conditions

Before any live request, the owner must supply the actual plan set and its hashes, exact endpoint/hostname allowlist, snapshot and provenance, secret-free authentication-source reference, endpoint quota/pricing, trusted capture/selection/authorization verifier roots, and a Q03 policy with enforceable cost/attempt ceilings. Then prepare the exact request count, spend maximum, dataset list, timeout, retry policy, durable ledger/capture paths, and stop procedure for **separate explicit approval**. This runbook itself grants no approval. The production transport tests inject fake HTTP responses and do not exercise live network access.

Stop before further dispatch on any cohort/order/hash mismatch, non-gold-free plan-generation input, plan difference between arms, unknown or changed endpoint, request/token/spend cap, timeout, retry past cap, incomplete response, malformed typed binding, trace/ledger mismatch, unobserved provenance ID, or missing result from either arm. Preserve failed attempts and mark the run incomplete. Do not inspect holdouts, alter the frozen cohort, pool Fresh50, or label synthetic output as CWQ evidence.
