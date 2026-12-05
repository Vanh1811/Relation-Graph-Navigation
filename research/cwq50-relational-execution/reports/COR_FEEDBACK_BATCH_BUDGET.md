# Value of a second CoR feedback batch

## Question

The existing opt-in CoR planner re-estimates remaining constraints after each observed join. That can spend extra local graph scans for a small change in the selected order. This experiment adds an explicit cap and measures whether a second post-join estimate improves on one feedback batch.

## Method

The runner compares **zero, one, and two post-join feedback batches** on the same 60 fixed-margin overlap fixtures used in the preceding robustness sweep: 20 independent, 20 nested-positive, and 20 mixed-overlap fixtures. Each fixture has 512 path candidates, four terminal constraints, 2,560 triples, and unchanged relation match counts. All three schedules run through the offline `CoRAgent` path and typed relational executor, with six transport calls and zero external requests.

At zero batches, the planner uses path-conditioned estimates and executes that order. At one batch, it estimates the remaining atoms once after the first constraint join, then executes the rest of that measured ranking without pretending those old estimates describe later bindings. At two batches, it makes one further fresh estimate after the next join. The final one-constraint step skips estimation. Traces identify fresh, cached, and singleton selections, bind cached order to the earlier ranking step, and record the requested and observed feedback batch count. The previous unlimited opt-in path remains available.

## Results

Positive rows saved means the zero-batch schedule's returned terminal rows minus the capped schedule's rows. The incremental second-batch column compares one-batch with two-batch execution.

| Overlap mode | Zero → one: wins / ties / regressions; mean saved | Zero → two: wins / ties / regressions; mean saved | One → two: wins / ties / regressions; mean saved |
| --- | --- | --- | --- |
| Independent (20) | 6 / 14 / 0; 1.1 | 8 / 12 / 0; 1.3 | 4 / 16 / 0; 0.2 |
| Nested-positive (20) | 0 / 20 / 0; 0 | 0 / 20 / 0; 0 | 0 / 20 / 0; 0 |
| Mixed (20) | 10 / 10 / 0; 24.5 | 10 / 10 / 0; 24.5 | 0 / 20 / 0; 0 |
| All (60) | 16 / 44 / 0; 8.533 | 18 / 42 / 0; 8.6 | 4 / 56 / 0; 0.067 |

The second batch changes row work in only **4 of 60** fixtures, saving **one row** each time. Across these constructed cases, one batch captures 512 of the two-batch schedule's 516 aggregate rows saved versus zero feedback (**99.22%**) while avoiding one additional estimator batch per fixture. That second batch adds **2,560 local triple visits and 5,120 predicate checks per run**. The first feedback batch adds 2,560 triple visits and 7,680 predicate checks. All three limits preserve answer IDs, answer multiplicity, and lineage-shape digests; each complete run uses six transport calls and validates its path and terminal traces.

## Decision

Keep feedback opt-in. For these fixtures, a one-batch cap captures nearly all observed row reduction; the second pass has low incremental value relative to its local scan work. This is a fixture-specific engineering result, not a default-policy decision for a real graph. The existing unlimited mode remains unchanged for comparison. No remote scan, latency, cost, or frozen-CWQ accuracy result is established.

## Reproduction and verification

From `research/cwq50-relational-execution`, use new output paths; the generator refuses to overwrite files:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. \
  python3 -m diagnostics.offline_cor_feedback_batch_budget \
  --output /private/tmp/cor-batch-budget-repro/summary.json \
  --trace-output /private/tmp/cor-batch-budget-repro/traces.json
cmp /private/tmp/cor-batch-budget-repro/summary.json web/cor-feedback-batch-budget.v1.json
gzip -dc web/cor-feedback-batch-budget-traces.v1.json.gz \
  > /private/tmp/cor-batch-budget-repro/committed-traces.json
cmp /private/tmp/cor-batch-budget-repro/traces.json \
  /private/tmp/cor-batch-budget-repro/committed-traces.json
```

Summary SHA-256: `9c60d6be2742c26751a637aa1962ce8d68bedc510e92dcdc698cc95c90a9fa9f`. Compressed representative trace SHA-256: `3261562d3c5b5a29de0b754ac6f3ecd9ce63f1adcc0f6be4f8795f52c77fa10d`.

## Limits

- Fixed-margin synthetic overlaps are not sampled from Freebase or CWQ and do not represent their probabilities.
- Local estimator visits are not remote endpoint scans, freshness, latency, bytes transferred, or billing.
- The traces establish cached-order provenance and execution behavior; they do not establish improved benchmark answers.
- No CWQ or Fresh50 rows, gold labels, holdouts, OpenAI calls, or live SPARQL requests were used.
