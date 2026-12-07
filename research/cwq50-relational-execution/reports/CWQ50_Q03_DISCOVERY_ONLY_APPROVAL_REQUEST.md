# Q03 Discovery-Only Approval Request

**Status: `PREPARED_NOT_SUBMITTED`; dispatch is blocked.** This is a request specification, not authorization. It does not authorize the paired execution experiment.

## Scheduler and endpoint record

The owner reports the current PBS scheduler record as:

| Field | Reported value |
|---|---|
| PBS job | `26423883.pbs101` |
| State | `R` |
| Compute node | `x1002c1s4b0n0` |
| Resources | 16 CPUs, 256 GB RAM |
| Logical SPARQL endpoint | `http://x1002c1s4b0n0:8890/sparql` |
| Mac local-forward endpoint | `http://127.0.0.1:18890/sparql` |
| Named graph | `http://freebase.com` |

The previous separately approved one-request smoke query returned HTTP 200 and one row. It proves connectivity for that reported route only. It does not authenticate a graph snapshot, source provenance, completeness guarantee, zero-cost quota, forwarding policy, or permission for another request.

The pilot config pins `scheduler_observation.compute_host`, endpoint hostname, SSH `remote_host`, port, and loopback route to these reported values. `Q03RunJournal.initialize`, the orchestrator's offline preflight, and `run_q03_discovery_stage` reject a mismatch. The production client independently requires the policy endpoint and its managed SSH binding to agree. Recheck the PBS job immediately before any future dispatch; the static report is not a guarantee that the job will remain running.

The discovery query builder now scopes all four queries to `GRAPH <http://freebase.com>`. It issues two directional predicate searches per topic entity, with `SELECT DISTINCT ?relation` and `LIMIT 100`.

## Smallest proposed discovery authorization

| Scope | Requested limit |
|---|---|
| Question | Frozen Q03 only; gold-free input SHA-256 `2fac423eb00d8a738bd4abefdfcd5f74fb6fbc9010dbeca0438d9234c378d6c2` |
| Stage | Relation discovery only; no semantic model, plan execution, control arm, or treatment arm |
| Exact endpoint/host | `http://x1002c1s4b0n0:8890/sparql`; hostname `x1002c1s4b0n0`; exact allowlist contains only that URL |
| Named graph | `http://freebase.com` |
| SSH route | `anh010@aspire2antu.nscc.sg:22` to `x1002c1s4b0n0:8890`; local bind `127.0.0.1:18890` only |
| Physical attempts | **4 maximum**, exactly the four configured topic/direction queries; zero retries; every reservation consumes the cap |
| Rows and bytes | 100 rows and 1,000,000 response bytes per response; 262,144 query bytes maximum |
| Timeouts | 30 seconds per request; 300 seconds total policy wall time; concurrency 1 |
| Model | Provider `NONE`; 0 requests, 0 input/output tokens, $0 model spend |
| NSCC allocation exposure | Current reported PBS job reserves up to 1,920 SU (16 CPUs × 120h × 1 SU/CPU-hour); the 300s discovery window is at most 1.333 allocated CPU-hours/SU if all 16 CPUs are charged |
| Monetary cost | `UNKNOWN`; no per-SPARQL tariff is established. Confirm the current project balance, allocation category and whether the existing job reservation is the approved finite envelope; do not claim zero cost |
| Evidence | Durable absolute JSONL request ledger; durable raw response captures and hashes; endpoint, graph, scheduler, snapshot, source, completeness, and SSH binding metadata |
| Stop conditions | Any changed job/host/known-host pin, policy mismatch, redirect, retry, timeout, cap, missing capture/provenance, incomplete/truncated response, or verifier failure stops discovery; no continuation query |

If any response contains 100 rows, treat discovery as truncated and stop. Do not issue a second page. The endpoint completeness guarantee still needs independent evidence even when fewer than 100 rows are returned.

The production dispatch approval must be stage scoped: `phase_name=discovery`, `phase_attempt_cap=4`, and `LiveDispatchApproval.max_physical_attempts=4`. It must bind the Q03 run ID, current config/policy hashes, exact endpoint, previous checkpoint hash, absolute ledger/capture paths, approval reference, and authenticated stage-authorization evidence. The broader run policy may describe later stages, but this approval cannot authorize more than four discovery requests. A later paired-execution stage requires its own separate approval.

