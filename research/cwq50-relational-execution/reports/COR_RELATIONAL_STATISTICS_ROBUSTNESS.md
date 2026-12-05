# CoR planner robustness to stale statistics

## Question

Does a predicate-mismatched but structurally valid statistics snapshot change CoR answers, or does it only change execution order and the chance of finishing under a request cap?

## Method

The offline fixture contains 512 path candidates, 512 decoy rows for each terminal predicate, and two URI-valued answer constraints: `rel.nationality = m.us` and `rel.profession = m.actor`. The real `CoRAgent.answer` loop, typed relational executor, SPARQL JSON adapter, and shared request budget run against a deterministic in-process transport.

The stale-statistics profile gives each terminal relation the other relation's exact `AtomStatistics` from this same fixture. Row counts and typed URI frequencies remain internally consistent, while the predicate association is intentionally wrong. No CWQ, Fresh50, gold labels, holdouts, live model, or graph endpoint are used.

Four runs compare exact versus predicate-swapped statistics at caps of five and four dispatched calls. The run summaries compare answer-ID, multiplicity, and lineage hashes; the trace record retains full path and terminal events plus request attempts for both four-call cases.

## Results

| Statistics | Cap | Planned order | Dispatches | Terminal rows | Constraint state | Answers |
|---|---:|---|---:|---:|---|---:|
| Exact fixture | 5 | profession → nationality | 4 | 512 | complete | 256 |
| Predicate-swapped | 5 | nationality → profession | 5 | 655 | complete | 256 |
| Exact fixture | 4 | profession → nationality | 4 | 512 | complete | 256 |
| Predicate-swapped | 4 | nationality → profession | 4, then next call denied | 655 | failed closed | 0 |

Both complete predicate-swapped runs preserve the exact answer-ID, answer multiplicity, and lineage-shape hashes from the exact-statistics reference. In the complete cap-five comparison, stale ordering returns 655 terminal rows instead of 512 and uses one additional dispatch. The four-call stale run records four completed transports and a fifth attempt denied before reservation; CoR returns `INCOMPLETE_EXECUTION`, emits no partial answer, and makes no direct fallback call. All path and constraint traces validate.

## Interpretation and limits

This experiment supports two claims for this fixture: conjunction order preserves semantics when execution completes, and the shared-budget gate suppresses output when a poor order cannot finish. The stale order costs one additional dispatch at cap five and loses the complete result under cap four. The test does not establish live statistics freshness, remote query cost, endpoint behavior, or a CWQ accuracy gain. It indicates that statistics-guided ordering needs freshness/confidence handling or an adaptive recovery strategy before it can be relied on under tight budgets.

## Reproduction

From `research/cwq50-relational-execution`:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m unittest tests.test_cor_statistics_robustness -q
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:../.. python3 -m diagnostics.offline_cor_statistics_robustness --output /private/tmp/cor-statistics-robustness.v1.json --trace-output /private/tmp/cor-statistics-robustness-traces.v1.json
```

The checked-in summary and complete cap-four trace are available from the offline [statistics robustness demonstration](../web/cor-statistics-robustness.html). The generator refuses to overwrite an existing output path.
