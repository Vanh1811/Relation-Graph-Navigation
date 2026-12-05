# CoR feedback overlap and estimator-work sweep

## Question

When does replanning the remaining CoR constraints from observed intermediate rows reduce local execution rows, and what extra estimator work does it require?

## Fixture and method

The harness runs the repository's `OfflineConstrainedCoRAgent` answer loop through the typed relational executor. It uses 512 synthetic path candidates, three answer constraints (profession, nationality, department), 2,048 unique synthetic triples, and the same five-dispatch budget for every complete run. Each pattern changes only the overlaps between the 50 department matches and the profession/nationality matches. No cohort IDs, gold answers, benchmark files, or external services are used.

The batched `statistics_for_bound_many` hook scans the local fixture once for a set of candidate atoms. The older per-atom hook remains the integration fallback. Initial path-bound estimates are reused during the first adaptive decision. When only one candidate constraint remains, the planner records a null estimate because there is no choice to rank; the trace validator accepts that only for a singleton candidate set.

## Results

| Pattern | Profession ∩ department | Nationality ∩ department | Static rows | Path-conditioned rows | Iterative rows | Change vs path-conditioned |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Gain | 1 | 45 | 102 | 96 | 52 | −44 (−45.83%) |
| Neutral | 45 | 1 | 102 | 52 | 52 | 0 |
| Tie | 15 | 15 | 130 | 80 | 80 | 0 |

Every completed strategy uses five dispatches. Within each pattern, static, path-conditioned, and iterative runs preserve the answer IDs, answer multiplicity, and lineage-shape digest. The tie pattern has 15 answers; the other patterns have one.

Path-conditioned planning makes **2 full graph passes** over the complete CoR run: one path-relation estimate and one batch for the three terminal constraints. Iterative feedback makes **3**: it reuses those initial estimates and adds one batch for the two alternatives remaining after the department join. That batch visits 2,048 triples and performs 4,096 candidate-atom checks. Transport dispatches remain five. This is local synthetic work, not endpoint work or latency.

### Misleading-estimate control

On the neutral overlap, a deliberately injected feedback profile reports one profession match and 45 nationality matches when the actual counts are 45 and one. The planner then returns 96 local terminal rows instead of 52. Answer IDs, multiplicity, and lineage shape remain unchanged. This control demonstrates sensitivity to wrong statistics; it is not evidence that a live endpoint naturally produces this error profile.

## Decision

Feedback helps on one constructed overlap, ties on two, and can waste rows when its estimates are deliberately wrong. Batching and skipping the singleton estimate reduce its measured estimator overhead to one extra local graph pass. The iterative option therefore remains caller-opt-in. The current evidence does not justify a general selectivity or work threshold for endpoint adapters; the production SPARQL adapter still has no bound-statistics implementation. A future adapter must expose measured/bounded estimator work before this option can be enabled by default.

## Reproduction and trace evidence

From `research/cwq50-relational-execution`, use new paths; the generator refuses to overwrite existing files:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_feedback_sweep \
  --output /private/tmp/cor-feedback-repro/summary.json \
  --trace-output /private/tmp/cor-feedback-repro/traces.json
cmp /private/tmp/cor-feedback-repro/summary.json web/cor-feedback-sweep.v1.json
gzip -dc web/cor-feedback-sweep-traces.v1.json.gz \
  > /private/tmp/cor-feedback-repro/committed-traces.json
cmp /private/tmp/cor-feedback-repro/traces.json \
  /private/tmp/cor-feedback-repro/committed-traces.json
```

The summary records a SHA-256 digest of the exact uncompressed trace JSON, plus per-scenario event counts and trace digests. The compressed archive is available as `web/cor-feedback-sweep-traces.v1.json.gz`; the browser demo verifies the decompressed archive digest and checks its event sets.

Verified artifacts: summary SHA-256 `8f828c3e42877998a86e2e65b9cc70a8dfee45c84a63fe7ceaaf0d281173ff0e`; compressed trace SHA-256 `df57623065580f0cc8f5c052ae5f0b55ae05bcd68f16ac2ec318603eb57df7a1`; uncompressed trace SHA-256 `53fc5454065935d0c96bc1efed60c279079bf533e39f965c1aea435ee674d865`.

## Verification

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest discover -s tests -p 'test_[!i]*.py' -q` — **188/188 passed**.
- `node --check web/cor-feedback-sweep.mjs` — passed.
- `node --test web/*_smoke_test.mjs` — **64/64 passed**.
- `gzip -t` passed; a fresh sweep matched the committed summary and the decompressed committed trace archive byte-for-byte.

## Evidence limits and next step

- The sweep is a controlled synthetic sensitivity study, not CWQ-50 evaluation or a benchmark gain.
- Triple visits and atom checks count local estimator operations. They do not measure endpoint scans, transfer, latency, memory, or monetary cost.
- The adverse case injects incorrect estimates intentionally; it does not establish the frequency of such errors in Freebase or another graph service.
- No live OpenAI, SPARQL, or graph requests occurred. Fresh50 remains separate; the frozen CWQ cohort was not opened or changed, and no holdout was accessed.
- Next: instrument estimator work and freshness in an approved adapter design before proposing a production feedback policy. Frozen-cohort evaluation remains blocked on eligible frozen-only inputs and predictions.
