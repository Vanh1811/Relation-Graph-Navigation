# CWQ-50 Single-Question Pilot Gate

**Status: `PARTIALLY_PREPARED`. Live execution is blocked.** This document supersedes the earlier three-question/144-attempt proposal for the first pilot. Neither proposal grants permission to make a request.

## 1. Implemented and tested

- `evaluation/grounded_selection.py` accepts a strict `GoldFreePlanInput`, a hash-checked discovery artifact, and a serialized reviewed decision. It preserves the typed plan, variable bindings, URI/literal expectations, predicate IDs, directions, and discovery query references. It only accepts a typed relation conjunction, requires every topic entity and variable to connect, and rejects unsupported operators, absent question evidence, incomplete discovery, or predicates outside the captured selection candidates.
- The discovery and grounded-plan record schemas are versioned as v2. Discovery records carry the exact endpoint URL and a source-provenance reference for runtime captures; candidate-response parsing and the real/mock status contract are also stricter than v1.
- Discovery candidates must exactly match distinct IDs extracted from explicit SPARQL JSON relation/predicate binding fields; a predicate-like string elsewhere in a response body is not accepted as candidate evidence. The dedicated branch has no runnable legacy CoR relation-discovery agent: `integrations/cor_relational.py` compiles supplied `Relation` objects that are already selected. Its actual remote discovery/capture source is therefore still missing.
- There is no lexical predicate guesser. The selector abstains when a reviewed semantic decision is missing. A decision hash preserves the submitted evidence; it does not authenticate the reviewer.
- `REAL_GROUNDED` now requires independent trusted capture and selection verifiers. A `captured_runtime` string, candidate list, and self-consistent hashes alone return `UNGROUNDED`. Mock fixtures always remain `MOCK_GROUNDED`.
- `evaluation/gated_sparql_transport.py` now contains a production HTTPS SPARQL client with exact endpoint/hostname checks, direct TLS-verified connections, bounded DNS/socket deadlines, no proxy, no redirect handling, and no hidden retries. Production policy is capped at 10 total attempts (4 discovery, 4 control, 2 treatment), zero retries, 30 seconds per request, 300 seconds total, 100 rows / 1 MB per response, and 256 KiB per query. A production request also requires a Q03-scoped owner approval bound to the policy SHA-256 and an independent trusted authorization verifier; the default policy remains dispatch-disabled.
- The owner permit is bound to Q03, one run ID, exact endpoint, total attempt cap, complete policy SHA-256, and absolute ledger/response-capture paths. A trusted verifier must independently validate approval evidence; a self-declared reference is insufficient. Before each request, an append-only file-locked ledger enforces total/per-phase attempts, retries, total spend, and wall time, then fsyncs a credential-free reservation before the HTTP connection opens.
- The transport captures bounded raw response bytes, hashes and safe response headers, TLS peer-certificate hash, endpoint/status/redirect metadata, response rows, and cost/latency. The row and byte caps are enforced before returning bindings; incomplete responses fail closed. Authentication values never enter the ledger or capture manifest.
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

The committed NSCC execution runbook, live-run request, config template, grounding/readiness reports, and existing local baseline environment/approval notes were checked. None identifies an exact NSCC Freebase HTTPS endpoint, allowed hostname, graph snapshot ID/hash, endpoint-side completeness guarantee, endpoint quota, or cost. The baseline notes explicitly say the model/provider and KG snapshot are not pinned; the historical source-snapshot directory they reference is absent from this checkout. No unknown host was contacted or probed.

| Prerequisite | Current value | Gate |
|---|---|---|
| NSCC Freebase endpoint and hostname allowlist | `UNKNOWN` | Blocked |
| Graph snapshot ID and verifiable hash/reference | `UNKNOWN` | Blocked |
| Capture source provenance / endpoint authentication | No verified source or credential reference supplied | Blocked |
| Semantic selection reviewer or approved provider | Missing; model requests proposed at 0 | Blocked |
| Endpoint quota and approved finite spend ceiling or documented zero-cost quota | `UNKNOWN`; proposed cap `$0` only with written zero-cost quota evidence | Blocked |
| Enforceable bounded HTTPS transport | Implemented; live dispatch remains disabled and no owner permit exists | Implemented, not authorized |
| Authenticated capture-manifest and selection trust roots | Missing | Blocked |
| High-level live Q03 orchestration/CLI | Not implemented | Blocked |
| Frozen inputs and Q03 structural eligibility | Hashes recorded; Q03 structurally supported | Available, not evidence of a correct plan |

