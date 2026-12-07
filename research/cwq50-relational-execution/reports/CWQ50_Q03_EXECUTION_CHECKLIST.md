# CWQ-50 Q03 Staged Execution Checklist

**Status: `PARTIALLY_PREPARED`; live dispatch remains blocked and unauthorized.** This checklist describes the staged local runner, records the owner-reported connectivity result at its proper evidence level, and identifies the exact prerequisites for a later one-question pilot. It does not authorize a SPARQL request.

## Current evidence

- Frozen CWQ-50 manifest SHA-256: `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`.
- Gold-free 50-question projection SHA-256: `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba`.
- Q03 input SHA-256: `2fac423eb00d8a738bd4abefdfcd5f74fb6fbc9010dbeca0438d9234c378d6c2`.
- The owner reports current PBS scheduler status `R` for job `26423883.pbs101`, on `x1002c1s4b0n0`, with 16 CPUs and 256 GB RAM. The endpoint route is `http://x1002c1s4b0n0:8890/sparql`; the reported Mac tunnel endpoint is `http://127.0.0.1:18890/sparql`; the requested named graph is `http://freebase.com`. These values are recorded as the current owner-provided scheduler observation, not as an independent task-environment query.
- The earlier separately approved smoke query returned HTTP 200 and one valid row for the named graph through the Mac tunnel. This is connectivity evidence only. The task runner did not capture that response, so it is not trusted relation-discovery evidence, a snapshot identity, Q03 execution, or a benchmark result.
- No genuine Q03 relation candidate artifact, reviewed semantic relation selection, or REAL_GROUNDED typed plan is present. Real grounded plans remain 0/50.
- The route now matches the reported job/compute host in the template and staged discovery checks. The known-host pin, SSH credential source, permission for the login-to-compute HTTP leg, graph snapshot/hash, source provenance, endpoint completeness guarantee, quota/cost, and approved spend ceiling remain `UNKNOWN`.

## Implemented stage sequence

| Stage | Current implementation | Required evidence/gate |
|---|---|---|
| Preflight | `evaluate_q03_stage_config`; CLI `preflight` | Exact frozen gold-free Q03 input and current config/policy hashes; reports missing gates without network |
| Initialize/resume | `Q03RunJournal.initialize`, `.status`; CLI `init` and `status` | New run directory is create-only; journal, config, input, and artifacts are hash-pinned; changed files or identity fail closed |
| Relation discovery | `run_q03_discovery_stage` Python API | Built-in production client, current exact endpoint/tunnel binding, named graph `http://freebase.com`, 4-query cap, complete captured responses, endpoint/snapshot provenance, independent capture and stage-authorization verifiers |
| Semantic review | `review_q03_selection` | Human-reviewed gold-free decision; every selected predicate and direction must be in captured candidates; review identity/evidence must be authenticated |
| Typed plan | `pin_q03_typed_plan` | Deterministic typed builder; only a fully verified selection may become `REAL_GROUNDED`; unsupported structures abstain |
| Paired execution | `execute_q03_paired_stage` | Same pinned plan and hash for the 4-attempt per-atom control and 2-attempt conjunction treatment; separate execution authorization; shared 6-attempt stage budget |
| Validation | `validate_q03_paired_execution` | Reconcile exact plan, typed answers, trace hashes, raw capture hashes, physical reservations/results, endpoint/tunnel metadata, completeness and caps |
| Scoring | `score_validated_q03_pair` | Only after clean validation; gold enters this downstream function and is not accessible to discovery, review, or plan generation; output is one-question-only |

The local journal is hash-chained for accidental tamper detection, not a source of authentication. Each live stage needs an independently implemented and configured trust verifier. A JSON field, self-declared `captured_runtime` origin, or matching hash alone cannot establish real evidence.

## Resume and accounting rules

- One run ID, exact config, Q03 input hash, policy, endpoint, and previous checkpoint are bound into each stage grant.
- Discovery has a maximum of 4 physical attempts. The paired execution stage has a maximum of 6, further split by policy into 4 control and 2 treatment attempts. Total maximum: 10. Retries: 0. Failed, timed-out, denied-after-reservation, and otherwise dispatched attempts consume budget.
- The durable write-ahead ledger reserves and fsyncs each request before the client opens the connection. Attempt and cost accounting is restored from the ledger after restart; a new grant for the same phase cannot reset its cap.
- After a process restart, a completed exact query may be reused only from its verified raw response capture when query hash, policy, response hash, and ledger records match. An unresolved reservation, missing capture, policy mismatch, or ambiguous attempt blocks the stage; it is not retried automatically.
- A failed or incomplete stage is terminal for that run. Do not edit its journal or reuse its run directory. Any changed endpoint/job/snapshot/config requires a new run and newly reviewed authorization.
- Discovery uses four root queries (two topics × two directions), each limited to 100 rows. Reaching the limit means truncated/incomplete discovery and must stop; no additional request is automatically issued.
- One shared paired plan is mandatory. A control/treatment plan mismatch, incomplete response, missing provenance, trace/ledger mismatch, answer mismatch, redirect, response cap, timeout, spend cap, or failed verifier prevents scoring.

## Proposed one-question ceilings (not approval)

