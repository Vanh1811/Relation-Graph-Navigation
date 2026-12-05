# Distinct-Count Propagation Consistency Check

## Hypothesis

The planner should not carry a distinct-value estimate larger than the row estimate for the relation or intermediate result it describes. A join can reduce total rows while leaving an unshared variable's old distinct count unchanged; that impossible state can distort later join-order estimates. Atom hints can also disagree internally, so candidate distinct counts need the same bound before they enter a join estimate.

## Change

`optimize_conjunction` now keeps supplied distinct-count hints as input evidence and uses a bounded copy for planning:

1. For an atom, each effective distinct count is capped at that atom's estimated row count when the estimate is known.
2. After an estimated join, counts for shared variables use the existing minimum rule; counts for other bound variables are carried forward; counts for newly bound variables are added.
3. Every known count is capped at the estimated intermediate row count. If the row estimate is unknown, this bound is not applied.

`JoinOrderDecision.estimated_distinct_counts_by_atom_step` records the effective counts after every planned step. Its `distinct_counts_by_atom` field retains the original supplied hints, so the trace does not hide inconsistent inputs.

## Synthetic evidence

The four-atom graph has exact individual scan counts of 8, 1, 4, and 3. The estimate order is `rel.cap_a → rel.cap_b → rel.cap_c → rel.cap_d`, with estimated intermediate rows `8 → 1 → 1 → 3`. After `rel.cap_b`, the carried estimate for `x` is capped from 8 to 1. At each recorded step, every distinct count is at most the estimated row count.

The original and planned executions both return the same three complete typed binding rows, make four adapter calls, and peak at three merge rows. This fixture establishes estimate coherence and semantic parity; it shows no reduction in peak rows or query count.

A second stress fixture supplies an intentionally inconsistent `x` distinct count of 400 for an atom estimated at 4 rows. Capping it to 4 changes its estimated join size from 1 to 4; a separate 2-row candidate is then selected first. The original and planned executions retain identical typed result rows. This is a guard test for conflicting hints, not a data-derived estimate or performance measurement.

## Verification

From this directory:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_join_planner.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_*.py' -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_relational_demo.py' -q
node --check web/relational-demo.mjs
node --test web/relational_demo_smoke_test.mjs
```

The deterministic page data contains 18 scenarios. The planned scenario carries row estimates and effective per-step distinct counts in its `cwq50.trace.v1` plan-decision event. The website smoke test validates the generated data and JavaScript behavior; the page was not visually rendered in this environment because local HTTP socket binding is denied. The related skew limitation is measured separately in `RELATIONAL_ESTIMATOR_SKEW_ABLATION.md`.

The full phase suite runs 70 tests but has one import error because `snapshots/iter41_checkpoint_a/source/chain_of_relations` is absent. This work does not establish CoR/TGAR integration, real backend statistics quality, wall-clock improvement, or any CWQ/Fresh50 benchmark result.
