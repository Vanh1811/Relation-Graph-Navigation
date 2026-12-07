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
- `evaluation/cwq50_single_question_pilot.py` remains a mock-only paired executor. Its live preflight now also requires exact single-endpoint allowlisting, snapshot evidence, credential-source reference, quota evidence, finite spend limits, an authenticated capture manifest, reviewed selection, and a separate owner-authorization reference. No Q03 live-pilot CLI or orchestration command is implemented.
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

The owner-provided smoke-test transcript identifies the internal service for the then-active job `26423883.pbs101` as `http://x1002c1s4b0n0:8890/sparql`, reached from the Mac as `http://127.0.0.1:18890/sparql` through SSH login `anh010@aspire2antu.nscc.sg`. This is job-scoped connectivity evidence, not a durable endpoint or graph-snapshot identity; the compute host must be re-read from the approved PBS job before a later run. The SSH encryption/authentication terminates at the NSCC login node; the forwarded HTTP leg from that node to the compute node relies on NSCC's internal network controls and is not end-to-end TLS. NSCC's policy for that internal leg must be confirmed before the live pilot. No source document or transcript identifies the KG snapshot ID/hash, endpoint consistency guarantee, quota/pricing, or stable completeness guarantee. The task environment cannot reach the Mac's loopback tunnel and did not use it.

| Prerequisite | Current value | Gate |
|---|---|---|
| Internal Freebase endpoint | Observed as `http://x1002c1s4b0n0:8890/sparql` for job `26423883.pbs101`; current host must be revalidated | Known for smoke-test job only |
| Exact allowlist and SSH route | One HTTP origin plus direct SSH login `aspire2antu.nscc.sg`; strict known-host store path/hash and current job host pin remain unknown | Partially prepared |
| Graph snapshot ID and verifiable hash/reference | `UNKNOWN` | Blocked |
| Capture source provenance / endpoint authentication | Endpoint was reached through an authenticated SSH session per owner report; SSH authentication source and host-key-store hash are not in a trusted capture | Blocked for grounding |
| Semantic selection reviewer or approved provider | Missing; model requests proposed at 0 | Blocked |
| Endpoint quota and approved finite spend ceiling or documented zero-cost quota | `UNKNOWN`; proposed cap `$0` only with written zero-cost quota evidence | Blocked |
| Enforceable bounded transport | Verified HTTPS and explicit managed OpenSSH local-forward modes are implemented; live dispatch remains disabled | Implemented, not authorized |
| Authenticated capture-manifest and selection trust roots | Missing | Blocked |
| High-level live Q03 orchestration/CLI | Not implemented | Blocked |
| Frozen inputs and Q03 structural eligibility | Hashes recorded; Q03 structurally supported | Available, not evidence of a correct plan |

The stored query/response and tunnel-binding hashes protect against accidental changes; they do not authenticate the endpoint or make a snapshot claim true. For tunnel mode, the capture manifest distinguishes the logical internal endpoint from the local `127.0.0.1` connection and records the pinned OpenSSH route. The task runner cannot attach to a tunnel open in another Mac session. A separately provisioned trust-root verifier must authenticate the capture manifest, known-host pin, and backing files before any result can be labeled real.

## 5. Proposed one-question limits (not approved)

`reports/CWQ50_Q03_PILOT_CONFIG.template.json` records the smoke-test endpoint and SSH route but leaves the known-hosts pin, authentication-source reference, snapshot, quota/cost, semantic selection, and approval unknown. Proposed ceilings are deliberately small:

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
| Maximum endpoint spend | Proposed `$0` only with verified zero-cost quota evidence and zero cost/attempt; otherwise `UNKNOWN` and blocked |

If four discovery calls or the execution caps are insufficient, stop with an incomplete pilot record; do not silently expand limits. The production transport writes and fsyncs a reservation before each attempt, then records the response/failure and stores bounded raw response bytes. Failed, timed-out, rejected, and retried attempts consume the cap and must reconcile with the ledger and trace. A model-assisted selector is outside this pilot and would require separate explicit approval and finite request, token, and spend ceilings.

These proposed caps are a request shape for later owner review, not authority to contact NSCC. The previous 3-question/144-attempt proposal is not applicable to this pilot and is not authorization.

## 6. Mac route, offline preflight, and approval gate

