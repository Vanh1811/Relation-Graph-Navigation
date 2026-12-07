# CWQ-50 Single-Question Pilot Gate

**Status: `PARTIALLY_PREPARED`. Live execution is blocked.** This document supersedes the earlier three-question/144-attempt proposal for the first pilot. Neither proposal grants permission to make a request.

## 1. Implemented and tested

- `evaluation/grounded_selection.py` accepts a strict `GoldFreePlanInput`, a hash-checked discovery artifact, and a serialized reviewed decision. It preserves the typed plan, variable bindings, URI/literal expectations, predicate IDs, directions, and discovery query references. It only accepts a typed relation conjunction, requires every topic entity and variable to connect, and rejects unsupported operators, absent question evidence, incomplete discovery, or predicates outside the captured selection candidates.
- Discovery artifacts are now v3 (grounded-plan records remain v2). Runtime discovery records carry the exact logical endpoint, source-provenance reference, transport-security mode, and (for tunneled HTTP) the pinned SSH tunnel-binding hash. The parser remains backward-compatible with v2 HTTPS discovery records.
- Discovery candidates must exactly match distinct IDs extracted from explicit SPARQL JSON relation/predicate binding fields; a predicate-like string elsewhere in a response body is not accepted as candidate evidence. The dedicated branch has no runnable legacy CoR relation-discovery agent: `integrations/cor_relational.py` compiles supplied `Relation` objects that are already selected. Its actual remote discovery/capture source is therefore still missing.
- There is no lexical predicate guesser. The selector abstains when a reviewed semantic decision is missing. A decision hash preserves the submitted evidence; it does not authenticate the reviewer.
- `REAL_GROUNDED` now requires independent trusted capture and selection verifiers. A `captured_runtime` string, candidate list, and self-consistent hashes alone return `UNGROUNDED`. Mock fixtures always remain `MOCK_GROUNDED`.
- `evaluation/gated_sparql_transport.py` supports two explicit production modes: verified HTTPS, and internal HTTP only through a managed SSH local-forward session. Tunnel mode pins the logical remote endpoint and exact host/port, connects the HTTP client only to `127.0.0.1`, requires an OpenSSH master created with `StrictHostKeyChecking=yes`, a hash-pinned known-hosts file, one SSH connection attempt, and `ExitOnForwardFailure=yes`, and records the tunnel binding hash. It does not disable TLS checks for HTTPS or permit direct non-TLS Internet endpoints. Production policy remains capped at 10 total SPARQL attempts (4 discovery, 4 control, 2 treatment), zero retries, 30 seconds per request including tunnel startup, 300 seconds total, 100 rows / 1 MB per response, and 256 KiB per query. The exact endpoint, Q03-scoped owner approval, policy hash, durable ledgers, and independent trust verifiers remain mandatory; dispatch is disabled by default.
- The owner permit is bound to Q03, one run ID, exact endpoint, total attempt cap, complete policy SHA-256, and absolute ledger/response-capture paths. A trusted verifier must independently validate approval evidence; a self-declared reference is insufficient. Before each request, an append-only file-locked ledger enforces total/per-phase attempts, retries, total spend, and wall time, then fsyncs a credential-free reservation before the HTTP connection opens.
- The transport captures bounded raw response bytes, hashes and safe response headers, the endpoint/status/redirect metadata, response rows, cost/latency, and channel-security evidence. HTTPS captures the TLS peer-certificate hash; tunnel captures bind the logical internal endpoint to the verified SSH route and local loopback connection. HTTP requests are not labeled TLS-protected. The row and byte caps are enforced before returning bindings; incomplete responses fail closed. Authentication values never enter the ledger or capture manifest.
- `transport_capture_manifest_verifier` binds discovery query/response hashes to the transport manifest and requires an independent trusted manifest verifier. `REAL_GROUNDED` still requires a separate trusted semantic-selection verifier. Mock and self-declared runtime manifests do not pass the real-evidence gate.
- `evaluation/cwq50_single_question_pilot.py` remains a mock-only paired executor. Its live preflight now also requires exact single-endpoint allowlisting, snapshot evidence, credential-source reference, quota and completeness evidence, finite spend limits, an authenticated capture manifest, reviewed selection, and a separate owner-authorization reference.
- `evaluation/cwq50_q03_orchestrator.py` now provides hash-bound local run journals and staged Python APIs for preflight, captured relation discovery, reviewed selection, pinned typed-plan creation, same-plan paired execution, trace/ledger validation, and downstream-only scoring. Discovery and execution require separate independently verified authorization objects, bound to the exact prior checkpoint and attempt cap. A durable transport ledger prevents a resumed process from resetting its physical-attempt budget and only replays a completed query when its captured response matches the exact query and policy. The command line exposes offline `preflight`, `init`, and `status` only. It does not provide a live `discover`, `execute`, or `score` command; project-owned trust verifiers and an operator approval adapter are still missing.
- The Q03 test path is: frozen gold-free input → mock candidate artifact → reviewed mock decision → typed shared-variable plan → per-atom control and conjunction treatment → trace and request-ledger hash/reconciliation checks → synthetic exact-ID scoring after execution. Both arms reuse the same plan hash. The result is explicitly `SYNTHETIC_MOCK_ONLY`.

