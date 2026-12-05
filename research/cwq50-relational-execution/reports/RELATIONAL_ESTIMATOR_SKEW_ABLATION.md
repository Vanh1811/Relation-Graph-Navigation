# Typed Frequency Summary Ablation

## Question

Can bounded per-variable typed frequency summaries improve the NDV-only join estimate when key frequencies are skewed or the value domains do not overlap?

## Controlled fixtures

Each skew case joins two four-row atoms on `y`. The left atom has four distinct `x` values and two distinct `y` values; the right has two distinct `y` values and four distinct `z` values. All three cases have identical scan row counts and per-variable distinct counts. Only the `y` frequency alignment changes.

| Case | Left frequencies for `y0,y1` | Right frequencies for `y0,y1` | NDV estimate | Typed-frequency estimate | Observed rows |
| --- | --- | --- | ---: | ---: | ---: |
| Balanced | 2, 2 | 2, 2 | 8 | 8 | 8 |
| Aligned skew | 3, 1 | 3, 1 | 8 | 10 | 10 |
| Opposed skew | 3, 1 | 1, 3 | 8 | 6 | 6 |

For one shared variable with complete summaries on both inputs, the planner estimates `sum(left_frequency[v] * right_frequency[v])` over common typed values. A separate disjoint-domain case keeps both scans at two rows and NDV two: the NDV estimate is 2, the typed-frequency estimate is 0, and the complete executor returns 0 rows.

## Implementation and evidence

`InMemoryGraphAdapter.statistics_for` emits complete per-variable frequency summaries only when the variable has at most 64 distinct typed values. It preserves exact row and distinct counts when the histogram is omitted. The planner requires atom-specific row counts, validates that each supplied summary sums to the row count and agrees with the distinct-count hint, and uses typed identity (kind, lexical value, datatype, and language) to find overlap. A complete one-variable join can propagate its exact shared-variable frequencies into the next single-variable join. Missing summaries and joins with multiple shared variables use the existing NDV fallback; joint multi-variable frequency summaries are not represented.

Plan traces carry the estimated rows, input row counts, histogram value counts, and SHA-256 digests of the typed summaries. They do not include raw key values. The trace validator checks the compact schema, digest format, 64-value cap, mode-specific counts, matched-value bounds, and that an empty input has no nonempty frequency summary. Synthetic planner tests also cover repeated single-variable propagation and typed URI/literal non-matches.

## Fallback boundary fixtures

Two additional cases make the fallback behavior observable:

| Case | Summary condition | Estimate mode | NDV / frequency estimate | Observed rows |
| --- | --- | --- | ---: | ---: |
| Over-cap skew | 65 shared values; both complete summaries omitted by the 64-value limit | `distinct_count_uniform` | 68 | 67 |
| Correlated two-key join | Complete marginal summaries exist, but two shared variables have no joint summary | `distinct_count_uniform` | 1 | 0 |

The adapter keeps the exact 66-row scan counts and NDV 65 in the over-cap case while omitting its large histograms. The two-key case has two rows on each side and NDV two for both shared variables; the graphs deliberately contain no matching `(x, y)` pairs. In each case the trace mode identifies the NDV fallback, and the complete executor returns the exact typed result. The one-row miss beyond the cap and the empty multi-key join show why these fallbacks cannot be treated as exact frequency estimates.

## Cartesian and empty-intermediate propagation

A disconnected four-atom plan first joins a two-row component, takes a cartesian product with a three-row component, and then joins on the second component's key. Its estimates are `2 → 6 → 8`; the final execution returns eight rows and matches the original plan's typed binding multiset. This validates scaling each complete marginal by the opposite input row count across a cartesian step.

A second plan produces an empty first component, then reaches another component through a cartesian step and a later shared-key step. Inspection found that scaling a nonempty histogram by zero could retain entries with zero counts; a later join could label those entries as a typed-frequency estimate. The planner now gives zero-input cardinality precedence and clears carried histograms when the cartesian output is empty. Its modes are `typed_value_frequency → zero_input_rows → zero_input_rows`, with estimates `0 → 0 → 0`; original and planned typed results are both empty, and every trace validates.

## Atom-specific frequency identity

A repeated-predicate fixture uses the same relation ID for a broad forward scan (9 rows) and a reverse constant filter (1 row). The atom fingerprints differ because direction and constant are part of their identity. Their `person` histograms have 9 and 1 values respectively. The atom-keyed planner chooses the selective filter first, records a `typed_value_frequency` estimate of 1 joined row, and preserves the same typed result as the original plan. Swapping the two histograms is rejected because their counts do not match the atom-specific row estimates.

## Decision and limits

Keep this as an opt-in prototype. The controlled cases show that complete small typed summaries recover the exact join cardinalities for these three skew patterns and this disjoint domain, where NDV alone cannot. They do not establish estimator accuracy on Freebase, the cost of obtaining backend histograms, planner/runtime improvements, answer quality, or benchmark gains. Larger or unavailable summaries fall back to NDV, and joins on multiple shared variables still lack joint-frequency evidence.

## Verification

Run from this phase directory:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_memory_adapter.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_trace_contract.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.relational_demo
node --check web/relational-demo.mjs
node --test web/relational_demo_smoke_test.mjs
```

Verification on 2026-12-05 passed: planner **17/17**, memory adapter **8/8**, trace contract **15/15**, relational demo **13/13**, relational pattern suite **40/40**, request budget **4/4**, offline replay Python suite **12/12**, JavaScript syntax check, and website smoke tests **6/6**. The generated website contains **22 scenarios**, and every scenario trace validates. Full phase discovery ran **85 tests with one import error** because the pinned `chain_of_relations` source is absent. The separate Fresh50 replay UI smoke remains **3/4** because `offline-replay/data/replay_view.json` is absent; no archived replay artifact was reconstructed. The exact commands and outcomes are recorded in `RESEARCH_PROGRESS.md`.

All fixtures are deterministic synthetic triples; this experiment uses neither the frozen CWQ cohort nor historical Fresh50 and makes no external requests.
