# CoR feedback estimates with shared auxiliary bindings

## Hypothesis

After a constraint join binds an auxiliary variable, such as `organization`, estimates for the remaining constraints should use that typed value as well as the CoR `answer`. Otherwise, the planner counts matches for organizations that the current rows cannot join to.

## Fixture and controlled comparison

The offline fixture has 171 typed triples, one path answer, and three terminal constraints that bind `answer` and `organization`. Constraint A returns 20 organizations. Constraint B has 100 answer-level matches, of which 5 share A's organization values. Constraint C has 50 answer-level matches, of which 10 share A's organization values.

Both schedules use the same exact in-memory graph, two statistics batches, and four adapter queries (one path query and three terminal constraint queries). The answer-only control deliberately ignores `organization` when it computes the second feedback estimates. The corrected schedule conditions each remaining estimate on every variable in the current rows that the candidate atom shares.

| Schedule | Second feedback estimates B / C | Executed order | Rows after second join | Final rows |
| --- | ---: | --- | ---: | ---: |
| Answer-only estimate | 100 / 50 | A → C → B | 10 | 5 |
| Shared-variable estimate | 5 / 10 | A → B → C | 5 | 5 |

The shared-variable estimate saves **5 rows (50%)** at the second join. Both runs return the same five `(answer, organization)` bindings, emit `m.answer` once, and retain four source query IDs and four source row IDs per final row. Each performs two statistics batches, 342 local triple visits, and 855 candidate predicate checks; the selected order does not increase estimator work or query calls in this fixture.

The trace adds `bound_statistics_input_variables` to each adaptive candidate estimate. The optional field records the sorted variables passed to the estimator hook; old traces without it remain valid. A new `statistics_for_bound_candidates` hook accepts per-atom variable signatures in one batch, so candidates with different shared-variable sets can still be evaluated in one graph scan. Older adapters fall back to signature groups and may scan once per group. The adapter's effective inputs are separately recorded in the result summary so the answer-only ablation is explicit.

## Reproduction

From `research/cwq50-relational-execution`, use fresh output paths:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_auxiliary_binding_feedback \
  --output /private/tmp/cor-auxiliary-binding-feedback/summary.json \
  --trace-output /private/tmp/cor-auxiliary-binding-feedback/traces.json
cmp /private/tmp/cor-auxiliary-binding-feedback/summary.json \
  web/cor-auxiliary-binding-feedback.v1.json
gzip -dc web/cor-auxiliary-binding-feedback-traces.v1.json.gz \
  > /private/tmp/cor-auxiliary-binding-feedback/committed-traces.json
cmp /private/tmp/cor-auxiliary-binding-feedback/traces.json \
  /private/tmp/cor-auxiliary-binding-feedback/committed-traces.json
```

Open `web/cor-auxiliary-binding-feedback.html` to compare the estimates, join rows, local estimator work, and validated trace digest.

## Decision and limits

Use all actually shared typed variables for each candidate's bound estimate. Candidate atoms with different shared-variable signatures are grouped into separate estimator-hook calls; that can increase estimator work and should remain visible in future cost measurements. This fixture has one common signature for the feedback candidates, so the corrected run makes one feedback batch call.

This is one constructed synthetic case, not an estimate of how often CWQ queries share auxiliary variables. The estimator and graph are in memory; visit counts do not measure endpoint scans, latency, network cost, or API spend. The production SPARQL adapter does not currently provide bound-statistics hooks, so this result does not change live execution. No CWQ score, Fresh50 score, production gain, or general benchmark improvement is established. The feature remains opt-in, and the frozen cohort and all external services were untouched.