The following is the Mac-side tunnel command shape for a future approved run. First, on the NSCC login node, verify the approved PBS job and obtain its current compute hostname; do not reuse the smoke-test host unless it is still the host for that job:

```sh
JOB_ID='<approved-pbs-job-id>'
qstat -f "$JOB_ID" | awk -F ' = ' '/job_state|exec_host/ { print }'
```

Then fill `COMPUTE_HOST` with that job's `exec_host` value and `KNOWN_HOSTS` with the owner-reviewed dedicated known-hosts file whose SHA-256 will be pinned in the run policy. Do not generate trust by accepting an unverified host key. This command refuses unknown or changed login-host keys, disables SSH config files and global known-hosts, permits only the explicit loopback forward, and sends no SPARQL query:

```sh
COMPUTE_HOST='<current-approved-compute-host>'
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

**First executable live pilot command: unavailable.** The production transport exists, but the live Q03 orchestrator/CLI does not, and endpoint, snapshot, authentication, quota, trust roots, semantic review, and owner authorization are missing. The safe command above only reports blockers; it never dispatches. The offline paired runner remains mock-only.

Before a separate approval request can be submitted, the owner must provide or restore:

1. The current PBS job ID and compute host, plus the exact approved SSH login-host identity and a dedicated/pinned `known_hosts` file path and hash. Confirm NSCC permits HTTP forwarding from that login node to the compute host. Recompute the policy after any job, host, port, local-forward, or host-key change.
2. Snapshot ID/hash and independently verifiable snapshot provenance; document endpoint consistency behavior. If no immutable snapshot is available, explicitly approve and report the consistency limitation.
3. The SSH authentication source (agent/key or interactive account authentication) as a secret-free reference. Store no password/private-key material in config, source, ledger, or capture; the tunneled Virtuoso request itself uses no HTTP bearer secret.
4. Endpoint quota/pricing evidence, maximum cost per attempt, total spend ceiling, and the response-row/byte caps accepted by NSCC. `$0` is valid only with verified zero-cost quota evidence.
5. A trusted capture verifier and semantic-selection reviewer/key; Q03's complete gold-free relation-discovery artifact, reviewed selection record, and pinned typed plan. The smoke-test triple is not semantic relation-selection evidence.
6. Durable absolute ledger/capture paths and the still-missing high-level Q03 orchestration/CLI. Its dispatch must reuse one pinned plan for both arms and enforce the shared 10-attempt budget.
7. An independently verifiable owner approval bound to Q03, current endpoint, route/tunnel-binding hash, run ID, policy SHA-256, 10-attempt maximum, and the exact zero-model and spend limits.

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
| Endpoint spend | `UNKNOWN`; no approval request until finite spend cap or verified zero-cost quota evidence exists |
| Stop rules | Any missing/mismatched pin, incomplete response, cap, redirect, SSH host-key failure, ledger/trace mismatch, unverified relation selection, or missing authorization stops the run |
| Owner authorization | Separate approval bound to the final endpoint, tunnel hash, plan hash, run ID, policy hash, and total attempt/spend caps |

This is a request specification, not authorization. Host, snapshot, quota, spend, semantic selection, evidence paths, policy hash, and owner approval remain unresolved.

Only the Mac tunnel route is prepared. No NSCC-internal Q03 runner command is available yet. After those inputs pass offline preflight and review, prepare a separate approval request with the exact command, SSH/login and internal service allowlists, 10-attempt maximum, zero retries, 100 rows / 1 MB per response, 30-second request / 300-second total timeout, 0 model requests/tokens, and verified zero-cost quota or a finite spend ceiling. No network dispatch is authorized by this document.

Do not run a live command until those items are independently verified and separately approved. The current preflight template returns blockers, and no dispatch permit is present.

## Professor-facing status

The executor can now demonstrate a complete gold-free-to-paired-execution workflow on a synthetic Q03 fixture, with one shared typed plan and reconciled mock traces/ledgers. We have not grounded a real Freebase relation, produced a genuine CWQ answer, or measured accuracy against CoR/TGAR. Q03 is structurally expressible, but the actual predicate mapping and NSCC endpoint/snapshot remain unknown. The next result requires approved endpoint details, authenticated discovery evidence, a reviewed semantic plan, hard request/spend limits, and separate permission for the one-question live pilot.