### Offline commands

From `research/cwq50-relational-execution/`:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 -m unittest tests.test_grounded_selection tests.test_relation_grounding -v

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 -m unittest tests.test_gated_sparql_transport tests.test_cwq50_q03_preflight -v

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 -m evaluation.cwq50_q03_preflight \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
python3 -m unittest discover -s tests -p 'test_[!i]*.py' -q

node --test web/*_smoke_test.mjs
```

The single-question test uses synthetic relation IDs, response rows, and a synthetic gold answer supplied only after generation, paired execution, and artifact validation. Its score is a test assertion, not a CWQ result.
The preflight reads only the config, prints `dispatch_attempted: false` and `network_used: false`, and exits status 2 while owner inputs are unknown. It does not load trust roots, so authorization verification remains blocked. It is not a live-run command.

### Owner-reported connectivity smoke test

The owner reported that the previously approved one-request smoke test was run from the Mac through the SSH tunnel to `http://127.0.0.1:18890/sparql`. It returned HTTP 200, valid SPARQL JSON, and one row for the query `SELECT ?s ?p ?o WHERE { GRAPH <http://freebase.com> { ?s ?p ?o } } LIMIT 1`. The row was subject `http://rdf.freebase.com/ns/american_football.football_player.footballdb_id`, predicate `http://www.w3.org/1999/02/22-rdf-syntax-ns#type`, object `http://www.w3.org/2002/07/owl#FunctionalProperty`. This is accepted as **verified connectivity evidence reported by the owner**: the Freebase named graph was queryable through the tunnel at that time. The sanitized record is [`CWQ50_Q03_CONNECTIVITY_SMOKE_EVIDENCE.json`](CWQ50_Q03_CONNECTIVITY_SMOKE_EVIDENCE.json). The task runner did not capture or hash the Mac response, so this is not a trusted relation-discovery artifact. It is not Q03 execution, semantic grounding, an answer, or benchmark evidence. The one-request smoke-test authorization is complete; no additional query is authorized here.

The Python discovery pattern excludes the pre-existing `tests/test_i41_runtime.py`; its archived `chain_of_relations` dependency is absent from this checkout. The browser suite is run unchanged because this milestone adds no website code. Final totals for this transport milestone are recorded in `RESEARCH_PROGRESS.md`.

## 2. Q03 eligibility and cohort pins

Q03 is frozen ordinal 03, ID `WebQTrn-1659_920387fd69ba8ecf8b37f30c53a296c5`, with topic IDs `m.07c1_2` and `m.052tn3j`. Its gold-free question is “Who did Nate Robinson play for that had Rocky the Mountain Lion as a mascot?” The existing structural audit classifies it as a supported two-anchor shared-variable conjunction. This establishes operator-shape eligibility only.

- Frozen manifest SHA-256: `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f` (the manifest itself is not needed by the Q03 gold-free generation path).
- Gold-free 50-row projection SHA-256: `cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba`.
- Q03-only gold-free input SHA-256: `2fac423eb00d8a738bd4abefdfcd5f74fb6fbc9010dbeca0438d9234c378d6c2`.
- No real Q03 relation-discovery artifact or reviewed semantic plan was found. Real grounded plans remain 0/50. No CoR or TGAR results are inferred from the synthetic workflow.

## 3. Semantic selection boundary

Candidate discovery establishes that a predicate appeared in a particular response, direction, and snapshot claim. It does not establish that the predicate expresses the question. The new builder safely verifies a reviewed selection against that candidate evidence and preserves the resulting typed conjunction. It cannot independently infer whether a candidate means “play for” or “mascot of.”

For a genuine result, the selection decision needs an authenticated review record or a separately approved model result, and the capture needs verifiable endpoint/snapshot provenance. The planned model contract, if later needed, must pin provider/model/version, prompt and schema hashes, exact gold-free input and candidate payload, raw response bytes/hash, request ID, token usage, retry count, and cost. Gold answers and labels are prohibited from both discovery and selection. No model call is made by this implementation.

## 4. Endpoint and snapshot audit

The owner reports job `26423883.pbs101` as `R` on `x1002c1s4b0n0`, with 16 CPUs, 256 GB, `120:00:00` requested walltime, and `05:06:43` used. The logical endpoint is `http://x1002c1s4b0n0:8890/sparql`; the Mac-side endpoint is `http://127.0.0.1:18890/sparql`; the graph is `http://freebase.com`. The owner also reports `ss` showing `0.0.0.0:8890` listening. The one earlier approved smoke query returned HTTP 200 and one row, connectivity evidence only. These scheduler and listener observations remain owner-transcript evidence and must be refreshed before dispatch. The compute-node ECDSA key was automatically accepted by SSH (trust-on-first-use), so it is not an independently verified host-key pin. The SSH-encrypted leg ends at the NSCC login node; the HTTP forwarding leg depends on NSCC internal controls and needs policy confirmation. Neither the scheduler nor smoke triple identifies a dataset snapshot, endpoint completeness, or project cost. This task environment did not use the Mac loopback tunnel.

The owner `myprojects` output as of 2026-12-07 20:07:40 +08:00 reports Grant 100,000 SU, Used 7,947.764, Balance 90,132.236 and In Doubt 1,920.000. A separate Overall CPU usage figure is 7,948.640 (0.876 SU higher). The requested PBS job computes to 1,920 SU at the reported 1 SU/CPU-hour rate. It matches the reported In Doubt value, but the report does not attribute project-wide In Doubt to a specific job. The transcript is not yet captured as a hashed local evidence file.

| Prerequisite | Current value | Gate |
|---|---|---|
| Current scheduler route | Owner reports job `26423883.pbs101` is `R` on `x1002c1s4b0n0` (16 CPUs, 256 GB, 120h requested; 05:06:43 used) | Transcript recorded; capture/hash and recheck before dispatch |
| Exact allowlist and SSH route | One HTTP origin `http://x1002c1s4b0n0:8890/sparql`; login `anh010@aspire2antu.nscc.sg`; host key was accepted by TOFU; strict known-host pin and HTTP forwarding policy remain unknown | Route value pinned; trust and security approval blocked |
| Graph snapshot ID and verifiable hash/reference | `UNKNOWN` | Blocked |
| Capture source provenance / endpoint authentication | Endpoint was reached through the reported SSH route; SSH authentication source and host-key-store hash are not in a trusted capture | Blocked for grounding |
| Semantic selection reviewer or approved provider | Missing; model requests proposed at 0 | Blocked |
| PBS resource envelope | Existing job reservation is at most 1,920 SU; new runner mode records this job-level cap and leaves USD fields unknown | Owner transcript not locally hash-pinned; owner approval for reuse-only scope still required |
| Enforceable bounded transport | Verified HTTPS and explicit managed OpenSSH local-forward modes are implemented; live dispatch remains disabled | Implemented, not authorized |
| Authenticated capture-manifest and selection trust roots | Missing | Blocked |
| Staged Q03 orchestration | Discovery CLI, managed tunnel, PBS recheck, write-ahead ledger and capture are implemented; trusted provider/root and owner authorization remain absent | Implemented, blocked |
| Frozen inputs and Q03 structural eligibility | Hashes recorded; Q03 structurally supported | Available, not evidence of a correct plan |

The stored query/response and tunnel-binding hashes protect against accidental changes; they do not authenticate the endpoint or make a snapshot claim true. For tunnel mode, the capture manifest distinguishes the logical internal endpoint from the local `127.0.0.1` connection and records the pinned OpenSSH route. The task runner cannot attach to a tunnel open in another Mac session. A separately provisioned trust-root verifier must authenticate the capture manifest, known-host pin, and backing files before any result can be labeled real.

## 5. Proposed one-question limits (not approved)

`reports/CWQ50_Q03_PILOT_CONFIG.template.json` records the owner-reported endpoint, SSH route and PBS allocation, but leaves the known-hosts pin, authentication-source reference, snapshot, quota-evidence file/hash, semantic selection, and approval unknown. Proposed ceilings are deliberately small:

| Limit | Proposed value |
|---|---:|
| Questions | Q03 only |
| Relation-discovery physical attempts | 4 total; two anchors × two directions; no continuation |
| Per-atom control attempts | 4 |
| Conjunction treatment attempts | 2 |
| Total physical attempts | 10 across discovery and both execution arms |
| Retries | 0; every failed attempt consumes the cap |
| Maximum rows per response | 100 |
| Maximum response bytes | 1,000,000 per response |
| Per-request timeout | 30 seconds |
| Total wall time | 300 seconds |
| Concurrency | 1 |
| SSH tunnel | One authenticated OpenSSH session; 10-second connect timeout; one connection attempt; no reconnect; bind local loopback only |
| Model requests / tokens / model spend | 0 / 0 / `$0` |
| PBS allocation budget | Existing 16-CPU × 120-hour job cap: 1,920 SU; request is restricted to this active job with no new/extended/requeued allocation |
| Per-query monetary cost | `UNKNOWN` / not apportioned; no per-SPARQL price and no zero-cost claim |

If four discovery calls or the execution caps are insufficient, stop with an incomplete pilot record; do not silently expand limits. The production transport writes and fsyncs a reservation before each attempt, then records the response/failure and stores bounded raw response bytes. Failed, timed-out, rejected, and retried attempts consume the cap and must reconcile with the ledger and trace. A model-assisted selector is outside this pilot and would require separate explicit approval and finite request, token, and spend ceilings.

These proposed caps are a request shape for later owner review, not authority to contact NSCC. The previous 3-question/144-attempt proposal is not applicable to this pilot and is not authorization.

## 6. Mac route, offline preflight, and approval gate

The following is the Mac-side tunnel command shape for a future approved run. The owner currently reports job `26423883.pbs101` on `x1002c1s4b0n0`; recheck immediately before dispatch and stop if the job is not running on that node:

```sh
JOB_ID=26423883.pbs101
qstat -f "$JOB_ID" | awk -F ' = ' '/job_state|exec_host/ { print }'
```

Confirm the output still reports `job_state = R` and `exec_host = x1002c1s4b0n0/…`. `KNOWN_HOSTS` still needs to be provided and its hash independently reviewed; do not generate trust by accepting an unverified host key. This command disables SSH config files and global known-hosts, permits only the explicit loopback forward, and sends no SPARQL query:

```sh
COMPUTE_HOST=x1002c1s4b0n0
KNOWN_HOSTS="$HOME/.ssh/known_hosts_nscc_q03"
ssh -F /dev/null \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile="$KNOWN_HOSTS" \
  -o GlobalKnownHostsFile=/dev/null \
  -o UpdateHostKeys=no \
  -o ConnectTimeout=10 \
  -o ConnectionAttempts=1 \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=15 \
  -o ServerAliveCountMax=2 \
  -N -T \
  -L "127.0.0.1:18890:${COMPUTE_HOST}:8890" \
  anh010@aspire2antu.nscc.sg
```

This is a route-setup command only, not a Q03 command. It is not ready to run until the approved job host, dedicated known-hosts file and its independently verified hash are supplied. The managed transport launches and verifies its own pinned tunnel; it cannot attach to a tunnel open in another Mac terminal or reach that Mac's loopback from the Codex task environment.

Safe field preflight from `research/cwq50-relational-execution/` (does not connect to the network):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_preflight \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json
```

The offline runner can validate and initialize a Q03 checkpoint. From the repository subdirectory `research/cwq50-relational-execution/`, use these non-network commands:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator preflight \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl

RUN_DIR="$HOME/cwq50-runs/q03-offline-review"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator init \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json \
  --inputs data/cwq50_gold_free_plan_inputs.jsonl \
  --run-id q03-offline-review \
  --run-dir "$RUN_DIR"

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_orchestrator status \
  --run-dir "$RUN_DIR"
```

`preflight` reports blockers and returns status 2 until required inputs are supplied; `init` creates a new hash-pinned local run directory and refuses to overwrite an existing one; `status` verifies its journal and artifacts. These commands do not connect to NSCC or any endpoint. The live discovery subcommand exists, but the first executable live command remains **unavailable** until trusted capture/authorization verifiers and their trust roots, complete endpoint/snapshot evidence, approved route and budget evidence are provisioned. The Mac smoke-test tunnel is not visible inside this task environment; the CLI opens its own managed tunnel only after all gates pass.

Before a separate approval request can be submitted, the owner must provide or restore:

1. Recheck PBS job `26423883.pbs101` and compute host `x1002c1s4b0n0` immediately before dispatch, plus the exact approved SSH login-host identity and dedicated/pinned `known_hosts` file path and hash. Confirm NSCC permits HTTP forwarding from that login node to the compute host. Recompute the policy after any job, host, port, local-forward, or host-key change.
2. Snapshot ID/hash and independently verifiable snapshot provenance; document endpoint consistency behavior. If no immutable snapshot is available, explicitly approve and report the consistency limitation.
3. The SSH authentication source (agent/key or interactive account authentication) as a secret-free reference. Store no password/private-key material in config, source, ledger, or capture; the tunneled Virtuoso request itself uses no HTTP bearer secret.
4. Fresh hashed PBS/project allocation evidence and explicit approval to reuse only the existing 1,920 SU job allocation. The accounting adapter binds this job-level resource cap; it does not assign per-query SU cost or imply zero cost. Confirm whether NSCC imposes any separate monetary charge; if a new, extended, or requeued job is needed, obtain separate budget approval.
5. A trusted capture verifier and semantic-selection reviewer/key; Q03's complete gold-free relation-discovery artifact, reviewed selection record, and pinned typed plan. The smoke-test triple is not semantic relation-selection evidence.
6. Durable absolute ledger/capture paths, reviewed and installed trust-verifier implementations, and an operator-facing approval provider for the staged APIs. A discovery-only request is limited to four attempts. Any later paired execution must reuse one pinned plan for both arms and obtain separate approval for its own 6-attempt stage budget.
7. An independently verifiable owner approval bound to Q03, current endpoint, route/tunnel-binding hash, run ID, policy SHA-256, discovery stage cap of 4, and the exact zero-model and spend limits.

### Approval request to prepare after blockers clear (not submitted)

| Field | Proposed Q03 pilot value |
|---|---|
| Dataset | Frozen CWQ question Q03 only; gold-free input SHA-256 `2fac423eb00d8a738bd4abefdfcd5f74fb6fbc9010dbeca0438d9234c378d6c2`; no holdouts |
| Logical endpoint allowlist | `http://x1002c1s4b0n0:8890/sparql` for the revalidated PBS compute host |
| SSH/login host | `anh010@aspire2antu.nscc.sg:22`; host key must match the owner-provided pinned known-hosts store |
| Tunnel mapping | Local `127.0.0.1:18890` → current compute host `:8890`; local loopback only |
| Relation-discovery attempts | Maximum 4 physical attempts |
| Per-atom control / conjunction treatment | Maximum 4 / 2 physical attempts |
| Total / retry ceiling | Maximum 10 physical attempts; 0 retries; failed attempts count |
| Response / time limits | 100 rows, 1,000,000 bytes, 30 seconds/request including tunnel startup, 300 seconds total, concurrency 1 |
| Model | 0 requests, 0 tokens, $0 model spend |
| PBS allocation | Existing job only, up to 1,920 SU; no new, extended, or requeued PBS job |
| Per-query monetary cost | `UNKNOWN`; no per-SPARQL tariff or zero-cost claim |
| Stop rules | Any missing/mismatched pin, incomplete response, cap, redirect, SSH host-key failure, ledger/trace mismatch, unverified relation selection, or missing authorization stops the run |
| Owner authorization | Separate approval bound to the final endpoint, tunnel hash, plan hash, run ID, policy hash, and total attempt/spend caps |

This is a request specification, not authorization. Host, snapshot, quota, spend, semantic selection, evidence paths, policy hash, and owner approval remain unresolved.

The smallest discovery approval is specified in [CWQ50_Q03_DISCOVERY_ONLY_APPROVAL_REQUEST.md](CWQ50_Q03_DISCOVERY_ONLY_APPROVAL_REQUEST.md): four discovery attempts, zero retries, and no plan execution. The live discovery CLI now exists, but dispatch remains blocked by dataset provenance, completeness, SSH host-key/authentication, NSCC forwarding policy, trusted verification, a saved/hash-pinned allocation evidence file, and separate approval. The reported 16 CPUs × 120 hours reserve up to 1,920 SU in the existing job; that is a job allocation, not per-query billing. See [PBS-hosted readiness](CWQ50_Q03_PBS_JOB_HOSTED_READINESS.md) for the owner checks. Later paired execution requires its own approval; no network dispatch is authorized here.

Do not run a live command until those items are independently verified and separately approved. The current preflight template returns blockers, and no dispatch permit is present.

## Professor-facing status

The executor can now demonstrate a complete gold-free-to-paired-execution workflow on a synthetic Q03 fixture, with one shared typed plan and reconciled mock traces/ledgers. We have not grounded a real Freebase relation, produced a genuine CWQ answer, or measured accuracy against CoR/TGAR. Q03 is structurally expressible, but the actual predicate mapping and NSCC endpoint/snapshot remain unknown. The next result requires approved endpoint details, authenticated discovery evidence, a reviewed semantic plan, hard request/spend limits, and separate permission for the one-question live pilot.