The artifact's stored query/response hashes protect against accidental changes. They do not authenticate the endpoint or make a snapshot claim true. The transport capture manifest binds query hashes, raw-response hashes, attempt ledger, TLS metadata, endpoint, snapshot and policy. A separately provisioned trust-root verifier must authenticate that manifest and its backing files before any result can be labeled real.

## 5. Proposed one-question limits (not approved)

`reports/CWQ50_Q03_PILOT_CONFIG.template.json` is fail-closed and intentionally contains unknown endpoint values. Proposed ceilings are deliberately small:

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
| Model requests / tokens / model spend | 0 / 0 / `$0` |
| Maximum endpoint spend | Proposed `$0` only with verified zero-cost quota evidence and zero cost/attempt; otherwise `UNKNOWN` and blocked |

If four discovery calls or the execution caps are insufficient, stop with an incomplete pilot record; do not silently expand limits. The production transport writes and fsyncs a reservation before each attempt, then records the response/failure and stores bounded raw response bytes. Failed, timed-out, rejected, and retried attempts consume the cap and must reconcile with the ledger and trace. A model-assisted selector is outside this pilot and would require separate explicit approval and finite request, token, and spend ceilings.

These proposed caps are a request shape for later owner review, not authority to contact NSCC. The previous 3-question/144-attempt proposal is not applicable to this pilot and is not authorization.

## 6. First live command and remaining steps

Safe field preflight (does not connect to the network):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m evaluation.cwq50_q03_preflight \
  --config reports/CWQ50_Q03_PILOT_CONFIG.template.json
```

**First executable live pilot command: unavailable.** The production transport exists, but the live Q03 orchestrator/CLI does not, and endpoint, snapshot, authentication, quota, trust roots, semantic review, and owner authorization are missing. The safe command above only reports blockers; it never dispatches. The offline paired runner remains mock-only.

Before a separate approval request can be submitted, the owner must provide or restore:

1. Exact HTTPS endpoint and hostname, plus the exact endpoint allowlist from approved NSCC documentation.
2. Snapshot ID/hash and independently verifiable snapshot provenance; endpoint consistency behavior must be documented.
3. Authentication mode and a secret-free credential-source reference. Supply the secret only through the approved runtime source; never put it in the config or evidence bundle.
4. Endpoint quota/pricing evidence, per-attempt maximum cost, total spend ceiling, and the response-row/byte ceilings accepted by NSCC.
5. Trusted capture and semantic-selection verifier implementations/keys, plus Q03's gold-free relation discovery artifact, review record, and pinned typed plan.
6. A concrete request count derived from that plan, absolute ledger/capture paths, an independently verifiable owner approval bound to the run ID, final policy hash, Q03 endpoint, and attempt cap, plus the trusted verifier implementation/key.

After those inputs pass offline preflight and review, prepare a separate approval request with the exact command, allowed network host, 10-attempt maximum, zero retries, 100 rows / 1 MB per response, 30-second request / 300-second total timeout, 0 model requests/tokens, and verified zero-cost quota or a finite spend ceiling. No network dispatch is authorized by this document.

Do not run a live command until those items are independently verified and separately approved. The current preflight template returns blockers, and no dispatch permit is present.

## Professor-facing status

The executor can now demonstrate a complete gold-free-to-paired-execution workflow on a synthetic Q03 fixture, with one shared typed plan and reconciled mock traces/ledgers. We have not grounded a real Freebase relation, produced a genuine CWQ answer, or measured accuracy against CoR/TGAR. Q03 is structurally expressible, but the actual predicate mapping and NSCC endpoint/snapshot remain unknown. The next result requires approved endpoint details, authenticated discovery evidence, a reviewed semantic plan, hard request/spend limits, and separate permission for the one-question live pilot.
