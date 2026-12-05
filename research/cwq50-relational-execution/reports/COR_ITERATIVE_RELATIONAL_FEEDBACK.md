# Iterative CoR relational feedback

## Question

Does replanning the remaining terminal constraints from each completed, typed CoR join reduce local result rows relative to one-shot path-conditioned planning, while preserving complete answers and lineage under the same request budget?

## Implementation

`execute_cor_constraints(..., use_iterative_bound_statistics=True)` is opt-in. For a complete path seed, it repeatedly asks a capable adapter for bound statistics over the actual current `BindingRow` values, chooses the next atom with the existing conjunction optimizer, and executes that single typed atom against the current rows. It repeats until every constraint is complete. If any atom is incomplete or denied, it stops and the existing terminal gate suppresses answers.

The CoR trace adds one validated replan record per executed atom. Records include the candidate atom fingerprints and relation IDs, local bound-match estimates, the selected atom, row counts, completeness state, and SHA-256 digests of the input and output typed row sets. The trace contract requires each step's input digest and count to match the preceding completed join. It also links the first step to the path seed and rejects a continuation after incomplete evidence.

The feature does not change the default planner path. It requires the caller to enable it and the adapter to implement `statistics_for_bound`. The fixture adapter computes exact local statistics by scanning the synthetic in-memory graph; the current production SPARQL adapter does not implement this estimator.

## Controlled fixture

All scenarios execute the actual offline `CoRAgent.answer` loop with 512 synthetic path candidates, three terminal constraints, binding-aware `VALUES` capped at 256 rows per request, and a shared five-attempt budget. The source order is profession → nationality → department. All complete runs return the same single answer ID, answer multiplicity, and lineage shape in five calls.

| Strategy | Planned / executed order | Local terminal rows returned | Calls | Result |
| --- | --- | ---: | ---: | --- |
| Static, no statistics | profession → nationality → department | 102 | 5 | Complete |
| Predicate-mismatched global statistics | profession → department → nationality | 102 | 5 | Complete |
| One-shot path-conditioned statistics | department → nationality → profession | 96 | 5 | Complete |
| Iterative feedback | department → profession → nationality | 52 | 5 | Complete |
| Iterative feedback, cap 4 | department → profession attempted; nationality denied before dispatch | 51 before denial | 4 dispatched, 1 denied | `INCOMPLETE_EXECUTION`, zero answers |

The path-wide match counts are profession 100, nationality 60, and department 50. One-shot planning starts with department; from those 50 observed rows, nationality has 45 matches and profession has 1. Re-estimating at that point changes the next atom to profession. After it returns one row, nationality is the only remaining constraint, so the implementation skips a final estimate that cannot change the order. The complete run therefore lowers local terminal rows from 96 to 52 (44 fewer, 45.83%) without changing the request count.

The cap-four control spends one path request, two department chunks, and one profession request. The final nationality request is denied before reservation/dispatch. The incomplete run exposes no final answer and does not use direct-generation fallback; its path and partial constraint evidence still validates.

## Reproduction

From the repository root, choose an unused temporary directory and regenerate both artifacts. The generator refuses to overwrite existing files.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=research/cwq50-relational-execution:. \
  python3 -m diagnostics.offline_cor_iterative_feedback \
  --output /private/tmp/cor-iterative-repro/cor-iterative-feedback.v1.json \
  --trace-output /private/tmp/cor-iterative-repro/cor-iterative-feedback-traces.v1.json
cmp /private/tmp/cor-iterative-repro/cor-iterative-feedback.v1.json \
  research/cwq50-relational-execution/web/cor-iterative-feedback.v1.json
cmp /private/tmp/cor-iterative-repro/cor-iterative-feedback-traces.v1.json \
  research/cwq50-relational-execution/web/cor-iterative-feedback-traces.v1.json
```

Open `/web/cor-iterative-feedback.html` from the served phase directory to compare orders and load the full trace artifact on demand.

## Evidence limits

- This is one deliberately structured synthetic conjunction, not an evaluation over CWQ-50 or historical Fresh50.
- Exact adapter statistics scan the local fixture. A later [controlled overlap sweep](COR_FEEDBACK_OVERLAP_SWEEP.md) measures local estimator passes across gain, neutral, tie, and deliberately biased patterns.
- Returned JSON rows measure local fixture adapter output. They do not measure endpoint-side graph scans, network transfer, latency, or cost.
- The result does not establish a benchmark accuracy gain. No cohort, gold labels, holdouts, live OpenAI, or SPARQL service were accessed.
- The current integration uses iterative feedback only when a caller explicitly enables it and a complete path binding set and statistics hook are available.

## Next work

The controlled sweep found a 44-row reduction on one overlap, no row change on two, and a 44-row increase under intentionally incorrect feedback. Batched statistics plus the singleton skip limit iterative planning to one additional synthetic graph pass while keeping the same five transport calls. Iterative feedback remains opt-in; the sweep does not justify a general production work threshold. Next, measure estimator work and freshness for a real adapter only after the approved setup exists. Keep benchmark evaluation blocked until a frozen-CWQ-only input bundle and eligible predictions are present.