| Control | Proposal |
|---|---:|
| Cohort | Frozen Q03 only; preserve the full ordered CWQ-50 cohort |
| Discovery attempts | 4 maximum |
| Per-atom control attempts | 4 maximum |
| Conjunction treatment attempts | 2 maximum |
| Total SPARQL attempts / retry allowance | 10 / 0 |
| Rows / response bytes / query bytes | 100 / 1,000,000 / 262,144 maximum |
| Per-request / total wall timeout | 30 / 300 seconds |
| Concurrency | 1 |
| Model requests / input tokens / output tokens | 0 / 0 / 0 |
| Model spend | $0 |
| Endpoint spend | `UNKNOWN`; blocked until a finite ceiling or independently documented zero-cost quota is verified |
| Authentication values in artifacts | Never; record only a secret-free credential-source reference |

The template's `$0` values are not evidence that the endpoint is free. No approval package is executable while endpoint cost/quota remains unknown.

## Discovery-only approval boundary

A separate proposal is recorded in [CWQ50_Q03_DISCOVERY_ONLY_APPROVAL_REQUEST.md](CWQ50_Q03_DISCOVERY_ONLY_APPROVAL_REQUEST.md). It is limited to the four directional root-candidate queries for Q03 and requests a **4 physical attempt** owner/stage cap, zero retries, no model calls, and no paired execution. The global policy hash remains pinned to the existing run; the dispatch approval itself now has to equal the discovery phase cap, so the broader 10-attempt policy cannot enlarge the discovery approval. The actual maximum spend remains `UNKNOWN` until endpoint pricing or verified zero-cost quota evidence is supplied.

## Offline commands available now

Run from `research/cwq50-relational-execution/`. These commands make no network requests and do not read gold answers:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator preflight \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl

RUN_DIR="$HOME/cwq50-runs/q03-review-001"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator init \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --run-id q03-review-001 \
  --run-dir "$RUN_DIR"

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator status \
  --run-dir "$RUN_DIR"
```

`preflight` currently returns blocked status (exit 2) because the template intentionally contains unknown values. `init` refuses to overwrite an existing run directory. `status` verifies journal and artifact hashes. There is no live `discover`, `execute`, or `score` CLI command, and no project-owned trusted-verifier provider. **Therefore an exact executable Q03 live command is unavailable. Do not construct a one-off script around the Python APIs to bypass the missing approval/trust integration.**

The recorded Mac tunnel setup command and its known-host requirements are in [the single-question pilot gate](CWQ50_SINGLE_QUESTION_PILOT_GATE.md). It was a route command only. Revalidate the current PBS job and compute host first; do not reuse the historical host by assumption, and do not probe the endpoint from this task environment.

## NSCC prerequisites before a live approval request

1. Recheck job `26423883.pbs101` and compute host `x1002c1s4b0n0` immediately before dispatch, plus the approved SSH login identity and separately reviewed dedicated `known_hosts` file/hash. Confirm NSCC permits the login-to-compute HTTP leg. The scheduler observation can become stale.
2. Exact endpoint/hostname allowlist for the current job, exact loopback tunnel mapping, and a policy hash recomputed from those values.
3. Graph snapshot ID/hash or an explicitly accepted consistency limitation, plus independently verifiable snapshot/source provenance and endpoint completeness evidence.
4. Secret-free SSH authentication-source reference; credential material stays outside config, source, ledger, traces, and captures.
5. Endpoint quota/pricing evidence, a finite maximum cost per request and total spend ceiling, or independently verified zero-cost quota evidence.
6. Owner-approved absolute paths for durable attempt ledger and raw response capture; storage permissions and retention reviewed.
7. Trusted verifier implementations/keys for owner authorization, stage authorization, endpoint/tunnel capture, snapshot/completeness provenance, and reviewed semantic selection. The verified Mac smoke transcript is not a capture-verifier input.
8. A complete real Q03 discovery artifact and authenticated human semantic review. If relation choice requires a model, the model/provider and request/token/spend budget need separate explicit approval; this pilot currently specifies zero model requests.
9. A separate explicit owner approval for the exact discovery stage, followed later by a separate approval bound to the pinned plan and exact paired-execution stage. Approval must include exact endpoint and host allowlists, run/config/policy/checkpoint hashes, attempt cap, response/time/spend limits, and stop conditions.
10. Implemented and reviewed operator integration to load the trusted approvals/verifiers and invoke the staged APIs. Until then there is no live command to approve.

## Approval package to prepare after blockers clear

The request should name only Q03 and include the exact gold-free input SHA-256 above; current endpoint and host allowlists; job and snapshot identity; SSH route/known-host pin; model/provider `NONE (0 requests)`; discovery cap 4; separate control/treatment caps 4/2; total cap 10; retries 0; rows 100; bytes 1,000,000; request timeout 30 seconds; total timeout 300 seconds; concurrency 1; endpoint spend ceiling or verified zero-cost evidence; durable ledger/capture paths; independent verifier identities; and stop conditions. It must say that discovery approval does not authorize paired execution and paired-execution approval does not authorize another question. No approval is requested or implied by this checklist.

## Professor-facing status

The research now has a locally resumable, hash-pinned stage architecture with durable request accounting and strict same-plan paired execution gates. The owner reports job `26423883.pbs101` running on `x1002c1s4b0n0`; the earlier approved smoke query established connectivity through that route only. The discovery builder now uses the named `http://freebase.com` graph. There is still no genuine Q03 relation selection, real grounded plan, Q03 answer, or CWQ accuracy comparison. The next milestone depends on snapshot/completeness and quota evidence, SSH policy/pins, trusted verification, and a separate four-request discovery approval; live dispatch is currently blocked.