## Remaining prerequisites — do not submit yet

1. Recheck `qstat` immediately before dispatch and preserve the current job ID/state/compute-node output with a timestamp. The owner-reported values are recorded; a stale job route must not be reused.
2. Supply a dedicated SSH `known_hosts` path and independently reviewed SHA-256 pin for the login host; identify the secret-free SSH authentication source. Confirm NSCC permits the login-node-to-compute-node HTTP forwarding leg.
3. Identify the Freebase snapshot ID/hash, source provenance, and endpoint consistency semantics. The smoke triple and scheduler allocation do not supply these.
4. Supply verifiable endpoint-completeness evidence. The capture manifest verifier requires it; a result below `LIMIT 100` does not prove the endpoint is complete.
5. Supply current allocation/quota and applicable project pricing evidence. The self-hosted SPARQL service has no established per-query tariff. Owner-reported current job scope implies up to 1,920 SU reserved for 16 CPUs × 120 hours; the proposed 300-second discovery window is at most 1.333 allocated CPU-hours/SU if all 16 CPUs are charged. This is part of the existing job allocation, not a per-query charge; USD/SGD cost category is still unknown. Do not label it zero-cost.
5a. The current live transport policy still expects USD budget caps and has no PBS/SU accounting mode. Do not divide 1.333 SU into per-query costs. Add an approved resource-budget adapter or provide a signed applicable monetary cap before dispatch.
6. Approve absolute ledger and response-capture paths with suitable permissions and retention.
7. Provide trusted verifier implementations/keys for the owner permit, checkpoint-bound discovery-stage permit, SSH route/capture, snapshot/completeness provenance, and source evidence. Hashes alone are integrity checks, not trust roots.
8. Provision and review a hash-pinned trust-provider module and an independently verified trust-root fingerprint. The provider must cryptographically verify a signed approval bundle against the exact run/config/policy/endpoint/checkpoint/attempt scope and verify captured evidence. No provider, root, or approval bundle is currently available.
9. Submit a separate explicit owner approval for the exact discovery-only limits above. Approval of discovery will not authorize model selection or either relational execution arm.

## Safe commands available now

From the research subdirectory, this offline preflight checks the frozen Q03 input and the endpoint/graph/SSH-route binding. It makes no request:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator preflight \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl
```

Immediately before a later approval review, the owner can recheck scheduler routing on the NSCC login node with:

```sh
JOB_ID=26423883.pbs101
qstat -f "$JOB_ID" | awk -F ' = ' '/job_state|exec_host/ { print }'
```

Compare the reported job state and compute host with the pinned config. Do not issue `curl` or another SPARQL query as part of this check.

The repository now includes offline `dry-run` and `policy-preview` commands and a separately gated `discover` command. The current template deliberately fails closed, so **live dispatch is not ready**. Once evidence is supplied, the final command shape is:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator discover \
  --config reports/CWQ50_Q03_PILOT_CONFIG.owner.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --dataset-manifest /absolute/path/to/virtuoso-manifest.json \
  --run-dir /absolute/path/to/q03-run-directory \
  --run-id '<run-id-from-policy-preview>' \
  --approval-bundle /absolute/path/to/signed-q03-discovery-approval.json
```

Do not run this command until the NSCC forwarding route, host-key pin, dataset/snapshot and completeness evidence, cost/resource envelope, reviewed trust provider/root, final policy/run/checkpoint hashes, and separate owner approval are all verified. It starts its own managed tunnel and does not depend on a manually open Mac tunnel. It stops after candidate capture; it cannot authorize a plan or paired execution.

## Decision

The staged orchestrator pins the owner-reported node `x1002c1s4b0n0`, endpoint, graph, job ID, dataset-manifest digest, and tunnel. It rechecks PBS before every request. The CLI integration exists, but it is **not ready to dispatch**: the live route is owner-reported, dataset hashes/consistency and completeness are missing, trust materials and a signed approval are absent, and the current job's applicable monetary budget is unknown. See [PBS-hosted readiness](CWQ50_Q03_PBS_JOB_HOSTED_READINESS.md) for exact owner checks and manifest commands.
