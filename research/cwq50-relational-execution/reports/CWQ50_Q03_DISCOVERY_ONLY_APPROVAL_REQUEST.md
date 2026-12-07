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
| Endpoint spend | `UNKNOWN`; require an explicit numeric maximum cost per attempt and total discovery spend, or independently verified zero-cost quota evidence before submission |
| Maximum spend formula | At most `min(4 × approved maximum cost per attempt, approved policy total-spend cap)`; the numeric values remain `UNKNOWN` |
| Evidence | Durable absolute JSONL request ledger; durable raw response captures and hashes; endpoint, graph, scheduler, snapshot, source, completeness, and SSH binding metadata |
| Stop conditions | Any changed job/host/known-host pin, policy mismatch, redirect, retry, timeout, cap, missing capture/provenance, incomplete/truncated response, or verifier failure stops discovery; no continuation query |

If any response contains 100 rows, treat discovery as truncated and stop. Do not issue a second page. The endpoint completeness guarantee still needs independent evidence even when fewer than 100 rows are returned.

The production dispatch approval must be stage scoped: `phase_name=discovery`, `phase_attempt_cap=4`, and `LiveDispatchApproval.max_physical_attempts=4`. It must bind the Q03 run ID, current config/policy hashes, exact endpoint, previous checkpoint hash, absolute ledger/capture paths, approval reference, and authenticated stage-authorization evidence. The broader run policy may describe later stages, but this approval cannot authorize more than four discovery requests. A later paired-execution stage requires its own separate approval.

## Remaining prerequisites — do not submit yet

1. Recheck `qstat` immediately before dispatch and preserve the current job ID/state/compute-node output with a timestamp. The owner-reported values are recorded; a stale job route must not be reused.
2. Supply a dedicated SSH `known_hosts` path and independently reviewed SHA-256 pin for the login host; identify the secret-free SSH authentication source. Confirm NSCC permits the login-node-to-compute-node HTTP forwarding leg.
3. Identify the Freebase snapshot ID/hash, source provenance, and endpoint consistency semantics. The smoke triple and scheduler allocation do not supply these.
4. Supply verifiable endpoint-completeness evidence. The capture manifest verifier requires it; a result below `LIMIT 100` does not prove the endpoint is complete.
5. Supply endpoint quota/pricing evidence and choose a finite numeric maximum cost per attempt and total discovery spend, or provide evidence for a zero-cost quota. No $0 endpoint assumption is made.
6. Approve absolute ledger and response-capture paths with suitable permissions and retention.
7. Provide trusted verifier implementations/keys for the owner permit, checkpoint-bound discovery-stage permit, SSH route/capture, snapshot/completeness provenance, and source evidence. Hashes alone are integrity checks, not trust roots.
8. Install and review an operator adapter that supplies the trusted verifiers/approval objects and invokes the staged discovery API. The repository CLI currently exposes only offline `preflight`, `init`, and `status`; there is no live `discover` command.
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

**Exact executable discovery command: unavailable.** The current repository has no live `discover` CLI/operator-verifier adapter, and the SSH key pin, quota/spend, snapshot/completeness evidence, and approval are missing. Do not call the Python stage API through an ad hoc script to bypass those gates. Once the adapter and prerequisites are reviewed, record its exact invocation and code hash here before submitting the separate discovery approval.

## Decision

The staged orchestrator is pinned to the owner-reported compute node `x1002c1s4b0n0`, uses that exact endpoint through a matching managed-tunnel binding, and now issues all discovery queries against the named Freebase graph. It is structurally ready for a four-request discovery-only authorization boundary. It is **not ready to dispatch**: live command integration, trusted provenance/verifiers, and a numeric endpoint-spend limit remain unresolved.
