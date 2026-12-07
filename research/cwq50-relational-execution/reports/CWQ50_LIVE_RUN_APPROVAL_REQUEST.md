# CWQ-50 Live Run Approval Request — Draft

**Not ready to submit or execute.** This is an older full-cohort draft: actual plans, snapshot identity, endpoint cost, and a 50-question live runner are unavailable. A Q03-only transport now supports verified HTTPS or an exact internal HTTP endpoint through a managed, host-key-pinned SSH tunnel; it remains disabled and is not authorization. Owner-reported smoke connectivity for one PBS job does not change the 50-question scope or authorize further requests. Current live request allowance remains zero.

## Proposed experiment

- **Dataset:** CWQ train/development frozen 50-question manifest only; exact manifest SHA-256 `82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f`; preserve the manifest's existing ordinal order.
- **Methods:** per-atom relational control and conjunction-pushdown treatment, using the same pinned typed plan for each question. This request does not include the missing CoR/TGAR baselines; those remain separate blockers for the full research comparison.
- **Other datasets:** none. Fresh50, GrailQA, and sealed holdouts are excluded.
- **Model/provider:** no model request for execution from a supplied pinned plan set (**0 requests, 0 input/output tokens, $0 model spend**). If a paid model is needed to create plans or run any baseline, provider/model/request count/token limits are **UNKNOWN** and require a separate request.

## Proposed protective SPARQL ceilings

- Maximum physical SPARQL attempts across both arms and all 50 questions: **10,000**, counting every retry and batched child request.
- Maximum physical attempts for one question/method: **100**.
- Maximum retries per logical query: **1**; no hidden client retry or redirect replay.
- Maximum per-request timeout: **30 seconds**.
- Maximum total wall time: **6 hours**.
- Maximum total spend: **UNKNOWN** because the NSCC host, Freebase endpoint, and endpoint quota/price are not known. Do not execute while this remains unknown.
- Endpoint and graph snapshot: **UNKNOWN**.

These full-cohort values are historical proposal limits only; they are not enforced by the offline runner or by the Q03-only transport. The Q03 pilot has its own proposed 10-attempt configuration and fail-closed transport policy, documented in [`CWQ50_SINGLE_QUESTION_PILOT_GATE.md`](CWQ50_SINGLE_QUESTION_PILOT_GATE.md).

## Required conditions and stop rules

Before any separate Q03 approval, supply the actual plan set and hashes, generation provenance, NSCC runtime/dependency versions, endpoint/snapshot identity, auth source, endpoint quota/pricing, total spend ceiling, trust roots, and exact evidence paths. The production transport enforces endpoint/host matching, no redirects or hidden retries, bounded accounting, timeouts, response limits, and durable response capture. The two arms must share the same plan hash. This 50-question draft cannot be used for Q03 authorization.

Stop immediately on any manifest/order/plan/config hash mismatch, unexpected endpoint or redirect, endpoint snapshot change, budget reservation denial, retry/timeout/request/spend cap, incomplete or malformed response, missing trace/ledger evidence, provenance mismatch, or incomplete paired question. Preserve the failed physical attempt and report an incomplete run; do not resume under altered inputs.

## Approval requested

After the unknown endpoint and maximum spend are resolved and hard enforcement is demonstrated, approve or reject **one** run limited to the dataset and ceilings above. Until then, this remains a preparation draft and makes no live requests.
